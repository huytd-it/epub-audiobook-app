"""Xuất checkpoint Laya đã train sang ONNX 8 bit cho app và đo lại trên tập test.

    .venv-laya/Scripts/python scripts/scene_model/export.py

Ghi data/models/scene/{model.onnx, tokenizer.json, scene.json}. Bản cũ chỉ bị thay khi bản
mới cho kết quả gần như bản gốc.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from train import DATA, MOODS, SOUND, Encoder, load_rows, predict, report, softmax  # noqa: E402

from app import scene_model  # noqa: E402

TARGET = ROOT / "data" / "models" / "scene"
# Đặt nhầm một tiếng động khó chịu hơn bỏ sót một tiếng, coi như gấp rưỡi: ngưỡng tối ưu
# của xác suất đã hiệu chỉnh là 1,5 / (1,5 + 1).
EFFECT_THRESHOLD = 0.6


class Exported(torch.nn.Module):
    """Phần cần cho câu trả lời: bỏ nhánh act_head của Laya."""

    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, input_ids, attention_mask, marker_pos, marker_mask, qtype):
        return self.model(input_ids, attention_mask, marker_pos, marker_mask, qtype)[0]


def export(model, encoder: Encoder, rows: list[dict], path: Path) -> None:
    import laya.common
    from laya.common import collate_items

    # Hai đường tắt cho CPU của laya rẽ nhánh theo dữ liệu, không trace được.
    laya.common._can_use_cpu_windows = lambda *_: False
    laya.common._can_use_cpu_head = lambda *_: False
    batch = collate_items([[encoder(row) for row in rows[:3]]], encoder.tok.pad_token_id)
    names = ["input_ids", "attention_mask", "marker_pos", "marker_mask", "qtype"]
    n, length, options = (torch.export.Dim(name, min=1, max=high) for name, high in (("n", 64), ("length", 4096), ("options", 32)))
    shapes = {"input_ids": {0: n, 1: length}, "attention_mask": {0: n, 1: length}, "marker_pos": {0: n, 1: options},
              "marker_mask": {0: n, 1: options}, "qtype": {0: n}}
    torch.onnx.export(Exported(model).eval(), tuple(batch[name] for name in names), str(path), input_names=names,
                      output_names=["logits"], dynamic_shapes=shapes, dynamo=True, external_data=True)


def compress(source: Path, target: Path) -> None:
    """Trọng số MatMul còn 8 bit theo từng khối 32, bảng từ vựng về đúng 16 bit như checkpoint.

    Không dùng quantize_dynamic: nó nén cả giá trị trung gian, mà mmBERT có vài giá trị rất
    lớn nên câu trả lời lệch hẳn (khớp bản gốc chỉ 77%, cách này khớp gần như tuyệt đối).
    """
    import onnx
    from onnx import TensorProto, helper, numpy_helper
    from onnxruntime.quantization.matmul_nbits_quantizer import MatMulNBitsQuantizer

    quantizer = MatMulNBitsQuantizer(onnx.load(str(source)), bits=8, block_size=32, is_symmetric=True, accuracy_level=1)
    quantizer.process()
    model = quantizer.model.model
    tables = {item.name: item for item in model.graph.initializer
              if item.data_type == TensorProto.FLOAT and len(item.dims) == 2 and item.dims[0] > 50_000}
    nodes = []
    for node in model.graph.node:
        nodes.append(node)
        if node.op_type == "Gather" and node.input[0] in tables:
            output = node.output[0]
            node.output[0] = f"{output}_half"
            nodes.append(helper.make_node("Cast", [node.output[0]], [output], to=TensorProto.FLOAT))
    for name, item in tables.items():
        if any(name in node.input for node in model.graph.node if node.op_type != "Gather"):
            raise RuntimeError(f"bảng {name} còn được dùng ở chỗ khác")
        item.CopyFrom(numpy_helper.from_array(numpy_helper.to_array(item).astype(np.float16), name))
    del model.graph.node[:]
    model.graph.node.extend(nodes)
    del model.graph.value_info[:]
    onnx.save(model, str(target))

def main() -> None:
    from laya.train import load_checkpoint

    torch.set_num_threads(16)
    model, tok, cfg = load_checkpoint(str(DATA / "checkpoint"))
    model.eval()
    encoder = Encoder(tok, cfg["max_len"], cfg["head_max_len"])
    rows = load_rows()["test"]
    temperature = {"mood": cfg["temperature"][0], "fx": cfg["temperature"][2]}
    original = predict(model, encoder, rows)

    work = TARGET.with_name("scene.new")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    raw = work / "raw"
    raw.mkdir()
    export(model, encoder, [r for r in rows if r["kind"] == "mood"], raw / "model.onnx")
    compress(raw / "model.onnx", work / "model.onnx")
    shutil.rmtree(raw)
    shutil.copy(DATA / "checkpoint" / "tokenizer" / "tokenizer.json", work / "tokenizer.json")
    (work / "scene.json").write_text(json.dumps({
        "max_len": cfg["max_len"], "head_max_len": cfg["head_max_len"], "mask_token": tok.mask_token,
        "mask_id": tok.mask_token_id, "cls_id": tok.cls_token_id, "sep_id": tok.sep_token_id, "pad_id": tok.pad_token_id,
        "qtypes": {"choice": 0, "noul": 2}, "temperature": {"choice": temperature["mood"], "noul": temperature["fx"]},
        "effect_threshold": EFFECT_THRESHOLD,
    }, indent=1), encoding="utf-8")

    # Chấm bằng đúng code app dùng lúc ghép patch.
    scene_model.model_dir = lambda: work
    started = time.time()
    mood_rows, fx_rows = ([r for r in rows if r["kind"] == kind] for kind in ("mood", "fx"))
    moods = scene_model.mood_probabilities([row["text"] for row in mood_rows])
    spent = time.time() - started
    effects = scene_model.effect_probabilities([(SOUND[row["effect"]], row["text"]) for row in fx_rows])
    reference = [softmax(line, temperature[row["kind"]]) for row, line in zip(rows, original)]
    mood_ref = np.array([p for row, p in zip(rows, reference) if row["kind"] == "mood"])
    fx_ref = np.array([p[1] for row, p in zip(rows, reference) if row["kind"] == "fx"])
    agree = float((moods.argmax(1) == mood_ref.argmax(1)).mean())
    truth = np.array([row["label"]["p"] >= 0.5 for row in fx_rows])
    summary = {
        "goc": report(rows, original, temperature),
        "mood_dung": round(float(np.mean([MOODS[i] == r["label"]["mood"] for i, r in zip(moods.argmax(1), mood_rows)])), 3),
        "mood_khop_ban_goc": round(agree, 3),
        "fx_lech_trung_binh": round(float(np.abs(effects - fx_ref).mean()), 4),
        "nguong": {f"{t:.1f}": {"chinh_xac": round(float(truth[effects >= t].mean()), 3), "bao_phu": round(float((effects[truth] >= t).mean()), 3)}
                   for t in (0.4, 0.5, 0.6, 0.7, 0.8)},
        "ms_moi_doan": round(spent / len(mood_rows) * 1000, 1),
        "MB": round((work / "model.onnx").stat().st_size / 1e6),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if agree < 0.97 or summary["fx_lech_trung_binh"] > 0.02:
        raise SystemExit("bản nén lệch bản gốc quá nhiều, giữ model đang dùng")
    scene_model.release()
    old = TARGET.with_name("scene.old")
    shutil.rmtree(old, ignore_errors=True)
    if TARGET.exists():
        os.replace(TARGET, old)
    os.replace(work, TARGET)
    shutil.rmtree(old, ignore_errors=True)
    (DATA / "export.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
