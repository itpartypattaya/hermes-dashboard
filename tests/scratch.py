"""Folders for the tests, taken away when the run is over, also after a test that failed."""
from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path


def folder(prefix: str) -> Path:
    """At the end and not after the test: a home made by one module is used by another, and Windows deletes no database
    that is still open. What cannot be deleted is said on stderr."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    atexit.register(_take_away, path)
    return path


def _take_away(path: Path) -> None:
    if path.exists():       # some tests do it themselves, to be sooner
        shutil.rmtree(path)
