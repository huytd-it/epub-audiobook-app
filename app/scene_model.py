"""Model cảnh: Laya (mmBERT) tinh chỉnh cho truyện tiếng Việt, chạy ONNX trên CPU.

Trả lời hai câu hỏi về một đoạn truyện:
  * đoạn này mang không khí gì (``MOODS``) - để chọn nhạc nền;
  * âm thanh ở chỗ đánh dấu có thật sự vang lên lúc đó không - để quyết định đặt hiệu ứng.

Câu hỏi và cách ghép chuỗi giữ đúng định dạng của Laya, nên checkpoint train ra vẫn mở
được bằng gói ``laya``. Lúc chạy app chỉ cần onnxruntime và tokenizers, không cần torch.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import numpy as np


MOODS: dict[str, str] = {
    "none": "neutral narration, explanation, information or ordinary talk, no clear mood",
    "calm": "peaceful, cozy everyday moment, rest",
    "happy": "cheerful, funny, playful",
    "sad": "grief, loss, loneliness, regret",
    "romantic": "love, tenderness, warm affection",
    "tense": "suspense, danger approaching, anxious waiting or confrontation",
    "horror": "ghosts, gore, dread, terror",
    "action": "fighting, chase, battle in progress",
    "epic": "triumph, awe, heroic resolve, overwhelming power",
    "mystery": "strange discovery, investigation, unexplained secret",
}
MOOD_LABELS = {
    "none": "Trung tính", "calm": "Bình yên", "happy": "Vui, hài", "sad": "Buồn", "romantic": "Lãng mạn",
    "tense": "Căng thẳng", "horror": "Rùng rợn", "action": "Hành động", "epic": "Hào hùng", "mystery": "Bí ẩn",
}
MOOD_QUESTION = "Which background music mood fits this passage of a novel?"
EFFECT_QUESTION = "Is this sound really heard in the scene at the place marked with « »: %s?"

_EFFECT_BEFORE = 260
_EFFECT_AFTER = 160


def mood_passage(plan: list[dict], index: int) -> str:
    """Đoạn để hỏi không khí của chunk ``index``: nó cùng hai chunk kề bên."""
    return "\n".join(item["text"].strip() for item in plan[max(0, index - 1):index + 2])


def effect_passage(plan: list[dict], index: int, start: int, end: int) -> str:
    """Ngữ cảnh quanh cụm từ ``[start:end]`` của chunk ``index``, cụm từ nằm trong « »."""
    text = plan[index]["text"]
    before, after = text[:start], text[end:]
    if len(before) < _EFFECT_BEFORE and index:
        before = plan[index - 1]["text"].strip() + "\n" + before
    if len(after) < _EFFECT_AFTER and index + 1 < len(plan):
        after = after + "\n" + plan[index + 1]["text"].strip()
    if len(before) > _EFFECT_BEFORE:
        before = "…" + before[-_EFFECT_BEFORE:].split(" ", 1)[-1]
    if len(after) > _EFFECT_AFTER:
        after = after[:_EFFECT_AFTER].rsplit(" ", 1)[0] + "…"
    return f"{before}« {text[start:end]} »{after}"


# ---------------------------------------------------------------------------
# Chạy model
# ---------------------------------------------------------------------------

_MODEL_FILES = ("model.onnx", "tokenizer.json", "scene.json")
_BATCH = 8
_OPTION_TOKENS = 48
_YES_NO = ("false: no, the statement does not hold", "true: yes, the statement holds")
_lock = threading.Lock()
_loaded: "_Runtime | None" = None


def model_dir() -> Path:
    # Nạp muộn: script train dùng lại câu hỏi ở trên trong môi trường không có app.config.
    from app.config import settings

    return Path(settings.data_root) / "models" / "scene"


def available() -> bool:
    return all((model_dir() / name).is_file() for name in _MODEL_FILES)


def effect_threshold() -> float:
    """Xác suất tối thiểu để đặt một hiệu ứng, chọn trên tập kiểm tra lúc xuất model."""
    try:
        return float(json.loads((model_dir() / "scene.json").read_text(encoding="utf-8"))["effect_threshold"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.5


class _Runtime:
    def __init__(self, directory: Path):
        import onnxruntime
        from tokenizers import Tokenizer

        self.config = json.loads((directory / "scene.json").read_text(encoding="utf-8"))
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        options = onnxruntime.SessionOptions()
        # Chừa nhân cho TTS và ffmpeg đang chạy cùng máy.
        options.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 4) // 2))
        self.session = onnxruntime.InferenceSession(str(directory / "model.onnx"), options,
                                                    providers=["CPUExecutionProvider"])

    def _encode(self, text: str) -> list[int]:
        return self.tokenizer.encode(text.replace(self.config["mask_token"], " "), add_special_tokens=False).ids

    def _head(self, kind: str, question: str, options: tuple[str, ...]) -> tuple[list[int], list[int]]:
        config = self.config
        parts = [[config["mask_id"], *self._encode(" " + option)[:_OPTION_TOKENS]] for option in options]
        budget = config["head_max_len"] - sum(map(len, parts))
        ids = [config["cls_id"], *self._encode(f"{kind} question: {question}")[:max(8, budget)], config["sep_id"]]
        markers = []
        for part in parts:
            markers.append(len(ids))
            ids += part
        return [*ids, config["sep_id"]], markers

    def ask(self, kind: str, requests: list[tuple[str, str]], options: tuple[str, ...]) -> np.ndarray:
        """Xác suất từng phương án cho mỗi ``(câu hỏi, đoạn văn)``."""
        config, heads, rows = self.config, {}, []
        for question, passage in requests:
            if question not in heads:
                heads[question] = self._head(kind, question, options)
            ids, markers = heads[question]
            room = max(0, config["max_len"] - len(ids) - 1)
            rows.append(([*ids, *self._encode(passage)[:room], config["sep_id"]], markers))
        out = np.zeros((len(rows), len(options)), dtype=np.float32)
        order = sorted(range(len(rows)), key=lambda i: len(rows[i][0]))
        for low in range(0, len(order), _BATCH):
            part = order[low:low + _BATCH]
            width = max(len(rows[i][0]) for i in part)
            ids = np.full((len(part), width), config["pad_id"], dtype=np.int64)
            mask = np.zeros_like(ids)
            for line, i in enumerate(part):
                ids[line, :len(rows[i][0])] = rows[i][0]
                mask[line, :len(rows[i][0])] = 1
            logits = self.session.run(["logits"], {
                "input_ids": ids, "attention_mask": mask,
                "marker_pos": np.array([rows[i][1] for i in part], dtype=np.int64),
                "marker_mask": np.ones((len(part), len(options)), dtype=bool),
                "qtype": np.full(len(part), config["qtypes"][kind], dtype=np.int64),
            })[0] / config["temperature"][kind]
            scaled = np.exp(logits - logits.max(axis=1, keepdims=True))
            out[part] = scaled / scaled.sum(axis=1, keepdims=True)
        return out


def _run(kind: str, requests: list[tuple[str, str]], options: tuple[str, ...]) -> np.ndarray:
    global _loaded
    if not requests:
        return np.zeros((0, len(options)), dtype=np.float32)
    with _lock:
        if _loaded is None:
            _loaded = _Runtime(model_dir())
        return _loaded.ask(kind, requests, options)


def release() -> None:
    """Trả lại vài trăm MB RAM; lần hỏi sau tự nạp lại (~2 giây)."""
    global _loaded
    with _lock:
        _loaded = None


def mood_probabilities(passages: list[str]) -> np.ndarray:
    """``[số đoạn, số không khí]`` theo thứ tự của ``MOODS``."""
    return _run("choice", [(MOOD_QUESTION, passage) for passage in passages],
                tuple(f"{name}: {meaning}" for name, meaning in MOODS.items()))


def effect_probabilities(requests: list[tuple[str, str]]) -> np.ndarray:
    """Xác suất mỗi ``(mô tả âm thanh, đoạn văn có « »)`` thật sự vang lên."""
    return _run("noul", [(EFFECT_QUESTION % sound, passage) for sound, passage in requests], _YES_NO)[:, 1]
