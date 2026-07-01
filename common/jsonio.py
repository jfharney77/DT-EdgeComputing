"""Atomic JSON writes (spec 12, R3).

Promoted to a public helper so state writers (`twin/state.py`, cv exports) don't reach into
`cv_export`'s private `_atomic_write_json`. Writes to a temp file in the same directory then
`os.replace`s, so a concurrent reader (e.g. the Context Visualizer's live watcher, or the
dashboard reading the mirror's state.json) never sees a half-written file.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def atomic_write_json(path: str | os.PathLike, obj: dict, indent: int = 2) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
