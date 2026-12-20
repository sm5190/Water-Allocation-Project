"""Recoverable publication of output files on a local filesystem.

An export consists of two files, the CSV and its report. Each single
``Path.replace`` is atomic on the local filesystems M0 targets, but two
replacements in sequence are **not** an atomic multi-file transaction. This
module makes the pair *recoverable* instead:

1. Both new files are fully written and flushed to uniquely named temporary
   files in the destination directory (never a fixed name that could belong
   to someone else).
2. Each previous file that exists is copied to a uniquely named backup; the
   previous file itself stays in place, so every destination always holds a
   complete file.
3. The temporary files replace the destinations one at a time.
4. If a replacement raises, every destination already replaced is put back:
   a previous file is restored from its backup, and a destination that did
   not exist before is removed. (A replacement that raised did not happen.)
   The original error is then reported as a :class:`PublicationError`.
5. If that restoration itself fails, :class:`RollbackError` names the backup
   files, which are kept so a person can restore them by hand.
6. Temporary files and backups created by this call are removed afterwards
   (backups are kept only when rollback failed).

Limitations: a process crash, power loss or forced termination between the
two replacements can leave the new CSV beside the previous report. The report
records the CSV's SHA-256, so a consumer can detect a mismatched pair; files
named ``.<name>.*.tmp`` or ``.<name>.*.bak`` left by a crash are not cleaned
up automatically. Synced folders (OneDrive and similar), network shares and
antivirus locks can make replacements fail or behave non-atomically; such
failures are reported, not hidden. Directory entries are not fsynced.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path


class PublicationError(OSError):
    """Publication failed; the previous files were restored."""


class RollbackError(PublicationError):
    """Publication failed and the previous files could not all be restored."""


@dataclass
class _Slot:
    target: Path
    data: bytes
    temporary: Path | None = None
    backup: Path | None = None
    existed: bool = False
    replaced: bool = False


def _reserve(directory: Path, name: str, suffix: str) -> Path:
    handle, raw = tempfile.mkstemp(prefix=f".{name}.", suffix=suffix, dir=directory)
    os.close(handle)
    return Path(raw)


def _write_flushed(path: Path, data: bytes) -> None:
    with path.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def publish_files(files: Sequence[tuple[Path, bytes]]) -> None:
    """Replace each path with its bytes, restoring every previous file on failure."""
    slots = [_Slot(path, data) for path, data in files]
    if len({slot.target.resolve() for slot in slots}) != len(slots):
        raise ValueError("each published file needs a distinct path")
    keep_backups = False
    try:
        for slot in slots:
            slot.target.parent.mkdir(parents=True, exist_ok=True)
            slot.temporary = _reserve(slot.target.parent, slot.target.name, ".tmp")
            _write_flushed(slot.temporary, slot.data)
            if slot.target.exists():
                slot.existed = True
                slot.backup = _reserve(slot.target.parent, slot.target.name, ".bak")
                shutil.copy2(slot.target, slot.backup)
        try:
            for slot in slots:
                assert slot.temporary is not None
                slot.temporary.replace(slot.target)
                slot.replaced = True
        except OSError as exc:
            failures = _restore(slots)
            if failures:
                keep_backups = True
                raise RollbackError(
                    f"publishing {[str(s.target) for s in slots]} failed ({exc}) and the previous "
                    f"files could not all be restored: {'; '.join(failures)}"
                ) from exc
            raise PublicationError(
                f"publishing {[str(s.target) for s in slots]} failed ({exc}); "
                "previous files restored unchanged"
            ) from exc
    finally:
        for slot in slots:
            if slot.temporary is not None:
                slot.temporary.unlink(missing_ok=True)
            if slot.backup is not None and not keep_backups:
                slot.backup.unlink(missing_ok=True)


def _restore(slots: Sequence[_Slot]) -> list[str]:
    """Put every replaced destination back as it was. Returns descriptions of failures.

    A replacement that raised did not happen (each replace is atomic), so only
    destinations that were actually replaced need restoring.
    """
    failures: list[str] = []
    for slot in slots:
        if not slot.replaced:
            continue
        restored: Path | None = None
        try:
            if slot.existed:
                assert slot.backup is not None
                restored = _reserve(slot.target.parent, slot.target.name, ".tmp")
                shutil.copy2(slot.backup, restored)
                restored.replace(slot.target)
                restored = None
            else:
                slot.target.unlink()
        except OSError as exc:
            kept = f"; previous copy kept at {slot.backup}" if slot.backup else ""
            failures.append(f"{slot.target}: {exc}{kept}")
        finally:
            if restored is not None:
                restored.unlink(missing_ok=True)
    return failures
