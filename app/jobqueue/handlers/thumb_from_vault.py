"""Job ``thumb_from_vault``: lấy khung hình từ video MediaVault làm thumbnail từng tập.

Các bước (tiếp tục được sau khi worker chết: mã job MediaVault lưu vào payload):
1. nhờ MediaVault trích ``frame_count`` khung/video vào ``run_dir`` (16:9, xoá chữ);
2. chờ job MediaVault xong;
3. nhập ảnh vào kho của sách;
4. gán mỗi tập một ảnh khác nhau, vẽ thumbnail;
5. tập đã đăng YouTube: đặt thumbnail mới trên YouTube (nếu được yêu cầu).
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from app import mediavault, repository, vault_thumbs
from app.jobqueue import store
from app.jobqueue.models import JobFatalError

POLL_SECONDS = 2.0


def _wait_for_vault(ctx, mv_job_id: str) -> dict:
    """Chờ job MediaVault kết thúc, báo tiến độ theo số video đã xử lý."""
    with ctx.keep_alive():
        while True:
            if ctx.should_cancel():
                mediavault.cancel_job(mv_job_id)
                return {"status": "cancelled"}
            job = mediavault.get_job(mv_job_id)
            ctx.progress(int(job.get("done") or 0), int(job.get("total") or 0) or None, phase="vault")
            if job.get("status") in mediavault.TERMINAL:
                return job
            time.sleep(POLL_SECONDS)


def handle(ctx) -> dict:
    payload = dict(ctx.job.payload)
    book_id = payload.get("book_id") or ctx.job.book_id
    book = repository.get_book(ctx.conn, book_id) if book_id else None
    if book is None:
        raise JobFatalError(f"book {book_id} not found")
    sources = [s for s in payload.get("sources") or [] if isinstance(s, dict) and s.get("post_id")]
    run_dir = Path(payload.get("run_dir") or "")
    run_id = str(payload.get("run_id") or run_dir.name)
    if not sources or not run_dir.is_absolute():
        raise JobFatalError("payload thiếu video nguồn hoặc thư mục lượt")

    # 1-2. MediaVault trích khung.
    mv_job_id = payload.get("mv_job_id")
    if not mv_job_id:
        run_dir.mkdir(parents=True, exist_ok=True)
        try:
            created = mediavault.start_frames(
                [int(s["post_id"]) for s in sources], str(run_dir), int(payload.get("frame_count") or 3),
            )
        except mediavault.MediaVaultError as exc:
            raise JobFatalError(str(exc)) from exc
        mv_job_id = created["id"]
        payload["mv_job_id"] = mv_job_id
        store.update_payload(ctx.conn, ctx.job.id, payload, worker_id=ctx.job.worker_id)
        ctx.log(f"MediaVault job {mv_job_id}: {len(sources)} video × {payload.get('frame_count')} khung")
    try:
        vault_job = _wait_for_vault(ctx, mv_job_id)
    except mediavault.MediaVaultError as exc:
        if not any(run_dir.glob("*.jpg")):
            # Job MediaVault không còn (server khởi động lại): lần thử sau tạo job mới.
            payload.pop("mv_job_id", None)
            store.update_payload(ctx.conn, ctx.job.id, payload, worker_id=ctx.job.worker_id)
        raise RuntimeError(str(exc)) from exc
    if vault_job.get("status") == "cancelled":
        return {"cancelled": True}
    if vault_job.get("status") == "failed" and not any(run_dir.glob("*.jpg")):
        raise JobFatalError(f"MediaVault báo lỗi: {vault_job.get('error') or 'không rõ'}")
    try:
        for line in mediavault.job_logs(mv_job_id):
            if line.get("level") == "warn":
                ctx.log(f"MediaVault: {line.get('message')}", level=logging.WARNING)
    except mediavault.MediaVaultError:
        pass

    # 3. Nhập kho.
    added = vault_thumbs.import_run(ctx.conn, book.id, run_id, run_dir, sources)
    ctx.log(f"nhập {added} ảnh vào kho thumbnail của sách")
    if ctx.should_cancel():
        return {"cancelled": True, "images": added}

    # 4. Gán và vẽ.
    wanted = {int(pid) for pid in payload.get("patch_ids") or []}
    targets = sorted(
        (p for p in repository.list_patches(ctx.conn, book.id) if p.id in wanted and p.patch_index > 0),
        key=lambda p: p.patch_index,
    )
    exclude: set[int] = set()
    if payload.get("fresh") and targets:
        marks = ",".join("?" for _ in targets)
        exclude = {row["id"] for row in ctx.conn.execute(
            f"SELECT id FROM thumb_pool_image WHERE patch_id IN ({marks}) AND run_id != ?",
            [p.id for p in targets] + [run_id])}
    plan, missing = vault_thumbs.assign(ctx.conn, book.id, targets, exclude_ids=exclude)
    if missing:
        ctx.log(f"thiếu ảnh cho {len(missing)} tập: "
                + ", ".join(f"tập {p.patch_index + 1}" for p in missing[:20]), level=logging.WARNING)
    rendered: dict[int, str] = {}
    for done, patch in enumerate(targets, start=1):
        if ctx.should_cancel():
            return {"cancelled": True, "images": added, "assigned": len(rendered)}
        if patch.id in plan:
            path = vault_thumbs.render(ctx.conn, book, patch)
            if path:
                rendered[patch.id] = path
            else:
                ctx.log(f"tập {patch.patch_index + 1}: không vẽ được thumbnail", level=logging.WARNING)
        ctx.progress(done, len(targets), phase="render")

    # 5. Tập đã đăng: cập nhật thumbnail trên YouTube.
    pushed, push_failed = 0, 0
    if payload.get("push_youtube") and rendered:
        from app import youtube

        uploads = vault_thumbs.uploaded_patches(ctx.conn, list(rendered))
        if uploads and not youtube.is_configured():
            ctx.log("YouTube chưa được cấu hình: bỏ qua cập nhật thumbnail", level=logging.WARNING)
            uploads = {}
        if uploads:
            ctx.log(f"cập nhật thumbnail {len(uploads)} video đã đăng (~{len(uploads) * 50} quota)")
        for index, (patch_id, upload) in enumerate(uploads.items(), start=1):
            if ctx.should_cancel():
                break
            patch = repository.get_patch(ctx.conn, patch_id)
            try:
                with ctx.keep_alive():
                    vault_thumbs.push_youtube(ctx.conn, patch, rendered[patch_id], upload)
                pushed += 1
            except Exception as exc:  # noqa: BLE001 - một video lỗi không chặn các video khác
                push_failed += 1
                ctx.log(f"tập {patch.patch_index + 1}: không đặt được thumbnail YouTube: {exc}",
                        level=logging.WARNING)
            ctx.progress(index, len(uploads), phase="youtube")

    ctx.progress(1, 1, phase="done")
    result = {"images": added, "assigned": len(rendered), "missing": len(missing),
              "pushed": pushed, "push_failed": push_failed, "mediavault_job": mv_job_id}
    ctx.log(f"xong: {result}")
    return result
