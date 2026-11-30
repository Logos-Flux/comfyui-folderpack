"""Ledger behaviour tests. Run: python3 -m pytest tests/ -q
Each "prompt" is simulated with a distinct prompt token, as the node
derives one per queued prompt."""

import importlib.util
import os
import sys
import time

_spec = importlib.util.spec_from_file_location(
    "ledger", os.path.join(os.path.dirname(__file__), "..", "..",
                           "nodes", "folder_queue", "ledger.py"))
ledger = importlib.util.module_from_spec(_spec)
sys.modules["ledger"] = ledger
_spec.loader.exec_module(ledger)


def _make_files(folder, names):
    os.makedirs(folder, exist_ok=True)
    for n in names:
        with open(os.path.join(folder, n), "wb") as f:
            f.write(b"x" * 10)


def _lp(folder):
    return os.path.join(folder, ledger.LEDGER_FILENAME)


def _run_one(folder, token, save=True):
    claim = ledger.claim_next(folder, _lp(folder), token)
    if claim is None:
        return None
    if save:
        rec = ledger.complete_claim(_lp(folder), claim.claim_id, output="out.png")
        assert rec is not None, "completion must find its claim"
    return claim


def test_natural_order_and_exhaustion(tmp_path):
    folder = str(tmp_path / "imgs")
    _make_files(folder, ["a10.png", "a2.png", "a1.png", "notes.txt"])
    got = []
    for i in range(5):
        c = _run_one(folder, f"prompt-{i}")
        if c:
            got.append(c.entry.filename)
    assert got == ["a1.png", "a2.png", "a10.png"], "natural sort, txt ignored"
    assert ledger.claim_next(folder, _lp(folder), "prompt-x") is None
    st = ledger.status(folder, _lp(folder))
    assert st["total"] == 3 and len(st["completed"]) == 3 and st["next"] is None


def test_failed_run_retries_same_file(tmp_path):
    folder = str(tmp_path / "imgs")
    _make_files(folder, ["a1.png", "a2.png"])
    c = _run_one(folder, "prompt-1", save=False)  # downstream failure
    assert c.entry.filename == "a1.png"
    retry = _run_one(folder, "prompt-2")  # new prompt releases orphan claim
    assert retry.entry.filename == "a1.png"
    nxt = _run_one(folder, "prompt-3")
    assert nxt.entry.filename == "a2.png"


def test_two_loaders_one_prompt_get_different_files(tmp_path):
    folder = str(tmp_path / "imgs")
    _make_files(folder, ["a1.png", "a2.png", "a3.png"])
    c1 = ledger.claim_next(folder, _lp(folder), "same-prompt")
    c2 = ledger.claim_next(folder, _lp(folder), "same-prompt")
    assert (c1.entry.filename, c2.entry.filename) == ("a1.png", "a2.png")


def test_inserting_file_that_sorts_earlier_does_not_shift(tmp_path):
    folder = str(tmp_path / "imgs")
    _make_files(folder, ["b1.png", "b2.png", "b3.png"])
    assert _run_one(folder, "p1").entry.filename == "b1.png"
    _make_files(folder, ["a1.png"])  # would break index-based loading
    nxt = _run_one(folder, "p2")
    assert nxt.entry.filename == "a1.png", "new earlier file is picked up"
    assert _run_one(folder, "p3").entry.filename == "b2.png", \
        "b1 must not repeat and b2 must not be skipped"


def test_replaced_content_requeues(tmp_path):
    folder = str(tmp_path / "imgs")
    _make_files(folder, ["a1.png", "a2.png"])
    assert _run_one(folder, "p1").entry.filename == "a1.png"
    time.sleep(0.01)
    with open(os.path.join(folder, "a1.png"), "wb") as f:
        f.write(b"y" * 99)  # same name, new content (size+mtime change)
    nxt = _run_one(folder, "p2")
    assert nxt.entry.filename == "a1.png", "replaced file processes again"


def test_mtime_truncated_to_seconds_stays_completed(tmp_path):
    """Copying through zip/SMB/some filesystems drops sub-second mtime
    precision. That alone must not requeue a processed file."""
    folder = str(tmp_path / "imgs")
    _make_files(folder, ["a1.png", "a2.png"])
    path = os.path.join(folder, "a1.png")
    sec = 1_700_000_000
    os.utime(path, ns=(sec * 10**9 + 123_456_789,) * 2)
    assert _run_one(folder, "p1").entry.filename == "a1.png"
    os.utime(path, ns=(sec * 10**9,) * 2)  # same second, sub-second lost
    assert _run_one(folder, "p2").entry.filename == "a2.png", \
        "mtime truncated to the second is the same file, not new work"


def test_reset_reprocesses(tmp_path):
    folder = str(tmp_path / "imgs")
    _make_files(folder, ["a1.png"])
    _run_one(folder, "p1")
    assert ledger.claim_next(folder, _lp(folder), "p2") is None
    removed = ledger.reset(_lp(folder), clear_completed=True)
    assert removed["completed"] == 1
    assert _run_one(folder, "p3").entry.filename == "a1.png"
