"""Local file crawler and SQLite/Chroma ingestion.

Text and metadata stay on this machine. Chroma uses a local Sentence Transformers
model; its first use may download model weights. The indexer skips oversized and
unsupported files and records per-file errors without aborting the full scan.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import sqlite3
from io import BytesIO
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from config import SETTINGS, resolve_in_root

try:
    import chromadb
    from chromadb.utils.embedding_functions import SentenceTransformerEmbeddingFunction
except ImportError:  # pragma: no cover - reported as a clear runtime error
    chromadb = None  # type: ignore[assignment]
    SentenceTransformerEmbeddingFunction = None  # type: ignore[assignment,misc]


TEXT_SUFFIXES = {".txt", ".md", ".csv", ".json", ".log", ".py", ".html", ".xml", ".yaml", ".yml"}


@dataclass
class FileRecord:
    """Extracted facts for one indexed file."""

    path: str
    name: str
    extension: str
    mime_type: str
    size_bytes: int
    created_at: str
    modified_at: str
    sha256: str
    extracted_text: str
    summary: str
    category: str
    indexed_at: str


@dataclass
class ScanReport:
    """Counts and recoverable errors from a directory scan."""

    directory: str
    discovered: int = 0
    indexed: int = 0
    skipped: int = 0
    errors: list[str] | None = None


class FileIndexer:
    """Index files rooted under configured ROOT_DIR into SQLite and Chroma."""

    def __init__(self) -> None:
        self.db_path = SETTINGS.data_dir / "files.sqlite3"
        self.chroma_path = SETTINGS.data_dir / "chroma"
        self._initialize_sqlite()
        self._collection = None

    def _initialize_sqlite(self) -> None:
        """Create or migrate the local metadata table."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY, name TEXT NOT NULL, extension TEXT NOT NULL,
                    mime_type TEXT NOT NULL, size_bytes INTEGER NOT NULL,
                    created_at TEXT NOT NULL, modified_at TEXT NOT NULL,
                    sha256 TEXT NOT NULL, extracted_text TEXT NOT NULL,
                    summary TEXT NOT NULL, category TEXT NOT NULL, indexed_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_hash ON files(sha256)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_ext ON files(extension)")

    def _vector_collection(self):
        """Return a persistent local vector collection, initializing it lazily."""
        if self._collection is None:
            if chromadb is None or SentenceTransformerEmbeddingFunction is None:
                raise RuntimeError("Install dependencies with: pip install -r requirements.txt")
            client = chromadb.PersistentClient(path=str(self.chroma_path))
            embedder = SentenceTransformerEmbeddingFunction(model_name=SETTINGS.embedding_model)
            self._collection = client.get_or_create_collection(
                name="local_files", embedding_function=embedder,
                metadata={"hnsw:space": "cosine"},
            )
        return self._collection

    def _iter_files(self, directory: Path) -> Iterator[Path]:
        """Yield regular files recursively, excluding internal application data."""
        excluded = {".ai_file_manager_backup", ".trash", ".ai_file_manager_data", ".git"}
        for current, dirs, filenames in os.walk(directory, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs
                if d not in excluded
                and (Path(current) / d).resolve() != SETTINGS.data_dir
                and not (Path(current) / d).is_symlink()
            )
            for filename in sorted(filenames):
                path = Path(current) / filename
                if path.is_file() and not path.is_symlink():
                    yield path

    @staticmethod
    def _hash(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _extract(self, path: Path) -> tuple[str, str]:
        """Extract text or compact descriptive metadata from supported formats."""
        ext = path.suffix.lower()
        if ext in TEXT_SUFFIXES:
            return path.read_text(encoding="utf-8", errors="replace")[:100_000], ""
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            text = "\n".join(page.extract_text() or "" for page in reader.pages[:100])
            return text[:100_000], ""
        if ext == ".docx":
            from docx import Document
            doc = Document(str(path))
            return "\n".join(p.text for p in doc.paragraphs)[:100_000], ""
        if ext in {".xlsx", ".xlsm"}:
            from openpyxl import load_workbook
            workbook = load_workbook(path, read_only=True, data_only=True)
            parts: list[str] = []
            for sheet in workbook.worksheets:
                parts.append(f"Sheet: {sheet.title}")
                for row in sheet.iter_rows(values_only=True):
                    values = [str(v) for v in row if v is not None]
                    if values:
                        parts.append(" | ".join(values))
                    if sum(map(len, parts)) > 100_000:
                        break
            workbook.close()
            return "\n".join(parts)[:100_000], ""
        if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp"}:
            return self._image_description(path)
        return "", ""

    def _image_description(self, path: Path) -> tuple[str, str]:
        """Extract EXIF clues and optionally request an explicit remote caption."""
        from PIL import Image, ExifTags
        tags = {v: k for k, v in ExifTags.TAGS.items()}
        details: list[str] = [f"Image file {path.name}"]
        try:
            with Image.open(path) as image:
                details.append(f"dimensions {image.width}x{image.height}")
                exif = image.getexif()
                date = exif.get(tags.get("DateTimeOriginal", -1)) or exif.get(tags.get("DateTime", -1))
                if date:
                    details.append(f"photo date {date}")
                gps_key = tags.get("GPSInfo")
                if gps_key and exif.get(gps_key):
                    details.append("GPS metadata present")
        except (OSError, ValueError):
            details.append("image metadata unavailable")
        description = "; ".join(details)
        # Scene captions require vision. Keep this off unless the user opts in.
        if SETTINGS.image_captioning_enabled and SETTINGS.gemini_api_key:
            try:
                from google import genai
                from google.genai import types
                with Image.open(path) as source:
                    image = source.convert("RGB")
                    image.thumbnail((1600, 1600))
                    buffer = BytesIO()
                    image.save(buffer, format="JPEG", quality=82, optimize=True)
                client = genai.Client(api_key=SETTINGS.gemini_api_key)
                response = client.models.generate_content(
                    model=SETTINGS.gemini_model,
                    contents=[
                        "Describe this image briefly for private file search. Mention visible scene and objects; do not guess identities.",
                        types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/jpeg"),
                    ],
                )
                caption = response.text or ""
                return caption.strip(), description
            except Exception as exc:
                description += f"; caption unavailable ({type(exc).__name__})"
        return "", description

    @staticmethod
    def _category(ext: str) -> str:
        if ext in {".pdf", ".docx", ".txt", ".md"}:
            return "document"
        if ext in {".xlsx", ".xlsm", ".csv"}:
            return "spreadsheet"
        if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff", ".bmp"}:
            return "image"
        return "other"

    def _record(self, path: Path) -> FileRecord:
        stat = path.stat()
        ext = path.suffix.lower()
        text, summary = self._extract(path)
        return FileRecord(
            path=str(path), name=path.name, extension=ext,
            mime_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            size_bytes=stat.st_size,
            created_at=datetime.fromtimestamp(stat.st_ctime, timezone.utc).isoformat(),
            modified_at=datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            sha256=self._hash(path), extracted_text=text, summary=summary,
            category=self._category(ext), indexed_at=datetime.now(timezone.utc).isoformat(),
        )

    def _save(self, record: FileRecord) -> None:
        """Upsert metadata and update its local semantic-search document."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET name=excluded.name, extension=excluded.extension,
                mime_type=excluded.mime_type, size_bytes=excluded.size_bytes,
                created_at=excluded.created_at, modified_at=excluded.modified_at,
                sha256=excluded.sha256, extracted_text=excluded.extracted_text,
                summary=excluded.summary, category=excluded.category, indexed_at=excluded.indexed_at
            """, tuple(asdict(record).values()))
        content = "\n".join(filter(None, [record.name, record.extension, record.category, record.extracted_text, record.summary]))
        # Chroma documents have a nonempty-document constraint; filename always supplies content.
        self._vector_collection().upsert(
            ids=[record.path], documents=[content[:100_000]],
            metadatas=[{"path": record.path, "extension": record.extension, "name": record.name,
                        "size_bytes": record.size_bytes, "category": record.category}],
        )

    def scan_and_index_directory(self, directory_path: str | Path) -> ScanReport:
        """Recursively index a directory contained in ROOT_DIR."""
        directory = resolve_in_root(directory_path, must_exist=True)
        if not directory.is_dir():
            raise NotADirectoryError(str(directory))
        report = ScanReport(directory=str(directory), errors=[])
        for path in self._iter_files(directory):
            report.discovered += 1
            try:
                if path.suffix.lower() not in SETTINGS.allowed_extensions:
                    report.skipped += 1
                    continue
                if path.stat().st_size > SETTINGS.max_file_bytes:
                    report.skipped += 1
                    continue
                self._save(self._record(path))
                report.indexed += 1
            except Exception as exc:  # keep scanning; expose path and reason to caller
                report.errors.append(f"{path}: {type(exc).__name__}: {exc}")
        return report

    def semantic_file_search(self, query: str, file_type: str | None = None, limit: int = 10) -> list[dict[str, object]]:
        """Search indexed files by meaning using the local embedding model."""
        if not query.strip():
            raise ValueError("Search query cannot be empty")
        collection = self._vector_collection()
        where = {"extension": file_type.lower() if file_type.startswith(".") else f".{file_type.lower()}"} if file_type else None
        result = collection.query(query_texts=[query], n_results=max(1, min(limit, 100)), where=where)
        matches: list[dict[str, object]] = []
        ids = result.get("ids", [[]])[0]
        docs = result.get("documents", [[]])[0]
        metas = result.get("metadatas", [[]])[0]
        distances = result.get("distances", [[]])[0]
        for file_id, document, metadata, distance in zip(ids, docs, metas, distances):
            matches.append({"path": file_id, "document": (document or "")[:350], "metadata": metadata, "distance": distance})
        return matches

    def remove_missing_records(self, directory_path: str | Path) -> int:
        """Remove stale index rows for a scanned subtree and its vector entries."""
        directory = resolve_in_root(directory_path, must_exist=True)
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute("SELECT path FROM files").fetchall()
            stale = [row[0] for row in rows if Path(row[0]).is_relative_to(directory) and not Path(row[0]).exists()]
            conn.executemany("DELETE FROM files WHERE path=?", [(p,) for p in stale])
        if stale:
            self._vector_collection().delete(ids=stale)
        return len(stale)


_DEFAULT_INDEXER: FileIndexer | None = None


def refresh_after_changes(removed_paths: list[str | Path], indexed_paths: list[str | Path]) -> None:
    """Refresh previously indexed paths after a confirmed move, edit, or deletion."""
    global _DEFAULT_INDEXER
    if _DEFAULT_INDEXER is None:
        if not (SETTINGS.data_dir / "files.sqlite3").exists():
            return
        _DEFAULT_INDEXER = FileIndexer()
    indexer = _DEFAULT_INDEXER
    removals = [str(Path(path)) for path in removed_paths]
    additions = [Path(path) for path in indexed_paths]
    with sqlite3.connect(indexer.db_path) as conn:
        tracked = {row[0] for row in conn.execute(
            f"SELECT path FROM files WHERE path IN ({','.join('?' for _ in removals)})", removals
        ).fetchall()} if removals else set()
        delete_paths = [path for path in removals if path in tracked and Path(path) not in additions]
        if delete_paths:
            conn.executemany("DELETE FROM files WHERE path=?", [(path,) for path in delete_paths])
    for path in additions:
        old_matches = [old for old in removals if old in tracked]
        if old_matches and path.exists() and path.suffix.lower() in SETTINGS.allowed_extensions and path.stat().st_size <= SETTINGS.max_file_bytes:
            indexer._save(indexer._record(path))
    stale_ids = [path for path in removals if path in tracked and Path(path) not in additions]
    if stale_ids:
        # Delete IDs after upserts so a rename never loses its replacement record.
        indexer._vector_collection().delete(ids=stale_ids)


def scan_and_index_directory(directory_path: str | Path) -> ScanReport:
    """Convenience entry point used by the future agent/tools module."""
    global _DEFAULT_INDEXER
    if _DEFAULT_INDEXER is None:
        _DEFAULT_INDEXER = FileIndexer()
    return _DEFAULT_INDEXER.scan_and_index_directory(directory_path)


def semantic_file_search(query: str, file_type: str | None = None, limit: int = 10) -> list[dict[str, object]]:
    """Convenience semantic search entry point."""
    global _DEFAULT_INDEXER
    if _DEFAULT_INDEXER is None:
        _DEFAULT_INDEXER = FileIndexer()
    return _DEFAULT_INDEXER.semantic_file_search(query, file_type, limit)
