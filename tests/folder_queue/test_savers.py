"""Saver behaviour tests: completion wiring, text/video file writing.

nodes.py imports ComfyUI/torch, so they are stubbed in sys.modules and the
module is loaded by path inside a synthetic package (for its relative
ledger import). The ledger itself is the real one.
"""

import importlib.util
import json
import os
import sys
import types
from unittest import mock

_PACK_DIR = os.path.join(os.path.dirname(__file__), "..", "..",
                         "nodes", "folder_queue")

# --- stubs for everything nodes.py imports from ComfyUI -------------------
for _name in ("numpy", "torch"):
    sys.modules[_name] = mock.MagicMock()
_pil = mock.MagicMock()
sys.modules["PIL"] = _pil

_folder_paths = types.ModuleType("folder_paths")
_OUT = {"dir": None}


def _get_save_image_path(prefix, outdir, w, h):
    subfolder, fname = os.path.split(prefix)
    full = os.path.join(outdir, subfolder) if subfolder else outdir
    os.makedirs(full, exist_ok=True)
    counter = 1 + sum(1 for f in os.listdir(full) if f.startswith(fname + "_"))
    return full, fname, counter, subfolder, prefix


_folder_paths.get_save_image_path = _get_save_image_path
_folder_paths.get_output_directory = lambda: _OUT["dir"]
_folder_paths.get_user_directory = lambda: _OUT["dir"]
sys.modules["folder_paths"] = _folder_paths

_comfy = types.ModuleType("comfy")
_comfy.__path__ = []
sys.modules["comfy"] = _comfy
_cli = types.ModuleType("comfy.cli_args")
_cli.args = types.SimpleNamespace(base_directory=None, disable_metadata=True)
sys.modules["comfy.cli_args"] = _cli
_mm = types.ModuleType("comfy.model_management")


class _Interrupt(Exception):
    pass


_mm.InterruptProcessingException = _Interrupt
sys.modules["comfy.model_management"] = _mm

_api = types.ModuleType("comfy_api")
_api.__path__ = []
sys.modules["comfy_api"] = _api
_latest = types.ModuleType("comfy_api.latest")


class _VideoContainer:
    def __init__(self, name):
        self.name = name

    @staticmethod
    def get_extension(name):
        return {"mp4": "mp4", "mkv": "mkv", "webm": "webm", "mov": "mov"}[name]


class _VideoCodec:
    def __init__(self, name):
        self.name = name


_latest.Types = types.SimpleNamespace(
    VideoContainer=_VideoContainer, VideoCodec=_VideoCodec)
sys.modules["comfy_api.latest"] = _latest

# --- load ledger + nodes as a synthetic package ----------------------------
_pkg = types.ModuleType("fq")
_pkg.__path__ = [_PACK_DIR]
sys.modules["fq"] = _pkg


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(
        modname, os.path.join(_PACK_DIR, filename))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    return mod


ledger = _load("fq.ledger", "ledger.py")
nodes = _load("fq.nodes", "nodes.py")


def _claimed_folder(tmp_path):
    """Folder with two images, first one claimed. Returns (folder, claim)."""
    folder = str(tmp_path / "imgs")
    os.makedirs(folder)
    for name in ("a1.png", "a2.png"):
        with open(os.path.join(folder, name), "wb") as f:
            f.write(b"x" * 10)
    lp = os.path.join(folder, ledger.LEDGER_FILENAME)
    claim = ledger.claim_next(folder, lp, "prompt-1")
    assert claim is not None and claim.entry.filename == "a1.png"
    return folder, claim


def test_completion_both_wired_marks_done(tmp_path):
    folder, claim = _claimed_folder(tmp_path)
    suffix = nodes._completion_status(
        claim.claim_id, claim.ledger_path, "out/a1_00001.txt")
    assert "marked done: a1.png" in suffix
    st = ledger.status(folder, claim.ledger_path)
    assert st["completed"] == ["a1.png"] and st["next"] == "a2.png"


def test_completion_missing_ledger_path_warns_and_does_not_complete(tmp_path):
    folder, claim = _claimed_folder(tmp_path)
    suffix = nodes._completion_status(claim.claim_id, None, "out/x.txt")
    assert "ledger_path not connected" in suffix
    assert "NOT marked done" in suffix
    st = ledger.status(folder, claim.ledger_path)
    assert st["completed"] == []  # the 1/N-forever bug, now visible


def test_completion_nothing_wired_is_quiet():
    assert nodes._completion_status(None, None, "out/x.txt") == ""


def test_save_text_writes_named_file_and_completes(tmp_path):
    _OUT["dir"] = str(tmp_path / "out")
    folder, claim = _claimed_folder(tmp_path)
    saver = nodes.FolderQueueSaveText()
    out = saver.save_and_complete(
        "a caption", filename_prefix="captions", format="txt",
        filename=claim.entry.stem, claim_id=claim.claim_id,
        ledger_path=claim.ledger_path)
    saved_rel = out["result"][1]
    assert saved_rel == os.path.join("captions", "a1_00001.txt")
    with open(os.path.join(_OUT["dir"], saved_rel), encoding="utf-8") as f:
        assert f.read() == "a caption"
    assert "marked done: a1.png" in out["result"][2]
    rec = ledger.load_ledger(claim.ledger_path)["completed"]["a1.png"]
    assert rec["output"] == saved_rel


def test_save_text_json_pretty_prints(tmp_path):
    _OUT["dir"] = str(tmp_path / "out")
    saver = nodes.FolderQueueSaveText()
    out = saver.save_and_complete('{"b":1}', format="json")
    with open(os.path.join(_OUT["dir"], out["result"][1]),
              encoding="utf-8") as f:
        assert json.load(f) == {"b": 1}
        f.seek(0)
        assert "\n" in f.read()  # indented, not the raw one-liner


class _FakeVideo:
    def __init__(self):
        self.saved = None

    def get_dimensions(self):
        return (16, 16)

    def save_to(self, path, format=None, codec=None, metadata=None):
        self.saved = (path, format.name, codec.name)
        with open(path, "wb") as f:
            f.write(b"video-bytes")


def test_save_video_writes_and_completes(tmp_path):
    _OUT["dir"] = str(tmp_path / "out")
    folder, claim = _claimed_folder(tmp_path)
    video = _FakeVideo()
    saver = nodes.FolderQueueSaveVideo()
    out = saver.save_and_complete(
        video, filename_prefix="clips", format="auto", codec="auto",
        filename=claim.entry.stem, claim_id=claim.claim_id,
        ledger_path=claim.ledger_path)
    saved_rel = out["result"][1]
    assert saved_rel == os.path.join("clips", "a1_00001_.mp4")
    assert video.saved[1:] == ("mp4", "auto")
    assert os.path.isfile(os.path.join(_OUT["dir"], saved_rel))
    assert "marked done: a1.png" in out["result"][2]


def test_parse_extensions_normalizes_and_rejects():
    assert nodes._parse_extensions(".txt, md;JSON txt") == (
        ".txt", ".md", ".json")
    assert nodes._parse_extensions("", (".txt", ".md")) == (".txt", ".md")
    try:
        nodes._parse_extensions("../txt")
    except ValueError:
        pass
    else:
        raise AssertionError("path-like extension must be rejected")


def test_text_loader_progression_and_failed_run_retry(tmp_path):
    folder = str(tmp_path / "prompts")
    os.makedirs(folder)
    files = {"p10.txt": "ten", "p2.txt": "two", "p1.md": "one",
             "ignored.png": "not a prompt"}
    for name, text in files.items():
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(text)
    loader = nodes.FolderQueueLoadText()

    def load(prompt_obj):
        return loader.load_next(
            folder, "name_natural", False, "in_folder", "stop_prompt",
            extensions=".txt,.md", prompt=prompt_obj)["result"]

    first = load({})
    assert first[0] == "one" and first[1] == "p1.md"
    assert first[6].startswith("1/3 ")

    retry = load({})  # previous run never saved, orphan claim released
    assert retry[0] == "one" and retry[1] == "p1.md"

    assert ledger.complete_claim(retry[5], retry[4], output="out.png")
    second = load({})
    assert second[0] == "two" and second[1] == "p2.txt"
    assert second[7:] == (2, 3, 1)

    report = nodes.FolderQueueStatus().report(
        folder, "name_natural", False, "in_folder", "status_only",
        extensions=".txt,.md")["result"][0]
    # p2 is the live claim from `second`, so the next unclaimed file is p10.
    assert "Processed 1/3" in report and "Next: p10.txt" in report


def test_loader_display_names():
    display = nodes.NODE_DISPLAY_NAME_MAPPINGS
    assert display["FolderQueueLoadImage"] == \
        "Load Next Image From Folder (Queue)"
    assert display["FolderQueueLoadText"] == \
        "Load Next Text Prompt From Folder (Queue)"
    assert nodes.NODE_CLASS_MAPPINGS["FolderQueueLoadText"] is \
        nodes.FolderQueueLoadText


def test_save_video_auto_format_follows_codec(tmp_path):
    _OUT["dir"] = str(tmp_path / "out")
    video = _FakeVideo()
    out = nodes.FolderQueueSaveVideo().save_and_complete(
        video, filename_prefix="clips", format="auto", codec="av1")
    assert out["result"][1].endswith(".webm")
    assert video.saved[1:] == ("webm", "av1")
