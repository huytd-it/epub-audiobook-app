"""Thumbnail đa dạng cho từng tập từ video trong MediaVault.

Luồng: người dùng chọn video ở MediaVault -> job ``thumb_from_vault`` nhờ MediaVault
trích khung đẹp nhất (16:9, xoá chữ) vào ``data/thumb_pool/<sách>/<lượt>/`` -> ảnh
được nhập vào bảng ``thumb_pool_image`` -> mỗi tập (trừ tập 1) nhận một ảnh khác
nhau -> vẽ lớp chữ của sách lên ảnh thành thumbnail riêng -> tập đã đăng thì đẩy
thumbnail mới lên YouTube.

Ảnh Vault chỉ dùng cho thumbnail: ``patch.thumbnail_image_path`` không được bước
dựng video đọc tới (xem ``image_overlay.ensure_patch_thumbnail``).
"""
from __future__ import annotations

import logging
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app import repository
from app.config import settings
from app.image_overlay import (ensure_patch_thumbnail, remove_stale_vault_thumbnails,
                               vault_thumbnail_source)
from app.models import Book, Patch

logger = logging.getLogger(__name__)

# Hai ảnh có dHash cách nhau không quá ngưỡng này coi như cùng một cảnh.
NEAR_DUPLICATE_BITS = 6
# Ảnh dư thêm so với số tập cần, để còn ảnh khi đổi hoặc bỏ ảnh gần trùng.
SPARE_RATIO = 1.3
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def pool_root(book_id: int) -> Path:
    return Path(settings.data_root).resolve() / "thumb_pool" / str(book_id)


def new_run_dir(book_id: int) -> tuple[str, Path]:
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = pool_root(book_id) / run_id
    suffix = 2
    while path.exists():
        path = pool_root(book_id) / f"{run_id}-{suffix}"
        suffix += 1
    return path.name, path


def frames_per_video(targets: int, videos: int, multiplier: int = 1) -> int:
    if videos <= 0:
        return 0
    mult = max(1, int(multiplier or 1))
    wanted = max(targets, 1) * mult
    return max(1, math.ceil(wanted / videos))


# ----------------------------------------------------------------- tập đích

def uploaded_patches(conn: sqlite3.Connection, patch_ids: list[int]) -> dict[int, dict]:
    """{patch_id: {upload_id, youtube_video_id, account_id}} của tập đã đăng YouTube."""
    if not patch_ids:
        return {}
    marks = ",".join("?" for _ in patch_ids)
    rows = conn.execute(
        f"""SELECT pp.patch_id, yu.id AS upload_id, yu.youtube_video_id, yu.account_id
              FROM patch_pipeline pp
              JOIN youtube_uploads yu ON yu.id = pp.youtube_upload_id
             WHERE pp.patch_id IN ({marks}) AND yu.status='done'
               AND yu.youtube_video_id IS NOT NULL AND yu.youtube_video_id != ''""",
        patch_ids,
    ).fetchall()
    return {row["patch_id"]: dict(row) for row in rows}


def target_patches(conn: sqlite3.Connection, book_id: int, *, include_uploaded: bool,
                   only_missing: bool, patch_ids: list[int] | None = None) -> list[Patch]:
    """Các tập sẽ nhận ảnh Vault: mọi tập trừ tập 1, theo bộ lọc."""
    patches = [p for p in repository.list_patches(conn, book_id) if p.patch_index > 0]
    if patch_ids:
        wanted = set(patch_ids)
        patches = [p for p in patches if p.id in wanted]
    if only_missing:
        patches = [p for p in patches if vault_thumbnail_source(p) is None]
    if not include_uploaded:
        uploaded = uploaded_patches(conn, [p.id for p in patches])
        patches = [p for p in patches if p.id not in uploaded]
    return sorted(patches, key=lambda p: p.patch_index)


# ------------------------------------------------------------- nhập kho ảnh

def dhash(path: Path) -> tuple[str, int, int]:
    """(dHash 64 bit dạng hex, rộng, cao) của một ảnh."""
    from PIL import Image

    with Image.open(path) as image:
        width, height = image.size
        small = image.convert("L").resize((9, 8), Image.BILINEAR)
        pixels = small.tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | int(pixels[row * 9 + col] > pixels[row * 9 + col + 1])
    return f"{bits:016x}", width, height


def hamming(a: str, b: str) -> int:
    if not a or not b:
        return 64
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def parse_frame_name(stem: str) -> tuple[str, int] | None:
    """``7720…_03`` -> (``7720…``, 3); ``7720…_2_03`` -> (``7720…_2``, 3)."""
    base, _, number = stem.rpartition("_")
    if not base or not number.isdigit():
        return None
    return base, int(number)


def _source_for(base: str, sources: list[dict]) -> dict | None:
    """Bài nguồn của một file khung: ``{id}`` hoặc ``{id}_{video thứ mấy}``."""
    by_key = {str(s.get("platform_post_id")): s for s in sources}
    if base in by_key:
        return by_key[base]
    head, _, index = base.rpartition("_")
    if head in by_key and index.isdigit():
        source = dict(by_key[head])
        videos = source.get("video_asset_ids") or []
        position = int(index) - 1
        if 0 <= position < len(videos):
            source["asset_id"] = videos[position]
        return source
    return None


def import_run(conn: sqlite3.Connection, book_id: int, run_id: str, run_dir: Path,
               sources: list[dict]) -> int:
    """Ghi các ảnh trong thư mục lượt vào kho của sách; trả số ảnh mới."""
    if not run_dir.is_dir():
        return 0
    # Đọc hết ảnh trước rồi mới ghi, để không giữ write lock trong lúc giải mã.
    rows: list[tuple] = []
    for file in sorted(run_dir.iterdir()):
        if file.suffix.lower() not in IMAGE_SUFFIXES or ".partial." in file.name:
            continue
        parsed = parse_frame_name(file.stem)
        source = _source_for(parsed[0], sources) if parsed else None
        try:
            digest, width, height = dhash(file)
        except Exception:  # noqa: BLE001 - ảnh hỏng thì bỏ qua, không làm hỏng cả lượt
            logger.warning("vault_thumbs: không đọc được ảnh %s", file, exc_info=True)
            continue
        asset_id = (source or {}).get("asset_id")
        rows.append((
            book_id, str(file), run_id, asset_id, (source or {}).get("post_id"),
            str(asset_id or (parsed[0] if parsed else file.stem)),
            str((source or {}).get("title") or "")[:300], str((source or {}).get("author") or "")[:120],
            parsed[1] if parsed else 0, width, height, digest, _now(),
        ))
    cur = conn.executemany(
        """INSERT OR IGNORE INTO thumb_pool_image
               (book_id, path, run_id, source_asset_id, source_post_id, source_key,
                source_title, source_author, frame_no, width, height, dhash, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.commit()
    return max(cur.rowcount, 0)


# -------------------------------------------------------------------- gán ảnh

def _pool(conn: sqlite3.Connection, book_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM thumb_pool_image WHERE book_id=? ORDER BY id", (book_id,)
    ).fetchall()
    return [dict(row) for row in rows if Path(row["path"]).is_file()]


def _current_keys(conn: sqlite3.Connection, book_id: int) -> dict[int, str]:
    """{patch_index: source_key} của các tập đang có ảnh Vault."""
    rows = conn.execute(
        """SELECT p.patch_index, t.source_key FROM thumb_pool_image t
             JOIN patch p ON p.id = t.patch_id
            WHERE t.book_id=? AND p.thumbnail_image_path = t.path""",
        (book_id,),
    ).fetchall()
    return {row["patch_index"]: row["source_key"] for row in rows}


def plan_assignment(pool: list[dict], targets: list[Patch], neighbours: dict[int, str],
                    *, exclude_ids: set[int] | None = None) -> dict[int, dict]:
    """{patch_id: ảnh} cho ``targets``: ảnh chưa dùng, không gần trùng ảnh đang dùng,
    hai tập liền nhau không lấy cùng một video nguồn; xoay vòng giữa các video.

    ``neighbours`` là {patch_index: source_key} của các tập giữ nguyên ảnh."""
    exclude_ids = exclude_ids or set()
    target_ids = {p.id for p in targets}
    used = [img for img in pool if img["patch_id"] is not None and img["patch_id"] not in target_ids]
    used_hashes = [img["dhash"] for img in used]
    free = [img for img in pool
            if (img["patch_id"] is None or img["patch_id"] in target_ids) and img["id"] not in exclude_ids]

    # Mỗi video nguồn một hàng đợi theo thứ tự thời gian của khung.
    queues: dict[str, list[dict]] = {}
    order: list[str] = []
    for img in sorted(free, key=lambda i: i["id"]):
        if img["source_key"] not in queues:
            queues[img["source_key"]] = []
            order.append(img["source_key"])
        queues[img["source_key"]].append(img)
    for key in order:
        queues[key].sort(key=lambda i: (i["frame_no"], i["id"]))

    keys = dict(neighbours)
    chosen_hashes = list(used_hashes)
    plan: dict[int, dict] = {}
    pointer = 0

    def take(key: str) -> dict | None:
        queue = queues[key]
        while queue:
            img = queue.pop(0)
            if all(hamming(img["dhash"], h) > NEAR_DUPLICATE_BITS for h in chosen_hashes):
                return img
        return None

    for patch in targets:
        index = patch.patch_index
        avoid = {keys.get(index - 1), keys.get(index + 1)}
        picked = None
        for strict in (True, False):
            for step in range(len(order)):
                key = order[(pointer + step) % len(order)]
                if not queues[key] or (strict and key in avoid):
                    continue
                picked = take(key)
                if picked is not None:
                    pointer = (pointer + step + 1) % len(order)
                    break
            if picked is not None:
                break
        if picked is None:
            continue
        plan[patch.id] = picked
        keys[index] = picked["source_key"]
        chosen_hashes.append(picked["dhash"])
    return plan


def release_orphans(conn: sqlite3.Connection, book_id: int) -> None:
    """Trả về kho các ảnh gắn với tập đã bị xoá/tạo lại.

    Commit ngay: hàm này còn được gọi từ read path (candidate_images của endpoint
    GET). Với connection dùng chung của app, câu UPDATE không commit sẽ giữ write
    lock vĩnh viễn và mọi writer khác đều báo "database is locked".
    """
    conn.execute(
        """UPDATE thumb_pool_image SET patch_id=NULL
            WHERE book_id=? AND patch_id IS NOT NULL AND NOT EXISTS (
                  SELECT 1 FROM patch p WHERE p.id=thumb_pool_image.patch_id
                     AND p.thumbnail_image_path=thumb_pool_image.path)""",
        (book_id,),
    )
    conn.commit()


def assign(conn: sqlite3.Connection, book_id: int, targets: list[Patch],
           *, exclude_ids: set[int] | None = None) -> tuple[dict[int, dict], list[Patch]]:
    """Gán ảnh cho ``targets`` và ghi DB; trả (kế hoạch, các tập thiếu ảnh)."""
    release_orphans(conn, book_id)
    neighbours = {index: key for index, key in _current_keys(conn, book_id).items()
                  if index not in {p.patch_index for p in targets}}
    plan = plan_assignment(_pool(conn, book_id), targets, neighbours, exclude_ids=exclude_ids)
    # Tập không tìm được ảnh mới thì giữ nguyên ảnh đang có. Nhả hết trước rồi mới
    # gán, vì ảnh cũ của tập này có thể là ảnh mới của tập kia.
    conn.executemany("UPDATE thumb_pool_image SET patch_id=NULL WHERE patch_id=?",
                     [(patch_id,) for patch_id in plan])
    for patch in targets:
        img = plan.get(patch.id)
        if img is None:
            continue
        conn.execute("UPDATE thumb_pool_image SET patch_id=? WHERE id=?", (patch.id, img["id"]))
        conn.execute("UPDATE patch SET thumbnail_image_path=?, updated_at=? WHERE id=?",
                     (img["path"], _now(), patch.id))
    conn.commit()
    missing = [p for p in targets if p.id not in plan]
    return plan, missing


def clear(conn: sqlite3.Connection, patch: Patch) -> None:
    """Bỏ ảnh Vault của một tập: thumbnail quay về overlay chung (gọi ``render`` sau
    đó để pipeline trỏ sang file mới và dọn file cũ)."""
    conn.execute("UPDATE thumb_pool_image SET patch_id=NULL WHERE patch_id=?", (patch.id,))
    conn.execute("UPDATE patch SET thumbnail_image_path=NULL, updated_at=? WHERE id=?", (_now(), patch.id))
    conn.commit()


def candidate_images(conn: sqlite3.Connection, book_id: int, patch: Patch, *, limit: int = 48) -> list[dict]:
    """Các ứng viên cho một tập: ảnh hiện tại trước, kế đến ảnh tự do trong kho.

    Thứ tự: ảnh chính của tập -> gần trùng ít nhất với ảnh chính đang dùng của
    các tập kề -> các ảnh còn lại theo id. Ảnh đang gắn tập khác không đưa vào
    danh sách (tránh tranh chấp).
    """
    release_orphans(conn, book_id)
    rows = conn.execute(
        """SELECT t.* FROM thumb_pool_image t
            WHERE t.book_id=? AND (t.patch_id IS NULL OR t.patch_id=?)
            ORDER BY t.id""",
        (book_id, patch.id),
    ).fetchall()
    pool = [dict(r) for r in rows if Path(r["path"]).is_file()]
    current_key = None
    for row in pool:
        if row["patch_id"] == patch.id and patch.thumbnail_image_path == row["path"]:
            current_key = row["source_key"]
            break
    neighbours = _current_keys(conn, book_id)
    neighbour_keys = {neighbours.get(patch.patch_index - 1), neighbours.get(patch.patch_index + 1)}
    current_hash = None
    for row in pool:
        if row["patch_id"] == patch.id and patch.thumbnail_image_path == row["path"]:
            current_hash = row["dhash"]
            break

    def score(img: dict) -> tuple:
        is_current = 0 if (img["patch_id"] == patch.id and patch.thumbnail_image_path == img["path"]) else 1
        same_source_neighbour = 1 if img["source_key"] in neighbour_keys else 0
        dist = hamming(img["dhash"], current_hash) if current_hash else 0
        return (is_current, same_source_neighbour, -dist, img["id"])

    pool.sort(key=score)
    out = []
    for img in pool[:max(1, int(limit))]:
        out.append({
            "id": img["id"],
            "path": img["path"],
            "source_key": img["source_key"],
            "source_title": img["source_title"] or "",
            "source_author": img["source_author"] or "",
            "frame_no": img["frame_no"] or 0,
            "width": img["width"] or 0,
            "height": img["height"] or 0,
            "is_current": bool(img["patch_id"] == patch.id and patch.thumbnail_image_path == img["path"]),
            "assigned_here": bool(img["patch_id"] == patch.id),
        })
    return out

def set_image(conn: sqlite3.Connection, patch: Patch, image_id: int) -> dict:
    """Gán đúng một ảnh trong kho cho một tập (đổi chỗ nếu ảnh đang ở tập khác)."""
    row = conn.execute("SELECT * FROM thumb_pool_image WHERE id=? AND book_id=?",
                       (image_id, patch.book_id)).fetchone()
    if row is None or not Path(row["path"]).is_file():
        raise ValueError("ảnh không còn trong kho")
    moved_from = None
    if row["patch_id"] and row["patch_id"] != patch.id:
        other = repository.get_patch(conn, row["patch_id"])
        if other is not None:
            clear(conn, other)
            moved_from = other.id
    conn.execute("UPDATE thumb_pool_image SET patch_id=NULL WHERE patch_id=?", (patch.id,))
    conn.execute("UPDATE thumb_pool_image SET patch_id=? WHERE id=?", (patch.id, image_id))
    conn.execute("UPDATE patch SET thumbnail_image_path=?, updated_at=? WHERE id=?",
                 (row["path"], _now(), patch.id))
    conn.commit()
    # Tập bị lấy mất ảnh cần ``render`` lại để về overlay chung.
    return {**dict(row), "moved_from": moved_from}


# ------------------------------------------------------- vẽ và đẩy thumbnail

def render(conn: sqlite3.Connection, book: Book, patch: Patch) -> str | None:
    """Vẽ thumbnail của tập rồi cho pipeline dùng file mới (upload đọc ``thumbnail_path``)."""
    from app.production_defaults import get_effective_branding_config

    fresh = repository.get_patch(conn, patch.id) or patch
    branding = get_effective_branding_config(conn, book)
    path = ensure_patch_thumbnail(book, fresh, settings.default_font_path or None,
                                  branding=branding, force=True)
    if not path or not Path(path).is_file():
        return None
    remove_stale_vault_thumbnails(book.id, fresh.patch_index, keep=path)
    conn.execute(
        "UPDATE patch_pipeline SET thumbnail_path=?, updated_at=? WHERE patch_id=?",
        (path, _now(), fresh.id),
    )
    conn.commit()
    return path


def push_youtube(conn: sqlite3.Connection, patch: Patch, path: str, upload: dict) -> None:
    """Đặt thumbnail mới cho video đã đăng (đúng kênh đã đăng video đó)."""
    from app import youtube

    with youtube.use_account(upload.get("account_id")):
        youtube.set_thumbnail(conn, upload["youtube_video_id"], path)
    conn.execute("UPDATE patch SET thumbnail_pushed_path=?, updated_at=? WHERE id=?",
                 (path, _now(), patch.id))
    conn.execute("UPDATE youtube_uploads SET thumbnail_status='done', thumbnail_error=NULL WHERE id=?",
                 (upload["upload_id"],))
    conn.commit()


def needs_push(patch: Patch, thumbnail_path: str | None) -> bool:
    """Tập đã đăng có thumbnail khác bản đang ở trên YouTube: đang dùng ảnh Vault chưa
    đẩy, hoặc đã đẩy ảnh Vault rồi đổi/bỏ."""
    if not thumbnail_path or patch.thumbnail_pushed_path == thumbnail_path:
        return False
    return vault_thumbnail_source(patch) is not None or bool(patch.thumbnail_pushed_path)
