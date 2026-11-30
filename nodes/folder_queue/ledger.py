"""Persistent per-folder queue ledger.

Pure standard-library logic for tracking which files in a folder have been
processed. Files are identified by relative path + size + mtime (to the
second), never by list index, so adding, removing, renaming, or replacing
files cannot shift a run's place in the queue.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass

LEDGER_FILENAME = ".folder-queue.json"
LEDGER_VERSION = 1
DEFAULT_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".tga", ".bmp", ".tif", ".tiff")

_LOCK = threading.Lock()


@dataclass
class FileEntry:
    relpath: str
    abspath: str
    size: int
    mtime_ns: int

    @property
    def filename(self) -> str:
        return os.path.basename(self.relpath)

    @property
    def stem(self) -> str:
        return os.path.splitext(self.filename)[0]


@dataclass
class Claim:
    entry: FileEntry
    claim_id: str
    ledger_path: str
    index: int  # 0-based position in the sorted order
    total: int
    remaining_after: int  # unprocessed files after this one


def natural_key(text: str):
    """Sort key where digit runs compare numerically: a2 < a10."""
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", text)]


def _entry(folder: str, abspath: str) -> FileEntry | None:
    try:
        st = os.stat(abspath)
    except OSError:
        return None
    return FileEntry(
        relpath=os.path.relpath(abspath, folder).replace(os.sep, "/"),
        abspath=abspath,
        size=st.st_size,
        mtime_ns=st.st_mtime_ns,
    )


def scan_folder(folder, include_subfolders=False, extensions=DEFAULT_EXTENSIONS,
                sort="name_natural") -> list[FileEntry]:
    folder = os.path.abspath(folder)
    exts = tuple(e.lower() for e in extensions)
    entries: list[FileEntry] = []
    if include_subfolders:
        for root, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                if name.lower().endswith(exts):
                    e = _entry(folder, os.path.join(root, name))
                    if e:
                        entries.append(e)
    else:
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if os.path.isfile(path) and name.lower().endswith(exts):
                e = _entry(folder, path)
                if e:
                    entries.append(e)

    if sort == "name":
        entries.sort(key=lambda e: e.relpath)
    elif sort == "modified_oldest":
        entries.sort(key=lambda e: e.mtime_ns)
    elif sort == "modified_newest":
        entries.sort(key=lambda e: -e.mtime_ns)
    elif sort == "size_smallest":
        entries.sort(key=lambda e: e.size)
    elif sort == "size_largest":
        entries.sort(key=lambda e: -e.size)
    else:  # name_natural
        entries.sort(key=lambda e: natural_key(e.relpath))
    return entries


def load_ledger(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("version") == LEDGER_VERSION:
            data.setdefault("completed", {})
            data.setdefault("claims", {})
            return data
    except (OSError, ValueError):
        pass
    return {"version": LEDGER_VERSION, "completed": {}, "claims": {}}


def save_ledger(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _is_completed(ledger: dict, entry: FileEntry) -> bool:
    rec = ledger["completed"].get(entry.relpath)
    if not rec or rec.get("size") != entry.size:
        return False
    rec_mtime_ns = rec.get("mtime_ns")
    if rec_mtime_ns is None:
        return False
    # Compare to the second: copying a folder (zip, SMB, some filesystems)
    # truncates sub-second mtime precision, which must not requeue work
    # that is already done. Trade-off: a same-size replacement landed
    # within the same second will not be detected as new work.
    return rec_mtime_ns // 1_000_000_000 == entry.mtime_ns // 1_000_000_000


def _release_stale_claims(ledger: dict, prompt_token: str, timeout_sec: float,
                          now: float) -> int:
    """Drop claims from earlier prompts (serial executor: those prompts are
    finished, and a success would have completed its claim) and timed-out
    claims."""
    released = 0
    for claim_id, claim in list(ledger["claims"].items()):
        if claim.get("prompt_token") != prompt_token or \
                now - claim.get("claimed_at", 0) > timeout_sec:
            del ledger["claims"][claim_id]
            released += 1
    return released


def claim_next(folder, ledger_path, prompt_token, include_subfolders=False,
               extensions=DEFAULT_EXTENSIONS, sort="name_natural",
               claim_timeout_sec=4 * 3600) -> Claim | None:
    """Claim and return the next unprocessed file, or None if exhausted."""
    with _LOCK:
        entries = scan_folder(folder, include_subfolders, extensions, sort)
        ledger = load_ledger(ledger_path)
        now = time.time()
        changed = _release_stale_claims(ledger, prompt_token, claim_timeout_sec, now) > 0
        claimed = {c["relpath"] for c in ledger["claims"].values()}

        pending = [e for e in entries
                   if not _is_completed(ledger, e) and e.relpath not in claimed]
        if not pending:
            if changed:
                save_ledger(ledger_path, ledger)
            return None

        entry = pending[0]
        claim_id = uuid.uuid4().hex
        ledger["claims"][claim_id] = {
            "relpath": entry.relpath,
            "size": entry.size,
            "mtime_ns": entry.mtime_ns,
            "claimed_at": now,
            "prompt_token": prompt_token,
        }
        save_ledger(ledger_path, ledger)
        return Claim(
            entry=entry,
            claim_id=claim_id,
            ledger_path=ledger_path,
            index=entries.index(entry),
            total=len(entries),
            remaining_after=len(pending) - 1,
        )


def complete_claim(ledger_path, claim_id, output="") -> dict | None:
    """Mark a claimed file completed. Idempotent; returns the record."""
    with _LOCK:
        ledger = load_ledger(ledger_path)
        claim = ledger["claims"].pop(claim_id, None)
        if claim is None:
            return None
        record = {
            "size": claim["size"],
            "mtime_ns": claim["mtime_ns"],
            "completed_at": time.time(),
            "output": output,
        }
        ledger["completed"][claim["relpath"]] = record
        save_ledger(ledger_path, ledger)
        return {"relpath": claim["relpath"], **record}


def status(folder, ledger_path, include_subfolders=False,
           extensions=DEFAULT_EXTENSIONS, sort="name_natural") -> dict:
    with _LOCK:
        entries = scan_folder(folder, include_subfolders, extensions, sort)
        ledger = load_ledger(ledger_path)
        claimed = {c["relpath"] for c in ledger["claims"].values()}
        done = [e.relpath for e in entries if _is_completed(ledger, e)]
        pending = [e.relpath for e in entries
                   if not _is_completed(ledger, e) and e.relpath not in claimed]
        claimed_present = [e.relpath for e in entries if e.relpath in claimed]
        return {
            "ledger_path": ledger_path,
            "total": len(entries),
            "completed": done,
            "claimed": claimed_present,
            "pending": pending,
            "next": pending[0] if pending else None,
        }


def reset(ledger_path, clear_completed=False, clear_claims=False) -> dict:
    with _LOCK:
        ledger = load_ledger(ledger_path)
        removed = {"completed": 0, "claims": 0}
        if clear_completed:
            removed["completed"] = len(ledger["completed"])
            ledger["completed"] = {}
        if clear_claims:
            removed["claims"] = len(ledger["claims"])
            ledger["claims"] = {}
        if clear_completed or clear_claims:
            save_ledger(ledger_path, ledger)
        return removed
