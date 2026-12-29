"""Tinh chỉnh Laya (laya-multilingual) thành model cảnh của app, trên GPU hoặc CPU.

Đọc data/scene_model/{mood,fx}.jsonl (sample.py) và nhãn {mood,fx}.labels.jsonl:
    mood: {"id", "mood", "alt", "sure"}      fx: {"id", "p"}
rồi lưu checkpoint đúng định dạng Laya vào data/scene_model/checkpoint. GPU T4 mất vài
phút (xem kaggle_train.py), CPU khoảng một giờ rưỡi.

    .venv-laya/Scripts/python scripts/scene_model/train.py [--epochs 4] [--threads 16]
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
import time
from pathlib import Path

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app import scene_model, sound_catalog  # noqa: E402

DATA = ROOT / "data" / "scene_model"
MOODS = list(scene_model.MOODS)
MOOD_SPEC = {"t": "choice", "ins": scene_model.MOOD_QUESTION, "crit": dict(scene_model.MOODS)}
SOUND = {effect.marker: effect.sound for effect in sound_catalog.CATALOG}


def effect_spec(name: str) -> dict:
    return {"t": "noul", "ins": scene_model.EFFECT_QUESTION % name, "crit": None}


def read(name: str) -> list[dict]:
    return [json.loads(line) for line in (DATA / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def mood_target(label: dict) -> list[float]:
    sure = min(0.95, max(0.4, float(label["sure"])))
    target = {mood: 0.0 for mood in MOODS}
    target[label["mood"]] = sure
    if label["alt"] != label["mood"]:
        target[label["alt"]] = (1 - sure) * 0.8
    rest = 1 - sum(target.values())
    return [value + rest / len(MOODS) for value in target.values()]


def load_rows() -> dict[str, list[dict]]:
    rows: dict[str, list[dict]] = {"train": [], "val": [], "test": []}
    for kind in ("mood", "fx"):
        labels = {item["id"]: item for item in read(f"{kind}.labels.jsonl")}
        for row in read(f"{kind}.jsonl"):
            label = labels.get(row["id"])
            if label is None:
                continue
            if kind == "mood":
                target = mood_target(label)
            else:
                yes = min(0.97, max(0.03, float(label["p"])))
                target = [1 - yes, yes]
            rows[row["split"]].append({**row, "kind": kind, "label": label, "target": target})
    return rows


class Encoder:
    def __init__(self, tok, max_len: int, head_max_len: int):
        self.tok, self.max_len, self.head_max_len = tok, max_len, head_max_len

    def __call__(self, row: dict, rng: random.Random | None = None) -> dict:
        from laya.common import QTYPES, build_sequence

        order = None
        if row["kind"] == "mood":
            spec, size = MOOD_SPEC, len(MOODS)
            if rng is not None:
                order = rng.sample(range(size), size)
        else:
            # Lúc train đôi khi hỏi bằng tên tiếng Việt, để hiệu ứng người dùng tự thêm
            # (không có mô tả tiếng Anh) vẫn hỏi được.
            name = row["effect"] if rng is not None and rng.random() < 0.3 else SOUND[row["effect"]]
            spec, size = effect_spec(name), 2
        ids, markers = build_sequence(self.tok, row["text"], spec, self.max_len, self.head_max_len, option_order=order)
        assert len(markers) == size, (len(markers), size)
        target = row["target"] if order is None else [row["target"][i] for i in order]
        return {"ids": ids, "markers": markers, "qtype": QTYPES[spec["t"]], "target": target, "label": -1,
                "episode": 0, "ep_step": 0, "ep_len": 1}


def forward(model, items: list[dict], pad: int):
    from laya.common import collate_items

    device = next(model.parameters()).device
    batch = {key: value.to(device) if torch.is_tensor(value) else value for key, value in collate_items([items], pad).items()}
    with torch.autocast(device.type, dtype=torch.float16, enabled=device.type == "cuda"):
        logits, _ = model(batch["input_ids"], batch["attention_mask"], batch["marker_pos"], batch["marker_mask"], batch["qtype"])
    return logits.float(), batch


@torch.no_grad()
def predict(model, encoder: Encoder, rows: list[dict]) -> list[np.ndarray]:
    model.eval()
    items = [encoder(row) for row in rows]
    order = sorted(range(len(items)), key=lambda i: len(items[i]["ids"]))
    out: list = [None] * len(items)
    for low in range(0, len(order), 16):
        part = order[low:low + 16]
        logits, _ = forward(model, [items[i] for i in part], encoder.tok.pad_token_id)
        for i, line in zip(part, logits.cpu().numpy()):
            out[i] = line[:len(items[i]["target"])]
    return out


def softmax(logits: np.ndarray, temperature: float = 1.0) -> np.ndarray:
    scaled = logits / temperature
    scaled = np.exp(scaled - scaled.max())
    return scaled / scaled.sum()


def average_precision(scores: np.ndarray, truth: np.ndarray) -> float:
    hits = truth[np.argsort(-scores)]
    return float((np.cumsum(hits) / np.arange(1, len(hits) + 1) * hits).sum() / max(1, hits.sum()))


def report(rows: list[dict], logits: list[np.ndarray], temperature: dict[str, float] | None = None) -> dict:
    temperature = temperature or {"mood": 1.0, "fx": 1.0}
    probs = [softmax(line, temperature[row["kind"]]) for row, line in zip(rows, logits)]
    loss = {kind: float(np.mean([-(np.array(r["target"]) * np.log(p + 1e-9)).sum()
                                 for r, p in zip(rows, probs) if r["kind"] == kind])) for kind in ("mood", "fx")}
    mood = [(MOODS[int(p.argmax())], r["label"]) for r, p in zip(rows, probs) if r["kind"] == "mood"]
    score = np.array([p[1] for r, p in zip(rows, probs) if r["kind"] == "fx"])
    truth = np.array([r["label"]["p"] >= 0.5 for r in rows if r["kind"] == "fx"], dtype=float)
    picked = score >= 0.5
    return {
        "loss": round(loss["mood"] + loss["fx"], 4),
        "mood_dung": round(float(np.mean([guess == label["mood"] for guess, label in mood])), 3),
        "mood_chap_nhan": round(float(np.mean([guess in (label["mood"], label["alt"]) for guess, label in mood])), 3),
        "fx_dung": round(float((picked == truth).mean()), 3),
        "fx_chinh_xac": round(float(truth[picked].mean()) if picked.any() else 0.0, 3),
        "fx_bao_phu": round(float(picked[truth == 1].mean()), 3),
        "fx_ap": round(average_precision(score, truth), 3),
        "fx_ti_le_dung_neu_khong_loc": round(float(truth.mean()), 3),
    }


def fit_temperature(rows, logits, kind: str) -> float:
    pairs = [(np.array(r["target"]), line) for r, line in zip(rows, logits) if r["kind"] == kind]
    grid = np.arange(0.5, 3.01, 0.05)
    losses = [np.mean([-(t * np.log(softmax(line, temp) + 1e-9)).sum() for t, line in pairs]) for temp in grid]
    return round(float(grid[int(np.argmin(losses))]), 2)


def batches(items: list[tuple[int, int]], size: int, rng: random.Random) -> list[list[int]]:
    """Batch gồm các chuỗi dài gần bằng nhau: trên CPU, padding là thời gian mất trắng."""
    items = sorted(items, key=lambda item: item[1] + rng.uniform(-30, 30))
    out = [[index for index, _ in items[low:low + size]] for low in range(0, len(items), size)]
    rng.shuffle(out)
    return out


def keep(model, tok, cfg: dict, encoder: Encoder, rows: dict, val_logits: list, out: Path) -> dict:
    """Hiệu chỉnh trên val, lưu checkpoint và dự đoán, trả về điểm test."""
    from laya.train import save_checkpoint

    temperature = {kind: fit_temperature(rows["val"], val_logits, kind) for kind in ("mood", "fx")}
    save_checkpoint(model, tok, {**cfg, "max_len": 640, "temperature": [temperature["mood"], 1.0, temperature["fx"]],
                                 "temperature_by_options": {}}, str(out / "checkpoint"))
    test_logits = predict(model, encoder, rows["test"])
    np.savez(out / "predictions.npz", **{
        f"{split}_{kind}": np.array([softmax(line, temperature[kind]) for row, line in zip(rows[split], values) if row["kind"] == kind])
        for split, values in (("val", val_logits), ("test", test_logits)) for kind in ("mood", "fx")})
    return {"loss": report(rows["val"], val_logits)["loss"], "test": report(rows["test"], test_logits, temperature),
            "temperature": temperature}


def soup(folders: list[Path], out: Path) -> None:
    """Trung bình trọng số các bản train từ cùng một gốc: thường tổng quát tốt hơn từng bản,
    mà lúc chạy vẫn chỉ là một model."""
    from laya.train import load_checkpoint

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model, tok, cfg = load_checkpoint(str(folders[0] / "checkpoint"))
    total = {name: value.clone() for name, value in model.state_dict().items()}
    for folder in folders[1:]:
        for name, value in load_checkpoint(str(folder / "checkpoint"))[0].state_dict().items():
            if value.is_floating_point():
                total[name] += value
    model.load_state_dict({name: value / len(folders) if value.is_floating_point() else value for name, value in total.items()})
    model.to(device)
    out.mkdir(parents=True, exist_ok=True)
    rows, encoder = load_rows(), Encoder(tok, 640, cfg.get("head_max_len", 256))
    best = keep(model, tok, cfg, encoder, rows, predict(model, encoder, rows["val"]), out)
    (out / "training.json").write_text(json.dumps({"best": best, "soup": [f.name for f in folders]}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("XONG", json.dumps(best, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--soup", type=Path, nargs="+", help="không train: trung bình các thư mục kết quả này vào --out")
    parser.add_argument("--epochs", type=int, default=4)
    parser.add_argument("--batch", type=int, default=12)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--head-lr", type=float, default=1e-4)
    parser.add_argument("--threads", type=int, default=16)
    parser.add_argument("--cpu-mask", type=int, default=0,
                        help="chỉ chạy trên các nhân này; CPU lai nên ghim vào nhân nhanh (65535 = 16 luồng đầu)")
    parser.add_argument("--freeze-layers", type=int, default=6, help="số lớp encoder dưới cùng giữ nguyên")
    parser.add_argument("--fraction", type=float, default=1.0, help="chỉ dùng một phần dữ liệu train (đo đường học)")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, default=DATA, help="thư mục nhận checkpoint, training.json, predictions.npz")
    parser.add_argument("--limit-steps", type=int, default=0, help="chạy thử vài bước để đo tốc độ")
    args = parser.parse_args()
    if args.soup:
        soup(args.soup, args.out)
        return
    if args.cpu_mask and sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        kernel.SetProcessAffinityMask(kernel.GetCurrentProcess(), args.cpu_mask)
    torch.set_num_threads(args.threads)
    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    from huggingface_hub import snapshot_download
    from laya.train import load_checkpoint

    base = Path(snapshot_download("convaiinnovations/laya", allow_patterns=["multilingual/*"])) / "multilingual"
    model, tok, cfg = load_checkpoint(str(base))
    model.to(device)
    encoder = Encoder(tok, 640, cfg.get("head_max_len", 256))
    rows = load_rows()
    if args.fraction < 1:
        rows["train"] = random.Random(1).sample(rows["train"], int(len(rows["train"]) * args.fraction))
    print({split: len(items) for split, items in rows.items()}, flush=True)
    lengths = [len(encoder(row)["ids"]) for row in rows["train"]]
    print("độ dài chuỗi p50/p95/max", np.percentile(lengths, [50, 95, 100]), flush=True)

    history = []
    if not args.limit_steps:
        for split in ("val", "test"):
            zero = report(rows[split], predict(model, encoder, rows[split]))
            history.append({"epoch": 0, "split": split, **zero})
            print("chưa train", split, zero, flush=True)

    for name, parameter in model.named_parameters():
        layer = re.match(r"encoder\.layers\.(\d+)\.", name)
        if "embeddings" in name or name.startswith("act_head") or (layer and int(layer[1]) < args.freeze_layers):
            parameter.requires_grad_(False)
    groups = [{"params": [p for n, p in model.named_parameters() if p.requires_grad and n.startswith("encoder.")], "lr": args.lr},
              {"params": [p for n, p in model.named_parameters() if p.requires_grad and not n.startswith("encoder.")], "lr": args.head_lr}]
    optimizer = torch.optim.AdamW(groups, weight_decay=0.01)
    total = math.ceil(len(rows["train"]) / args.batch) * args.epochs
    warmup = max(1, total // 12)
    scheduler = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda step: min((step + 1) / warmup, 0.02 + 0.98 * 0.5 * (1 + math.cos(math.pi * min(1.0, step / total)))))
    scaler = torch.amp.GradScaler(device.type, enabled=device.type == "cuda")
    best, step, started = None, 0, time.time()
    for epoch in range(1, args.epochs + 1):
        model.train()
        running = []
        for part in batches(list(enumerate(lengths)), args.batch, rng):
            logits, batch = forward(model, [encoder(rows["train"][i], rng) for i in part], tok.pad_token_id)
            loss = -(batch["target"] * torch.log_softmax(logits, -1).masked_fill(~batch["marker_mask"], 0.0)).sum(-1).mean()
            scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_([p for g in groups for p in g["params"]], 1.0)
            scaler.step(optimizer)
            scaler.update()
            scheduler.step()
            optimizer.zero_grad(set_to_none=True)
            running.append(loss.item())
            step += 1
            if step % 25 == 0 or args.limit_steps:
                spent = time.time() - started
                print(f"epoch {epoch} bước {step}/{total} loss {np.mean(running[-25:]):.3f} "
                      f"{spent / step:.1f}s/bước còn {(total - step) * spent / step / 60:.0f} phút", flush=True)
            if args.limit_steps and step >= args.limit_steps:
                return
        val_logits = predict(model, encoder, rows["val"])
        result = report(rows["val"], val_logits)
        history.append({"epoch": epoch, "split": "val", "train_loss": round(float(np.mean(running)), 4), **result})
        print("val", history[-1], flush=True)
        if best is None or result["loss"] < best["loss"]:
            best = {"epoch": epoch, **keep(model, tok, cfg, encoder, rows, val_logits, args.out)}
            print("test (epoch tốt nhất tới giờ)", best, flush=True)
        (args.out / "training.json").write_text(json.dumps({"best": best, "history": history}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("XONG", json.dumps(best, ensure_ascii=False))


if __name__ == "__main__":
    main()
