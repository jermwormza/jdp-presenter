"""Prepare service media references for use on another computer."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

from app.persistence.temporary_file import create_temporary_file
from app.utils.media_paths import LIBRARY_PREFIX, library_reference_path, resolve_media_path


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _copy_managed(source: Path, root: Path, category: str) -> Path:
    folder = root / category
    if not folder.resolve().is_relative_to(root):
        raise ValueError(f"Media folder escapes the library: {folder}")
    folder.mkdir(parents=True, exist_ok=True)
    expected = _digest_file(source)
    destination = folder / f"{expected}{source.suffix}"
    if destination.is_symlink() or not destination.resolve().is_relative_to(root):
        raise ValueError(f"Media file escapes the library: {destination}")
    if destination.exists():
        if _digest_file(destination) != expected:
            raise OSError(f"Media library file conflicts with its content hash: {destination}")
        return destination
    descriptor, temporary = create_temporary_file(folder, ".jdp-media-")
    try:
        digest = hashlib.sha256()
        with os.fdopen(descriptor, "wb") as target, source.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
                target.write(block)
        if digest.hexdigest() != expected:
            raise OSError(f"Media changed while copying: {source}")
        if destination.is_symlink() or not destination.resolve().is_relative_to(root):
            raise ValueError(f"Media file escapes the library: {destination}")
        if destination.exists():
            if _digest_file(destination) != expected:
                raise OSError(f"Media library file conflicts with its content hash: {destination}")
        else:
            os.replace(temporary, destination)
        return destination
    finally:
        temporary.unlink(missing_ok=True)


def _portable_path(path: str, category: str, old_root: Path, new_root: Path) -> str:
    if not path or path.startswith(("http://", "https://", "qrc:")):
        return path
    if path.startswith("file://"):
        url = urlparse(path)
        if url.netloc not in ("", "localhost"):
            raise ValueError(f"Unsupported file URL: {path}")
        source = Path(url2pathname(url.path))
    else:
        source = Path(resolve_media_path(path, old_root))
    if not source.is_file():
        raise FileNotFoundError(f"Service media not found: {path}")
    source = source.resolve()
    new_root = new_root.resolve()
    if source.is_relative_to(new_root):
        destination = source
    else:
        destination = _copy_managed(source, new_root, category)
    reference = LIBRARY_PREFIX + destination.relative_to(new_root).as_posix()
    library_reference_path(reference, new_root)
    return reference


def make_service_media_portable(
    data: dict[str, Any], old_media: Path, new_media: Path
) -> dict[str, Any]:
    """Update a service JSON object and copy its local assets into the new library."""
    def convert(container: dict[str, Any], key: str, category: str) -> None:
        value = container.get(key)
        if value is not None and value != "":
            if not isinstance(value, str):
                raise ValueError(f"Invalid service media path: {key}")
            container[key] = _portable_path(value, category, old_media, new_media)

    def background(value: dict[str, Any]) -> None:
        convert(value, "imagePath", "images")
        convert(value, "videoPath", "videos")

    background(data.get("theme", {}).get("background", {}))
    categories = {
        "image": "images", "video": "videos", "audio": "audio",
        "pdf": "documents", "pptx": "documents",
    }
    for item in data.get("items", []):
        category = categories.get(item.get("type"))
        if category:
            convert(item, "path", category)
        convert(item, "linkedVideo", "videos")
        background(item.get("displaySettings", {}).get("background", {}))
    return data
