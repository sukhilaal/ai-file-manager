"""Strict, root-confined file operations and confirmation previews."""

from __future__ import annotations

import difflib
import shutil
import hashlib
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import ROOT_DIR, SETTINGS, resolve_in_root
from indexer import refresh_after_changes, scan_and_index_directory, semantic_file_search

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json"}
INTERNAL_DIRS = {".ai_file_manager_backup", ".ai_file_manager_data", ".trash"}


def _sha256(path: Path) -> str:
    """Hash a file to detect edits made after a confirmation preview."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _guard_internal(path: Path) -> None:
    """Keep app-owned backup, index, and trash directories out of user actions."""
    relative = path.relative_to(ROOT_DIR)
    if any(part.casefold() in INTERNAL_DIRS for part in relative.parts):
        raise ValueError("Application backup, index, and trash folders are reserved")


def _backup_path(source: Path) -> Path:
    """Create a unique backup path mirroring the original relative path."""
    backup_root = ROOT_DIR / ".ai_file_manager_backup"
    relative = source.relative_to(ROOT_DIR)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = backup_root / stamp / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target


def _refresh_index(removed: list[Path], indexed: list[Path]) -> str | None:
    """Refresh the index after the filesystem change without reversing a success."""
    try:
        refresh_after_changes(removed, indexed)
        return None
    except Exception as exc:
        return f"File change succeeded, but the search index needs a rescan: {type(exc).__name__}: {exc}"


def query_files_metadata(
    file_type: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    min_size: int | None = None,
    max_size: int | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Query indexed metadata. Dates accept ISO-8601 date or datetime strings."""
    clauses: list[str] = []
    values: list[Any] = []
    if file_type:
        ext = file_type.lower()
        clauses.append("extension = ?")
        values.append(ext if ext.startswith(".") else f".{ext}")
    if date_from:
        clauses.append("modified_at >= ?")
        values.append(date_from)
    if date_to:
        clauses.append("modified_at <= ?")
        values.append(date_to)
    if min_size is not None:
        clauses.append("size_bytes >= ?")
        values.append(max(0, min_size))
    if max_size is not None:
        clauses.append("size_bytes <= ?")
        values.append(max_size)
    if min_size is not None and max_size is not None and min_size > max_size:
        raise ValueError("min_size cannot exceed max_size")
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    cap = max(1, min(limit, 1000))
    with sqlite3.connect(SETTINGS.data_dir / "files.sqlite3") as conn:
        conn.row_factory = sqlite3.Row
        count = conn.execute(f"SELECT COUNT(*) FROM files{where}", values).fetchone()[0]
        rows = conn.execute(
            f"SELECT path,name,extension,mime_type,size_bytes,created_at,modified_at,sha256,category FROM files{where} ORDER BY modified_at DESC LIMIT ?",
            [*values, cap],
        ).fetchall()
    return {"count": count, "files": [dict(row) for row in rows]}


def find_duplicates(directory_path: str | Path) -> list[dict[str, Any]]:
    """Group indexed files in a directory by their SHA-256 digest."""
    directory = resolve_in_root(directory_path, must_exist=True)
    if not directory.is_dir():
        raise NotADirectoryError(str(directory))
    with sqlite3.connect(SETTINGS.data_dir / "files.sqlite3") as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT path,size_bytes,sha256 FROM files").fetchall()
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        path = Path(row["path"])
        if path.is_relative_to(directory):
            groups.setdefault(row["sha256"], []).append({"path": str(path), "size_bytes": row["size_bytes"]})
    return [{"sha256": digest, "files": files} for digest, files in groups.items() if len(files) > 1]


def prepare_rename_or_move(source_path: str, destination_path: str) -> dict[str, Any]:
    """Validate a rename/move and return an exact preview without changing files."""
    source = resolve_in_root(source_path, must_exist=True)
    destination = resolve_in_root(destination_path)
    _guard_internal(source)
    _guard_internal(destination)
    if not source.is_file():
        raise ValueError("Source must be a regular file")
    if source == destination:
        raise ValueError("Source and destination are the same path")
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {destination}")
    if not destination.parent.exists():
        raise FileNotFoundError(f"Destination directory does not exist: {destination.parent}")
    return {"action": "move", "source": str(source), "destination": str(destination), "size_bytes": source.stat().st_size, "expected_sha256": _sha256(source)}


def prepare_update_file_content(file_path: str, new_content: str) -> dict[str, Any]:
    """Preview replacement of a supported text file without writing it."""
    path = resolve_in_root(file_path, must_exist=True)
    _guard_internal(path)
    if path.suffix.lower() not in TEXT_EXTENSIONS:
        raise ValueError(f"Updates are limited to: {', '.join(sorted(TEXT_EXTENSIONS))}")
    if not path.is_file():
        raise ValueError("Target must be a regular file")
    if len(new_content.encode("utf-8")) > 500_000:
        raise ValueError("Updated content exceeds the 500 KB safety limit")
    old_content = path.read_text(encoding="utf-8")
    diff = list(difflib.unified_diff(
        old_content.splitlines(), new_content.splitlines(),
        fromfile=f"before/{path.name}", tofile=f"after/{path.name}", lineterm="",
    ))
    return {"action": "update", "path": str(path), "diff": diff, "expected_sha256": _sha256(path), "new_content": new_content}


def prepare_delete_files(file_paths: list[str]) -> dict[str, Any]:
    """Validate a batch soft-delete and return an exact list of files."""
    if not file_paths:
        raise ValueError("Select at least one file")
    resolved = [resolve_in_root(item, must_exist=True) for item in file_paths]
    for path in resolved:
        _guard_internal(path)
    if len(set(resolved)) != len(resolved):
        raise ValueError("Delete request contains duplicate paths")
    for path in resolved:
        if not path.is_file():
            raise ValueError(f"Not a regular file: {path}")
    return {"action": "delete", "files": [{"path": str(p), "size_bytes": p.stat().st_size, "expected_sha256": _sha256(p)} for p in resolved]}


def execute_confirmed_action(preview: dict[str, Any]) -> dict[str, Any]:
    """Back up first, then execute a previously previewed mutating action."""
    kind = preview.get("action")
    if kind == "move":
        source = resolve_in_root(str(preview["source"]), must_exist=True)
        destination = resolve_in_root(str(preview["destination"]))
        _guard_internal(source)
        _guard_internal(destination)
        if _sha256(source) != preview["expected_sha256"]:
            raise RuntimeError("Source changed since preview. Request a new preview before proceeding.")
        if destination.exists() or not destination.parent.exists():
            raise FileExistsError("Destination became unavailable after preview")
        backup = _backup_path(source)
        source.rename(destination)
        warning = _refresh_index([source], [destination])
        return {"status": "completed", "backup": str(backup), "source": str(source), "destination": str(destination), "index_warning": warning}
    if kind == "update":
        path = resolve_in_root(str(preview["path"]), must_exist=True)
        _guard_internal(path)
        if path.suffix.lower() not in TEXT_EXTENSIONS:
            raise ValueError("Unsupported file type")
        if _sha256(path) != preview["expected_sha256"]:
            raise RuntimeError("File changed since preview. Request a new preview before proceeding.")
        backup = _backup_path(path)
        content = str(preview["new_content"])
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            temp.write_text(content, encoding="utf-8", newline="")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        warning = _refresh_index([path], [path])
        return {"status": "completed", "backup": str(backup), "path": str(path), "index_warning": warning}
    if kind == "delete":
        trash_root = ROOT_DIR / ".trash"
        moved: list[dict[str, str]] = []
        for item in preview["files"]:
            source = resolve_in_root(str(item["path"]), must_exist=True)
            _guard_internal(source)
            if _sha256(source) != item["expected_sha256"]:
                raise RuntimeError(f"File changed since preview: {source}. Request a new preview before proceeding.")
            backup = _backup_path(source)
            relative = source.relative_to(ROOT_DIR)
            target = trash_root / relative
            if target.exists():
                target = target.with_name(f"{target.stem}-{uuid.uuid4().hex[:8]}{target.suffix}")
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
            moved.append({"original": str(source), "trash": str(target), "backup": str(backup)})
        warning = _refresh_index([Path(item["original"]) for item in moved], [])
        return {"status": "completed", "files": moved, "index_warning": warning}
    raise ValueError("Unknown or expired action type")


def run_read_tool(name: str, arguments: dict[str, Any]) -> Any:
    """Run one allowlisted read-only file tool selected by the AI."""
    if name == "scan_and_index_directory":
        report = scan_and_index_directory(arguments["directory_path"])
        return report.__dict__
    if name == "query_files_metadata":
        return query_files_metadata(**arguments)
    if name == "semantic_file_search":
        return semantic_file_search(**arguments)
    if name == "find_duplicates":
        return find_duplicates(arguments["directory_path"])
    raise ValueError(f"Unknown read tool: {name}")


def prepare_mutation(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Create an allowlisted mutation preview, never execute it here."""
    if name == "rename_or_move_file":
        return prepare_rename_or_move(**arguments)
    if name == "update_file_content":
        return prepare_update_file_content(**arguments)
    if name == "delete_files":
        return prepare_delete_files(**arguments)
    raise ValueError(f"Unknown mutation tool: {name}")
