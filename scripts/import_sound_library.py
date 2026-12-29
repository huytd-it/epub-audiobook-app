"""Nạp thư viện hiệu ứng và nhạc đã dựng (data/sound_library) vào app.

    python scripts/import_sound_library.py [--effects] [--music]

Hiệu ứng: marker trùng danh mục thì clip cũ được thay (dòng cũ ghi vào
data/sound_library/replaced.json, file cũ giữ nguyên trên đĩa) và marker cũ của nó vẫn dùng
được. Nhạc: thêm bản chưa có, không đụng tới nhạc người dùng tải lên. Chạy lại được nhiều lần.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import db, repository, sound_catalog, sound_effects  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import connect  # noqa: E402

LIBRARY = Path(settings.data_root) / "sound_library"
SOURCE_NOTE = "Freesound #{id} của {user} (CC0)"


def import_effects(conn) -> None:
    rows = json.loads((LIBRARY / "library.json").read_text(encoding="utf-8"))
    by_marker: dict[str, list[dict]] = {}
    for row in rows:
        by_marker.setdefault(row["marker"], []).append(row)
    folder = Path(settings.data_root) / "effects"
    folder.mkdir(parents=True, exist_ok=True)
    catalog = {effect.marker: effect for effect in sound_catalog.CATALOG}
    replaced, added = [], 0
    existing = repository.list_sound_effects(conn)
    for name, clips in by_marker.items():
        effect = catalog[name]
        old = [row for row in existing if sound_catalog.find(sound_effects.marker_key(row["marker"])) is effect]
        # Truyện có thể đã viết marker cũ ("[Tiếng lạnh run]"), nên giữ nguyên chữ của nó.
        custom = next((row["marker"] for row in old if sound_effects.marker_key(row["marker"]) != sound_effects.marker_key(name)), None)
        marker = custom or f"[{name}]"
        for row in old:
            replaced.append(row)
            repository.delete_sound_effect(conn, row["id"])
        for number, clip in enumerate(clips, 1):
            target = folder / f"{Path(clip['file']).stem}_{sound_effects.marker_key(name).replace(' ', '_')}.wav"
            shutil.copy2(LIBRARY / "clips" / clip["file"], target)
            repository.create_sound_effect(
                conn, None, marker, str(target), SOURCE_NOTE.format(id=clip["freesound_id"], user=clip["user"]),
                triggers=sound_effects.clean_triggers(effect.triggers), gain_db=effect.gain_db)
            added += 1
    if replaced:
        log = LIBRARY / "replaced.json"
        before = json.loads(log.read_text(encoding="utf-8")) if log.is_file() else []
        log.write_text(json.dumps(before + replaced, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"hiệu ứng: {len(by_marker)} loại, {added} clip; thay {len(replaced)} dòng cũ")


def import_music(conn) -> None:
    folder = Path(settings.data_root) / "music"
    folder.mkdir(parents=True, exist_ok=True)
    known = {Path(track.file_path).name for track in repository.list_music(conn)}
    added = 0
    for row in json.loads((LIBRARY / "music" / "music.json").read_text(encoding="utf-8")):
        target = folder / f"incompetech_{Path(row['file']).name}"
        if target.name in known:
            continue
        shutil.copy2(LIBRARY / "music" / row["file"], target)
        track = repository.create_music(conn, name=row["title"], file_path=str(target), duration_sec=float(row["seconds"]),
                                        description=f"{row['feel']} - {row['instruments']}", license=row["license"])
        repository.set_music_mood(conn, track.id, row["mood"])
        added += 1
    print(f"nhạc: thêm {added} bản")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--effects", action="store_true")
    parser.add_argument("--music", action="store_true")
    args = parser.parse_args()
    conn = connect(str(settings.db_path))
    try:
        # Backend chưa khởi động lại sau khi cập nhật thì bảng music_mood chưa có. Chỉ tạo đúng
        # bảng này: backend cũ có thể đang chạy trên cùng DB.
        conn.execute(re.search(r"CREATE TABLE IF NOT EXISTS music_mood \(.*?\n\);", db._SCHEMA, re.S)[0])
        if args.effects:
            import_effects(conn)
        if args.music:
            import_music(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
