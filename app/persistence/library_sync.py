"""Compare libraries and copy selected differences from an old location to a new one."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from app.models.bible import BibleIndexEntry, BibleTranslation
from app.models.song import Song, Verse
from app.persistence import bible_repo, song_repo
from app.persistence.service_media import make_service_media_portable
from app.persistence.service_repo import write_service_bytes
from app.persistence.temporary_file import create_temporary_file

LibraryKind = Literal["songs", "bibles", "services", "media"]
DifferenceKind = Literal["old_only", "new_only", "conflict"]
LibraryValue = Song | BibleTranslation | str


@dataclass(frozen=True)
class Difference:
    key: str
    label: str
    kind: DifferenceKind
    old: LibraryValue | None
    new: LibraryValue | None


@dataclass(frozen=True)
class Comparison:
    kind: LibraryKind
    old_dir: Path
    new_dir: Path
    differences: tuple[Difference, ...]


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _walk_files(root: Path) -> dict[str, LibraryValue]:
    result: dict[str, LibraryValue] = {}

    def fail(error: OSError) -> None:
        raise error

    for folder, directories, files in os.walk(root, onerror=fail, followlinks=False):
        parent = Path(folder)
        for name in directories:
            if (parent / name).is_symlink():
                raise ValueError(f"Symbolic links cannot be synced: {parent / name}")
        for name in files:
            path = parent / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Not a regular file: {path}")
            result[path.relative_to(root).as_posix()] = _file_digest(path)
    return result


def _check_file_path(root: Path, relative: str) -> Path:
    path = root
    for part in Path(relative).parts:
        if part in (".", "..") or Path(part).is_absolute():
            raise ValueError(f"Invalid library path: {relative}")
        path /= part
        if path.is_symlink():
            raise ValueError(f"Symbolic links cannot be synced: {path}")
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"File escapes library folder: {path}")
    return path


def _read_songs(directory: Path) -> dict[str, LibraryValue]:
    database = directory / "library.sqlite3"

    def legacy_songs() -> dict[str, LibraryValue]:
        songs: dict[str, LibraryValue] = {}
        for path in sorted(directory.glob("*.json")):
            if path.is_symlink():
                raise ValueError(f"Symbolic links cannot be synced: {path}")
            song = Song.from_json_dict(json.loads(path.read_text(encoding="utf-8")))
            if song.id in songs:
                raise ValueError(f"Duplicate song ID in {directory}: {song.id}")
            songs[song.id] = song
        return songs
    if database.is_symlink():
        raise ValueError(f"Symbolic links cannot be synced: {database}")
    if not database.exists():
        return legacy_songs()
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError(f"Unsupported song database version: {database}")
        connection.execute("BEGIN")
        rows = connection.execute("SELECT * FROM songs").fetchall()
        if not rows:
            return legacy_songs()
        verse_rows = connection.execute(
            "SELECT song_id, label, text FROM song_verses ORDER BY song_id, sequence"
        ).fetchall()
        verses: dict[str, list[Verse]] = {}
        for row in verse_rows:
            verses.setdefault(row["song_id"], []).append(Verse(row["label"], row["text"]))
        return {
            row["id"]: song_repo._song_from_row(row, verses.get(row["id"], []))
            for row in rows
        }


def _read_bibles(directory: Path) -> dict[str, LibraryValue]:
    database = directory / "library.sqlite3"

    def legacy_bibles() -> dict[str, LibraryValue]:
        index = directory / "index.json"
        if index.is_symlink():
            raise ValueError(f"Symbolic links cannot be synced: {index}")
        if not index.exists():
            return {}
        bibles: dict[str, LibraryValue] = {}
        for value in json.loads(index.read_text(encoding="utf-8")):
            entry = BibleIndexEntry.from_json_dict(value)
            path = directory / entry.file_name
            if path.is_symlink():
                raise ValueError(f"Symbolic links cannot be synced: {path}")
            if path.resolve().parent != directory.resolve():
                raise ValueError(f"Invalid Bible index path: {entry.file_name}")
            bible = BibleTranslation.from_json_dict(json.loads(path.read_text(encoding="utf-8")))
            if bible.id in bibles:
                raise ValueError(f"Duplicate Bible ID in {directory}: {bible.id}")
            bibles[bible.id] = bible
        return bibles
    if database.is_symlink():
        raise ValueError(f"Symbolic links cannot be synced: {database}")
    if not database.exists():
        return legacy_bibles()
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError(f"Unsupported Bible database version: {database}")
        connection.execute("BEGIN")
        rows = connection.execute("SELECT * FROM bible_translations").fetchall()
        if not rows:
            return legacy_bibles()
        return {row["id"]: bible_repo._load_translation(connection, row) for row in rows}


def _read_library(kind: LibraryKind, directory: Path) -> dict[str, LibraryValue]:
    if kind == "songs":
        return _read_songs(directory)
    if kind == "bibles":
        return _read_bibles(directory)
    return _walk_files(directory)


def compare_libraries(kind: LibraryKind, old_dir: Path, new_dir: Path) -> Comparison:
    """Compare complete libraries without modifying either location."""
    old_dir = old_dir.resolve(strict=True)
    new_dir = new_dir.resolve(strict=True)
    if not old_dir.is_dir() or not new_dir.is_dir():
        raise ValueError("Both library locations must be folders.")
    if old_dir == new_dir or old_dir in new_dir.parents or new_dir in old_dir.parents:
        raise ValueError("The old and new library folders must not overlap.")
    old = _read_library(kind, old_dir)
    new = _read_library(kind, new_dir)
    differences: list[Difference] = []
    for key in sorted(old.keys() | new.keys(), key=str.casefold):
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        state: DifferenceKind = (
            "new_only" if before is None else "old_only" if after is None else "conflict"
        )
        value = before if before is not None else after
        if isinstance(value, Song):
            label = f"{value.title} ({key})"
        elif isinstance(value, BibleTranslation):
            label = f"{value.name} ({key})"
        else:
            label = key
        differences.append(Difference(key, label, state, before, after))
    return Comparison(kind, old_dir, new_dir, tuple(differences))


def _copy_file(
    source: Path,
    destination: Path,
    expected_digest: str,
    expected_destination: str | None,
    destination_root: Path,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = create_temporary_file(destination.parent, ".jdp-sync-")
    try:
        digest = hashlib.sha256()
        with os.fdopen(descriptor, "wb") as dst, source.open("rb") as src:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(chunk)
                dst.write(chunk)
        if digest.hexdigest() != expected_digest:
            raise ValueError(f"Source changed while copying: {source}")
        _check_file_path(destination_root, destination.relative_to(destination_root).as_posix())
        actual = _file_digest(destination) if destination.exists() else None
        if actual != expected_destination:
            raise ValueError(f"Destination changed while copying: {destination}")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _write_database(
    comparison: Comparison, selected: list[Difference], existing: dict[str, LibraryValue]
) -> None:
    destination = comparison.new_dir / "library.sqlite3"
    new_database = not destination.exists()
    temporary: Path | None = None
    path = destination
    if new_database:
        descriptor, temporary = create_temporary_file(
            comparison.new_dir, ".jdp-library-", ".sqlite3"
        )
        os.close(descriptor)
        path = temporary
    repo = song_repo if comparison.kind == "songs" else bible_repo
    try:
        if new_database:
            repo._ensure_database(path, migrate_legacy=False)
        with closing(sqlite3.connect(path, timeout=30)) as connection, connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            if not new_database and _read_library(comparison.kind, comparison.new_dir) != existing:
                raise ValueError("The destination library changed during sync. Compare again.")
            table = "songs" if comparison.kind == "songs" else "bible_translations"
            is_empty = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
            values = list(existing.values()) if is_empty else []
            for entry in selected:
                if entry.old is None:
                    raise ValueError("Invalid database item selected.")
                values.append(entry.old)
            for value in values:
                if isinstance(value, Song):
                    song_repo._write_song(connection, value)
                elif isinstance(value, BibleTranslation):
                    row = connection.execute(
                        "SELECT source_file FROM bible_translations WHERE id = ?", (value.id,)
                    ).fetchone()
                    filename = row[0] if row else f"{uuid4()}.json"
                    bible_repo._write_translation(connection, value, filename)
                else:
                    raise TypeError("Invalid database item selected.")
        if temporary is not None:
            if destination.exists():
                raise ValueError(f"Destination database appeared during sync: {destination}")
            if _read_library(comparison.kind, comparison.new_dir) != existing:
                raise ValueError("The destination library changed during sync. Compare again.")
            os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
            repo._initialized_paths.discard(temporary)


def apply_selection(
    comparison: Comparison,
    keys: set[str],
    *,
    old_media: Path | None = None,
    new_media: Path | None = None,
) -> int:
    """Copy selected old items; preserve unselected and destination-only items."""
    selected = [entry for entry in comparison.differences if entry.key in keys]
    if len(selected) != len(keys) or any(entry.old is None for entry in selected):
        raise ValueError("Selection contains an invalid or destination-only item.")
    if not selected:
        return 0
    current_old = _read_library(comparison.kind, comparison.old_dir)
    current_new = _read_library(comparison.kind, comparison.new_dir)
    for entry in selected:
        if current_old.get(entry.key) != entry.old or current_new.get(entry.key) != entry.new:
            raise ValueError(f"Item changed since comparison: {entry.label}. Compare again.")
    if comparison.kind in ("songs", "bibles"):
        _write_database(comparison, selected, current_new)
    else:
        for entry in selected:
            if not isinstance(entry.old, str):
                raise TypeError("Invalid file selected.")
            source = _check_file_path(comparison.old_dir, entry.key)
            destination = _check_file_path(comparison.new_dir, entry.key)
            if entry.new is not None and not isinstance(entry.new, str):
                raise ValueError("Invalid destination file state.")
            if (
                comparison.kind == "services" and source.suffix.lower() == ".json"
                and old_media is not None and new_media is not None
            ):
                content = source.read_bytes()
                if hashlib.sha256(content).hexdigest() != entry.old:
                    raise ValueError(f"Source changed while copying: {source}")
                data = make_service_media_portable(
                    json.loads(content), old_media, new_media
                )
                _check_file_path(comparison.new_dir, entry.key)
                actual = _file_digest(destination) if destination.exists() else None
                if actual != entry.new:
                    raise ValueError(f"Destination changed while copying: {destination}")
                write_service_bytes(destination, json.dumps(data, indent=2).encode("utf-8"))
            else:
                _copy_file(source, destination, entry.old, entry.new, comparison.new_dir)
    return len(selected)
