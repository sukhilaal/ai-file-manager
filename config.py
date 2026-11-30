"""Application configuration and safe path handling."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _path_from_env(name: str, default: str) -> Path:
    """Resolve a configured path relative to this project when not absolute."""
    value = Path(os.environ.get(name, default)).expanduser()
    if not value.is_absolute():
        value = Path(__file__).resolve().parent / value
    return value.resolve()


@dataclass(frozen=True)
class Settings:
    """Immutable process settings."""

    root_dir: Path
    data_dir: Path
    allowed_extensions: frozenset[str]
    max_file_bytes: int
    gemini_api_key: str | None
    gemini_model: str
    embedding_model: str
    image_captioning_enabled: bool
    confirmation_required: bool = True


def load_settings() -> Settings:
    """Load settings from environment and ensure the managed root exists."""
    root = _path_from_env("ROOT_DIR", "./managed_files")
    data = _path_from_env("DATA_DIR", "./.ai_file_manager_data")
    root.mkdir(parents=True, exist_ok=True)
    data.mkdir(parents=True, exist_ok=True)
    extensions = os.environ.get(
        "ALLOWED_EXTENSIONS",
        ".txt,.md,.csv,.json,.pdf,.docx,.xlsx,.xlsm,.png,.jpg,.jpeg,.gif,.webp,.tif,.tiff,.bmp",
    )
    return Settings(
        root_dir=root,
        data_dir=data,
        allowed_extensions=frozenset(
            ext.strip().lower() if ext.strip().startswith(".") else f".{ext.strip().lower()}"
            for ext in extensions.split(",")
            if ext.strip()
        ),
        max_file_bytes=max(1, int(os.environ.get("MAX_FILE_BYTES", str(50 * 1024 * 1024)))),
        gemini_api_key=os.environ.get("GEMINI_API_KEY") or None,
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
        embedding_model=os.environ.get("EMBEDDING_MODEL", "all-MiniLM-L6-v2"),
        image_captioning_enabled=os.environ.get("IMAGE_CAPTIONING", "false").strip().lower() in {"1", "true", "yes"},
    )


SETTINGS = load_settings()
ROOT_DIR = SETTINGS.root_dir


def resolve_in_root(path: str | Path, *, must_exist: bool = False) -> Path:
    """Resolve a user path and reject traversal or symlinks escaping ROOT_DIR."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = ROOT_DIR / candidate
    # strict=False still resolves existing parent symlinks, preventing escape via links.
    resolved = candidate.resolve(strict=must_exist)
    try:
        resolved.relative_to(ROOT_DIR)
    except ValueError as exc:
        raise ValueError(f"Path is outside the configured ROOT_DIR: {path}") from exc
    return resolved
