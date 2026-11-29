"""Resolve possibly-stale media paths onto the current machine's actual files.

Services copied from the macOS origin machine mix two path styles that do not work
as-is on Windows (and vice-versa):

  * relative library paths   ->  ``./data/media/videos/Hymn.mp4``
  * absolute macOS paths     ->  ``/Users/jeremy/.../data/media/videos/Hymn.mp4``

Portable ``jdp-media:`` references resolve under the configured media library.
For legacy paths, ``resolve_media_path`` tries the path as stored, project and
user-data roots, the library-relative suffix, then a library basename lookup.

If nothing resolves, the original path is returned unchanged so the caller decides
how to surface the missing file (placeholder text, QMediaPlayer error, etc.).
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath

from app.persistence.paths import (
    MEDIA_AUDIO_DIR,
    MEDIA_DIR,
    MEDIA_IMAGES_DIR,
    MEDIA_VIDEOS_DIR,
    PROJECT_ROOT,
    USER_DATA_DIR,
)

_MEDIA_LIBRARY_DIRS = (MEDIA_IMAGES_DIR, MEDIA_VIDEOS_DIR, MEDIA_AUDIO_DIR, MEDIA_DIR)
LIBRARY_PREFIX = "jdp-media:"


def library_reference_path(path: str, media_root: Path) -> Path:
    """Resolve a portable reference without allowing it to escape the media library."""
    relative = path.removeprefix(LIBRARY_PREFIX)
    parts = PurePosixPath(relative)
    if (
        not path.startswith(LIBRARY_PREFIX)
        or not parts.parts
        or parts.is_absolute()
        or any(part in (".", "..") or ":" in part or "\\" in part for part in parts.parts)
    ):
        raise ValueError(f"Invalid media library reference: {path}")
    root = media_root.resolve()
    result = root.joinpath(*parts.parts).resolve()
    if not result.is_relative_to(root):
        raise ValueError(f"Media library reference escapes the library: {path}")
    return result


def resolve_media_path(path: str, media_root: Path | None = None) -> str:
    """Return the best existing absolute path for a stored media path (unchanged if not found)."""
    if not path:
        return path
    if path.startswith(LIBRARY_PREFIX):
        root = media_root if media_root is not None else Path(str(MEDIA_DIR))
        return str(library_reference_path(path, root))
    if path.startswith(("http://", "https://", "file://", "qrc:")):
        return path

    p = Path(path)
    try:
        if p.exists():
            return str(p)
    except OSError:
        pass

    candidates: list[Path] = []
    if not p.is_absolute():
        candidates.append(PROJECT_ROOT / p)
        candidates.append(USER_DATA_DIR / p)
    root = media_root if media_root is not None else Path(str(MEDIA_DIR))
    legacy_parts = PureWindowsPath(path).parts if "\\" in path else p.parts
    for index in range(len(legacy_parts) - 1, -1, -1):
        if legacy_parts[index].casefold() == "media" and index + 1 < len(legacy_parts):
            relative = Path(*legacy_parts[index + 1:])
            if ".." not in relative.parts:
                candidates.append(root / relative)
            break
    for index in range(len(legacy_parts) - 1, -1, -1):
        if legacy_parts[index].casefold() in ("images", "videos", "audio", "documents"):
            relative = Path(*legacy_parts[index:])
            if ".." not in relative.parts:
                candidates.append(root / relative)
            break
    basename = PureWindowsPath(path).name if "\\" in path else p.name
    if basename:
        bases = (
            (media_root / "images", media_root / "videos", media_root / "audio", media_root)
            if media_root is not None
            else _MEDIA_LIBRARY_DIRS
        )
        for base in bases:
            candidates.append(base / basename)

    for cand in candidates:
        try:
            if cand.exists():
                return str(cand)
        except OSError:
            pass
    return path