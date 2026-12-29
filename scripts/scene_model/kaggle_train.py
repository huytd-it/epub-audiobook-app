"""Train model cảnh trên GPU của Kaggle rồi tải checkpoint tốt nhất về máy.

    python scripts/scene_model/kaggle_train.py push [--account 1]
    python scripts/scene_model/kaggle_train.py wait

Dữ liệu (đoạn trích truyện + nhãn) lên thành dataset RIÊNG TƯ của tài khoản đó, kernel cũng
riêng tư. Chạy vài cấu hình rồi trung bình trọng số của chúng; bản có loss thấp nhất trên val được chọn.
"""
from __future__ import annotations

import argparse
import json
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app import kaggle_accounts, kaggle_api  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import connect  # noqa: E402

DATA = Path(settings.data_root) / "scene_model"
STATE = DATA / "kaggle.json"
RUNS = {
    "a": "--epochs 4 --lr 3e-5 --batch 16 --freeze-layers 0 --seed 7",
    "b": "--epochs 4 --lr 6e-5 --batch 16 --freeze-layers 0 --seed 11",
    "c": "--epochs 4 --lr 3e-5 --batch 16 --freeze-layers 0 --seed 21",
    "d": "--epochs 4 --lr 5e-5 --batch 16 --freeze-layers 0 --seed 33",
}
CELL = r'''
import glob, json, os, shutil, subprocess, sys, zipfile
work = "/kaggle/working/job"
os.makedirs(work, exist_ok=True)
found = [p for p in glob.glob("/kaggle/input/**/train.py", recursive=True)]
if found:
    shutil.copytree(os.path.abspath(os.path.join(os.path.dirname(found[0]), "..", "..")), work, dirs_exist_ok=True)
else:
    zipfile.ZipFile(glob.glob("/kaggle/input/**/*.zip", recursive=True)[0]).extractall(work)
with open("/kaggle/working/laya.txt", "w") as handle:
    handle.write("laya @ https://files.pythonhosted.org/packages/b3/40/d079924e103958716236e906aeba81ba75a2b530de12c807f44e2e913675/laya-0.7.1-py3-none-any.whl#sha256=e568115c0faa48797630f9661bbbefec37485d3ec0120c1069a31f69ffe8448b")
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", "/kaggle/working/laya.txt"], check=True)
runs = json.loads(%r)
scores = {}
for name, args in runs.items():
    out = f"/kaggle/working/runs/{name}"
    print("=====", name, args, flush=True)
    code = subprocess.run([sys.executable, "scripts/scene_model/train.py", "--threads", "4", "--out", out, *args.split()], cwd=work).returncode
    print("exit", code, flush=True)
    if code == 0:
        scores[name] = json.load(open(f"{out}/training.json"))
good = sorted(scores, key=lambda n: scores[n]["best"]["loss"])
for size in range(2, len(good) + 1):
    name = f"tron{size}"
    out = f"/kaggle/working/runs/{name}"
    print("=====", name, good[:size], flush=True)
    code = subprocess.run([sys.executable, "scripts/scene_model/train.py", "--out", out, "--soup",
                           *[f"/kaggle/working/runs/{n}" for n in good[:size]]], cwd=work).returncode
    if code == 0:
        scores[name] = json.load(open(f"{out}/training.json"))
os.makedirs("/kaggle/working/result", exist_ok=True)
json.dump(scores, open("/kaggle/working/result/scores.json", "w"), ensure_ascii=False)
best = min(scores, key=lambda n: scores[n]["best"]["loss"])
print("CHON", best, flush=True)
for name in ("training.json", "predictions.npz"):
    shutil.copy(f"/kaggle/working/runs/{best}/{name}", f"/kaggle/working/result/{name}")
shutil.make_archive("/kaggle/working/result/checkpoint", "zip", f"/kaggle/working/runs/{best}/checkpoint")
shutil.rmtree("/kaggle/working/runs"); shutil.rmtree(work)
'''


def _account(account_id: int):
    conn = connect(str(settings.db_path))
    try:
        return kaggle_accounts.api_ref(conn, kaggle_accounts.get_account(conn, account_id))
    finally:
        conn.close()


def push(account_id: int) -> None:
    account = _account(account_id)
    quota = kaggle_api.gpu_quota(account)
    print(f"GPU còn {quota.remaining_seconds / 3600:.1f} giờ")
    if quota.remaining_seconds < 3600:
        raise SystemExit("không đủ hạn mức GPU")
    slug = f"scene-train-{secrets.token_hex(4)}"
    with tempfile.TemporaryDirectory() as folder:
        package = Path(folder)
        for name in ("app/scene_model.py", "app/sound_catalog.py", "scripts/scene_model/train.py"):
            target = package / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, target)
        (package / "app" / "__init__.py").write_text("", encoding="utf-8")
        (package / "data" / "scene_model").mkdir(parents=True)
        for name in ("mood.jsonl", "fx.jsonl", "mood.labels.jsonl", "fx.labels.jsonl"):
            shutil.copy(DATA / name, package / "data" / "scene_model" / name)
        # Kaggle không cho kernel trùng tiêu đề với dataset.
        dataset = kaggle_api.create_dataset(account, package, f"{slug}-data", f"{slug}-data")
        print("dataset", dataset, flush=True)
        for _ in range(60):
            try:
                if kaggle_api.dataset_status(account, dataset) == "ready":
                    break
            except RuntimeError as exc:
                # Ngay sau khi tạo, Kaggle trả 403 cho tới khi dataset hiện ra với chính chủ.
                if "HTTP 403" not in str(exc) and "HTTP 404" not in str(exc):
                    raise
            time.sleep(5)
        else:
            raise SystemExit("dataset chưa sẵn sàng sau 5 phút")
        notebook = {"cells": [{"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
                               "source": CELL % json.dumps(RUNS)}],
                    "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"}},
                    "nbformat": 4, "nbformat_minor": 5}
        (package / "train.ipynb").write_text(json.dumps(notebook), encoding="utf-8")
        kernel = kaggle_api.push_kernel(account, package, {
            "id": f"{account.username}/{slug}", "title": slug, "code_file": "train.ipynb", "is_private": True,
            "enable_gpu": True, "enable_internet": True, "dataset_sources": [dataset], "machine_shape": "NvidiaTeslaT4"})
    STATE.write_text(json.dumps({"account": account_id, "kernel": kernel, "dataset": dataset}), encoding="utf-8")
    print("đã đẩy", kernel)


def wait() -> None:
    state = json.loads(STATE.read_text(encoding="utf-8"))
    account = _account(state["account"])
    while (status := kaggle_api.kernel_status(account, state["kernel"])) in (
            kaggle_api.KernelStatus.QUEUED, kaggle_api.KernelStatus.RUNNING):
        time.sleep(30)
    print("kernel:", status)
    log = kaggle_api.kernel_log(account, state["kernel"])
    (DATA / "kaggle.log").write_text(log, encoding="utf-8")
    if status != kaggle_api.KernelStatus.COMPLETE:
        raise SystemExit(log[-4000:])
    username, slug = state["kernel"].split("/")
    listing = kaggle_api._rpc(kaggle_api._request, account, "kernels.KernelsApiService", "ListKernelSessionOutput",
                              {"userName": username, "kernelSlug": slug, "pageSize": 100})
    target = DATA / "kaggle_result"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir()
    for entry in listing.get("files") or []:
        name = str(entry.get("fileName") or "").replace("\\", "/")
        if name in ("result/scores.json", "result/training.json", "result/predictions.npz", "result/checkpoint.zip"):
            content = kaggle_api._call(kaggle_api._request, entry["url"], method="GET", headers={})
            (target / Path(name).name).write_bytes(content if isinstance(content, (bytes, bytearray)) else (
                json.dumps(content) if isinstance(content, dict) else content).encode("utf-8"))
    shutil.unpack_archive(target / "checkpoint.zip", DATA / "checkpoint")
    for name in ("training.json", "predictions.npz"):
        shutil.copy(target / name, DATA / name)
    print("đã tải checkpoint")
    delete_dataset(account, state["dataset"])


def delete_dataset(account, ref: str) -> None:
    """Xong việc thì xoá đoạn trích truyện khỏi Kaggle."""
    owner, slug = ref.split("/")
    try:
        kaggle_api._rpc(kaggle_api._request, account, "datasets.DatasetApiService", "DeleteDataset",
                        {"ownerSlug": owner, "datasetSlug": slug})
        print("đã xoá dataset", ref)
    except RuntimeError as exc:
        print(f"chưa xoá được dataset {ref}, xoá tay trên Kaggle: {exc}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("push", "wait"))
    parser.add_argument("--account", type=int, default=1)
    args = parser.parse_args()
    push(args.account) if args.step == "push" else wait()
