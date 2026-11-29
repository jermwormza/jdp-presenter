"""Create a uniquely named file using normal creation permissions."""
from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4


def create_temporary_file(directory: Path, prefix: str, suffix: str = "") -> tuple[int, Path]:
    path = directory / f"{prefix}{uuid4().hex}{suffix}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    return os.open(path, flags, 0o666), path
