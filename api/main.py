"""FastAPI server for the local-first file manager."""

from __future__ import annotations

import base64
import mimetypes
import os
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from agent import decide_action, handle_prompt
from config import ROOT_DIR, SETTINGS, resolve_in_root
from tools import query_files_metadata

app = FastAPI(title="Local AI File Manager", version="0.1.0")
configured_origins = [
    origin.strip()
    for origin in os.environ.get("CORS_ORIGINS", "https://ai-file-manager-seven.vercel.app").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", *configured_origins],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


class ChatRequest(BaseModel):
    """Prompt sent from the React chat panel."""
    message: str = Field(min_length=1, max_length=8000)


class ConfirmRequest(BaseModel):
    """Explicit user decision for a pending file operation."""
    action_id: str = Field(min_length=16, max_length=64)
    confirmed: bool


@app.get("/api/health")
def health() -> dict[str, Any]:
    """Expose configuration status without returning secrets."""
    return {"status": "ok", "root_dir": str(ROOT_DIR), "gemini_configured": bool(SETTINGS.gemini_api_key)}


@app.get("/api/files")
def browse_files(path: str = Query(default="")) -> dict[str, Any]:
    """List one directory and its immediate child metadata."""
    try:
        directory = resolve_in_root(path or ROOT_DIR, must_exist=True)
        if not directory.is_dir():
            raise NotADirectoryError(str(directory))
        items = []
        for child in sorted(directory.iterdir(), key=lambda item: (not item.is_dir(), item.name.casefold())):
            if child.is_symlink() or child.name in {".ai_file_manager_backup", ".ai_file_manager_data", ".trash"}:
                continue
            stat = child.stat()
            items.append({"name": child.name, "path": str(child), "is_dir": child.is_dir(), "size_bytes": stat.st_size, "modified_at": stat.st_mtime})
        return {"root_dir": str(ROOT_DIR), "current_path": str(directory), "items": items}
    except (ValueError, FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/preview")
def preview_file(path: str) -> dict[str, Any]:
    """Return a safe text excerpt or a small image data URL for the preview pane."""
    try:
        file = resolve_in_root(path, must_exist=True)
        if not file.is_file() or file.is_symlink():
            raise ValueError("Choose a regular file")
        stat = file.stat()
        mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        result: dict[str, Any] = {"path": str(file), "name": file.name, "size_bytes": stat.st_size, "mime_type": mime}
        if mime.startswith("text/") or file.suffix.lower() in {".json", ".md", ".csv"}:
            result["text"] = file.read_text(encoding="utf-8", errors="replace")[:20000]
        elif mime.startswith("image/") and stat.st_size <= 5 * 1024 * 1024:
            result["data_url"] = f"data:{mime};base64,{base64.b64encode(file.read_bytes()).decode('ascii')}"
        else:
            result["text"] = "No inline preview available for this file type."
        return result
    except (ValueError, FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/indexed")
def indexed_files(file_type: str | None = None, limit: int = 200) -> dict[str, Any]:
    """Return indexed file rows for the UI's search results."""
    try:
        return query_files_metadata(file_type=file_type, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/chat")
def chat(payload: ChatRequest) -> dict[str, Any]:
    """Handle one user prompt, running only read tools or preparing a preview."""
    try:
        return handle_prompt(payload.message)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {exc}") from exc


@app.post("/api/confirm")
def confirm(payload: ConfirmRequest) -> dict[str, Any]:
    """Accept or cancel a one-time mutation preview."""
    try:
        return decide_action(payload.action_id, payload.confirmed)
    except KeyError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"{type(exc).__name__}: {exc}") from exc
