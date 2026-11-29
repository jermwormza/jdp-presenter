"""Service JSON file persistence under data/services/."""
from __future__ import annotations

import json
import os
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Any

from app.models.service import Service
from app.persistence.paths import MEDIA_DIR, SERVICES_DIR
from app.persistence.service_media import make_service_media_portable
from app.persistence.temporary_file import create_temporary_file


def list_service_ids() -> list[str]:
    return [p.stem for p in sorted(SERVICES_DIR.glob("*.json"))]


def load_service(service_id: str) -> Service:
    path = SERVICES_DIR / f"{service_id}.json"
    return load_service_from_path(path)


def load_service_from_path(path: str | Path) -> Service:
    return Service.from_json_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def save_service(service: Service) -> None:
    SERVICES_DIR.mkdir(parents=True, exist_ok=True)
    path = SERVICES_DIR / f"{service.id}.json"
    save_service_to_path(service, str(path))


def delete_service(service_id: str) -> None:
    path = SERVICES_DIR / f"{service_id}.json"
    path.unlink(missing_ok=True)


def save_service_to_path(service: Service, path: str) -> None:
    """Save service to a specific file path."""
    save_service_data_to_path(service.to_json_dict(), Path(path), Path(str(MEDIA_DIR)))


def save_service_data_to_path(
    data: dict[str, Any], path: Path, media_root: Path, old_media_root: Path | None = None
) -> None:
    """Write a service atomically after making its local media portable."""
    portable = make_service_media_portable(
        deepcopy(data), old_media_root or media_root, media_root
    )
    serialized = json.dumps(portable, indent=2).encode("utf-8")
    write_service_bytes(path, serialized)


def write_service_bytes(path: Path, content: bytes) -> None:
    """Atomically replace a service file with fully serialized content."""
    path_obj = Path(path)
    path_obj.parent.mkdir(parents=True, exist_ok=True)
    if path_obj.is_symlink():
        raise ValueError(f"Cannot replace a symbolic link: {path_obj}")
    descriptor, temporary = create_temporary_file(path_obj.parent, ".jdp-service-")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
        if path_obj.is_symlink():
            raise ValueError(f"Cannot replace a symbolic link: {path_obj}")
        if path_obj.exists():
            shutil.copymode(path_obj, temporary)
        os.replace(temporary, path_obj)
    finally:
        temporary.unlink(missing_ok=True)
