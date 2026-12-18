import ast
import json
from types import SimpleNamespace

from app import kaggle_model_cache as cache
from app.config import settings
from app.kaggle_api import KernelStatus


class Ctx:
    def __init__(self):
        self.logs = []

    def log(self, message, level=None):
        self.logs.append(message)

    def should_cancel(self):
        return False

    def heartbeat(self):
        pass


def _enable(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "kaggle_model_cache", True)
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "kaggle_poll_interval_seconds", 0)
    monkeypatch.setattr(cache.time, "sleep", lambda s: None)


def test_cache_notebook_is_valid_python_and_names_the_repo(tmp_path):
    path = cache.build_cache_notebook(tmp_path, model_id="zerotts", repo_id="zeroweight-ai/ZeroTTS",
                                      revision="abc123", allow_patterns=["onnx/*"])
    source = json.loads(path.read_text(encoding="utf-8"))["cells"][0]["source"]
    ast.parse(source)
    assert "REPO_ID = 'zeroweight-ai/ZeroTTS'" in source
    assert "REVISION = 'abc123'" in source
    assert cache.MARKER_FILE in source


def test_models_without_a_cache_get_no_sources(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path)
    assert cache.kernel_sources_for(Ctx(), None, "u", "voxcpm2") == []


def test_first_run_pushes_cache_kernel_then_reuses_it(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path)
    monkeypatch.setattr(cache, "latest_revision", lambda repo: "sha1")
    pushes = []
    monkeypatch.setattr(cache.kaggle_api, "push_kernel",
                        lambda account, pkg, meta: pushes.append(meta) or meta["id"])
    monkeypatch.setattr(cache.kaggle_api, "kernel_status", lambda account, ref: KernelStatus.COMPLETE)

    assert cache.kernel_sources_for(Ctx(), None, "u", "zerotts") == ["u/epub-tts-model-cache-zerotts"]
    assert len(pushes) == 1 and pushes[0]["enable_gpu"] is False
    # Same revision: attach without pushing again.
    assert cache.kernel_sources_for(Ctx(), None, "u", "zerotts") == ["u/epub-tts-model-cache-zerotts"]
    assert len(pushes) == 1
    # Upstream moved: rebuild.
    monkeypatch.setattr(cache, "latest_revision", lambda repo: "sha2")
    cache.kernel_sources_for(Ctx(), None, "u", "zerotts")
    assert len(pushes) == 2


def test_failed_cache_kernel_falls_back_to_no_sources(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path)
    monkeypatch.setattr(cache, "latest_revision", lambda repo: "sha1")
    monkeypatch.setattr(cache.kaggle_api, "push_kernel", lambda account, pkg, meta: meta["id"])
    monkeypatch.setattr(cache.kaggle_api, "kernel_status", lambda account, ref: KernelStatus.ERROR)
    assert cache.kernel_sources_for(Ctx(), None, "u", "zerotts") == []


def test_errors_never_escape(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path)
    monkeypatch.setattr(cache, "latest_revision", lambda repo: "sha1")

    def boom(*a, **k):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(cache.kaggle_api, "push_kernel", boom)
    ctx = Ctx()
    assert cache.kernel_sources_for(ctx, None, "u", "zerotts") == []
    assert any("Hugging Face" in m for m in ctx.logs)


def test_tts_kernel_metadata_carries_kernel_sources():
    from app.jobqueue.handlers import kaggle_tts

    meta = kaggle_tts._kernel_metadata("u", "s", kernel_sources=["u/epub-tts-model-cache-zerotts"])
    assert meta["kernel_sources"] == ["u/epub-tts-model-cache-zerotts"]
    assert kaggle_tts._kernel_metadata("u", "s")["kernel_sources"] == []