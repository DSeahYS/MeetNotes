from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import threading
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from app.context_builder import estimate_tokens
from app.models import (
    AppSettings,
    ChatMessage,
    ContextDoc,
    Folder,
    Meeting,
    MeetingImage,
    SegmentKind,
    TranscriptSegment,
    utc_now_iso,
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def slugify_name(name: str) -> str:
    slug = _SLUG_RE.sub("-", (name or "").strip().lower()).strip("-")
    return slug or "folder"


def _sanitize_md_filename(filename: str) -> str:
    base = Path(filename or "note.md").name
    stem = _SAFE_FILENAME_RE.sub("-", Path(base).stem).strip("-._") or "note"
    return f"{stem}.md"


def _sanitize_image_filename(filename: str) -> str:
    base = Path(filename or "screenshot.png").name
    stem = _SAFE_FILENAME_RE.sub("-", Path(base).stem).strip("-._") or "screenshot"
    ext = Path(base).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
        ext = ".png"
    return f"{stem}{ext}"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ensure_within(base: Path, target: Path) -> Path:
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_base):
        raise ValueError(f"Path traversal blocked: {target}")
    return resolved_target


def _json_loads_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(x) for x in data]
    except json.JSONDecodeError:
        pass
    return []


class Database:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.folders_dir = self.data_dir / "folders"
        self.recordings_dir = self.data_dir / "recordings"
        self.templates_dir = self.data_dir / "templates"
        self.exports_dir = self.data_dir / "exports"
        self.images_dir = self.data_dir / "images"
        for d in (
            self.data_dir,
            self.folders_dir,
            self.recordings_dir,
            self.templates_dir,
            self.exports_dir,
            self.images_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "meetnotes.db"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS folders (
                id TEXT PRIMARY KEY,
                slug TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                glossary_text TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS context_docs (
                id TEXT PRIMARY KEY,
                folder_id TEXT NOT NULL,
                title TEXT NOT NULL,
                filename TEXT NOT NULL,
                disk_path TEXT NOT NULL,
                pinned INTEGER NOT NULL DEFAULT 1,
                content_hash TEXT NOT NULL DEFAULT '',
                token_estimate INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE CASCADE,
                UNIQUE (folder_id, filename)
            );

            CREATE TABLE IF NOT EXISTS meetings (
                id TEXT PRIMARY KEY,
                folder_id TEXT,
                title TEXT NOT NULL,
                template_id TEXT NOT NULL DEFAULT 'general',
                started_at TEXT NOT NULL,
                ended_at TEXT,
                audio_path TEXT,
                status TEXT NOT NULL DEFAULT 'recording',
                scratchpad_md TEXT NOT NULL DEFAULT '',
                summary_md TEXT NOT NULL DEFAULT '',
                decisions_json TEXT NOT NULL DEFAULT '[]',
                action_items_json TEXT NOT NULL DEFAULT '[]',
                open_questions_json TEXT NOT NULL DEFAULT '[]',
                follow_up_email TEXT NOT NULL DEFAULT '',
                live_summary_json TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS transcript_segments (
                id TEXT PRIMARY KEY,
                meeting_id TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'speech',
                start_s REAL NOT NULL DEFAULT 0.0,
                end_s REAL NOT NULL DEFAULT 0.0,
                speaker TEXT NOT NULL DEFAULT 'You',
                text TEXT NOT NULL DEFAULT '',
                is_provisional INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_segments_meeting_time
                ON transcript_segments(meeting_id, start_s);

            CREATE TABLE IF NOT EXISTS meeting_images (
                id TEXT PRIMARY KEY,
                meeting_id TEXT NOT NULL,
                start_s REAL NOT NULL DEFAULT 0.0,
                filename TEXT NOT NULL,
                disk_path TEXT NOT NULL,
                caption TEXT NOT NULL DEFAULT '',
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_images_meeting_time
                ON meeting_images(meeting_id, start_s, created_at);

            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                folder_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                sources_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                FOREIGN KEY (folder_id) REFERENCES folders(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_chat_folder_time
                ON chat_messages(folder_id, created_at);

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def folder_disk_dir(self, slug: str) -> Path:
        return _ensure_within(self.folders_dir, self.folders_dir / slug)

    def _ensure_folder_layout(self, slug: str) -> Path:
        root = self.folder_disk_dir(slug)
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "notes").mkdir(parents=True, exist_ok=True)
        glossary_path = root / "glossary.txt"
        if not glossary_path.exists():
            glossary_path.write_text("", encoding="utf-8")
        return root

    def _unique_slug(self, name: str) -> str:
        base = slugify_name(name)
        candidate = base
        suffix = 2
        while True:
            row = self._conn.execute("SELECT 1 FROM folders WHERE slug = ?", (candidate,)).fetchone()
            disk_exists = (self.folders_dir / candidate).exists()
            if row is None and not disk_exists:
                return candidate
            candidate = f"{base}-{suffix}"
            suffix += 1

    def _row_to_folder(self, row: sqlite3.Row) -> Folder:
        return Folder(
            id=row["id"],
            slug=row["slug"],
            name=row["name"],
            description=row["description"],
            glossary_text=row["glossary_text"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_doc(self, row: sqlite3.Row) -> ContextDoc:
        return ContextDoc(
            id=row["id"],
            folder_id=row["folder_id"],
            title=row["title"],
            filename=row["filename"],
            disk_path=row["disk_path"],
            pinned=bool(row["pinned"]),
            content_hash=row["content_hash"],
            token_estimate=int(row["token_estimate"]),
            updated_at=row["updated_at"],
        )

    def _row_to_meeting(self, row: sqlite3.Row) -> Meeting:
        return Meeting(
            id=row["id"],
            folder_id=row["folder_id"],
            title=row["title"],
            template_id=row["template_id"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            audio_path=row["audio_path"],
            status=row["status"],
            scratchpad_md=row["scratchpad_md"],
            summary_md=row["summary_md"],
            decisions=_json_loads_list(row["decisions_json"]),
            action_items=_json_loads_list(row["action_items_json"]),
            open_questions=_json_loads_list(row["open_questions_json"]),
            follow_up_email=row["follow_up_email"],
            live_summary_json=row["live_summary_json"],
        )

    def _row_to_segment(self, row: sqlite3.Row) -> TranscriptSegment:
        return TranscriptSegment(
            id=row["id"],
            meeting_id=row["meeting_id"],
            kind=SegmentKind(row["kind"]),
            start_s=float(row["start_s"]),
            end_s=float(row["end_s"]),
            speaker=row["speaker"],
            text=row["text"],
            is_provisional=bool(row["is_provisional"]),
        )

    def _row_to_image(self, row: sqlite3.Row) -> MeetingImage:
        return MeetingImage(
            id=row["id"],
            meeting_id=row["meeting_id"],
            start_s=float(row["start_s"]),
            filename=row["filename"],
            disk_path=row["disk_path"],
            caption=row["caption"],
            width=int(row["width"]),
            height=int(row["height"]),
            created_at=row["created_at"],
        )

    def _meeting_images_dir(self, meeting_id: str) -> Path:
        if not meeting_id or Path(meeting_id).name != meeting_id or meeting_id in (".", ".."):
            raise ValueError(f"Invalid meeting id for image storage: {meeting_id}")
        return _ensure_within(self.images_dir, self.images_dir / meeting_id)

    def _row_to_chat(self, row: sqlite3.Row) -> ChatMessage:
        return ChatMessage(
            id=row["id"],
            folder_id=row["folder_id"],
            role=row["role"],
            content=row["content"],
            sources=_json_loads_list(row["sources_json"]),
            created_at=row["created_at"],
        )

    def _sync_folder_from_disk_locked(self, folder_row: sqlite3.Row) -> None:
        folder_id = folder_row["id"]
        slug = folder_row["slug"]
        folder_dir = self._ensure_folder_layout(slug)
        changed = False
        now = utc_now_iso()

        glossary_path = _ensure_within(folder_dir, folder_dir / "glossary.txt")
        if glossary_path.is_file():
            disk_glossary = glossary_path.read_text(encoding="utf-8")
            if disk_glossary != folder_row["glossary_text"]:
                self._conn.execute(
                    "UPDATE folders SET glossary_text = ?, updated_at = ? WHERE id = ?",
                    (disk_glossary, now, folder_id),
                )
                changed = True

        docs_dir = _ensure_within(folder_dir, folder_dir / "docs")
        existing_rows = self._conn.execute(
            "SELECT * FROM context_docs WHERE folder_id = ?", (folder_id,)
        ).fetchall()
        by_filename = {r["filename"]: r for r in existing_rows}
        seen_filenames: set[str] = set()

        for path in sorted(docs_dir.glob("*.md")):
            if not path.is_file():
                continue
            resolved = _ensure_within(docs_dir, path)
            fname = resolved.name
            seen_filenames.add(fname)
            content = resolved.read_text(encoding="utf-8")
            chash = _sha256_text(content)
            tokens = estimate_tokens(content)
            existing = by_filename.get(fname)
            if existing is None:
                title = resolved.stem.replace("-", " ").replace("_", " ").strip() or resolved.stem
                self._conn.execute(
                    """
                    INSERT INTO context_docs
                        (id, folder_id, title, filename, disk_path, pinned, content_hash, token_estimate, updated_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (str(uuid.uuid4()), folder_id, title, fname, str(resolved), chash, tokens, now),
                )
                changed = True
            elif existing["content_hash"] != chash or existing["disk_path"] != str(resolved):
                self._conn.execute(
                    """
                    UPDATE context_docs
                    SET disk_path = ?, content_hash = ?, token_estimate = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (str(resolved), chash, tokens, now, existing["id"]),
                )
                changed = True

        for fname, existing in by_filename.items():
            if fname not in seen_filenames:
                self._conn.execute("DELETE FROM context_docs WHERE id = ?", (existing["id"],))
                changed = True

        if changed:
            self._conn.commit()

    def get_settings(self) -> AppSettings:
        with self._lock:
            row = self._conn.execute("SELECT value_json FROM settings WHERE key = 'app_settings'").fetchone()
            if row is None:
                settings = AppSettings()
                self.save_settings(settings)
                return settings
            try:
                data = json.loads(row["value_json"])
                return AppSettings.model_validate(data)
            except Exception:
                return AppSettings()

    def save_settings(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            payload = settings.model_dump_json()
            self._conn.execute(
                """
                INSERT INTO settings (key, value_json) VALUES ('app_settings', ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                """,
                (payload,),
            )
            self._conn.commit()
            return settings

    def update_settings(self, patch: dict[str, Any]) -> AppSettings:
        with self._lock:
            current = self.get_settings().model_dump()
            valid_keys = set(AppSettings.model_fields.keys())
            for k, v in (patch or {}).items():
                if k in valid_keys:
                    current[k] = v
            updated = AppSettings.model_validate(current)
            return self.save_settings(updated)

    def create_folder(self, name: str, description: str = "", glossary_text: str = "") -> Folder:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Folder name is required")
        with self._lock:
            slug = self._unique_slug(clean_name)
            folder_id = str(uuid.uuid4())
            now = utc_now_iso()
            folder_dir = self._ensure_folder_layout(slug)
            (folder_dir / "glossary.txt").write_text(glossary_text or "", encoding="utf-8")
            self._conn.execute(
                """
                INSERT INTO folders (id, slug, name, description, glossary_text, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (folder_id, slug, clean_name, (description or "").strip(), glossary_text or "", now, now),
            )
            self._conn.commit()
            return self.get_folder(folder_id)  # type: ignore[return-value]

    def get_folder(self, folder_id: str, *, sync_disk: bool = True) -> Folder | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
            if row is None:
                return None
            if sync_disk:
                self._sync_folder_from_disk_locked(row)
                row = self._conn.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
            return self._row_to_folder(row) if row is not None else None

    def list_folders(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM folders ORDER BY updated_at DESC, name ASC").fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                self._sync_folder_from_disk_locked(row)
                refreshed = self._conn.execute("SELECT * FROM folders WHERE id = ?", (row["id"],)).fetchone()
                if refreshed is None:
                    continue
                meeting_count = self._conn.execute(
                    "SELECT COUNT(*) FROM meetings WHERE folder_id = ?", (row["id"],)
                ).fetchone()[0]
                doc_count = self._conn.execute(
                    "SELECT COUNT(*) FROM context_docs WHERE folder_id = ?", (row["id"],)
                ).fetchone()[0]
                item = self._row_to_folder(refreshed).model_dump(mode="json")
                item["meeting_count"] = int(meeting_count)
                item["doc_count"] = int(doc_count)
                out.append(item)
            return out

    def update_folder(
        self,
        folder_id: str,
        name: str | None = None,
        description: str | None = None,
        glossary_text: str | None = None,
    ) -> Folder:
        with self._lock:
            row = self._conn.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
            if row is None:
                raise KeyError(f"Folder not found: {folder_id}")
            new_name = row["name"] if name is None else name.strip() or row["name"]
            new_desc = row["description"] if description is None else description
            new_glossary = row["glossary_text"] if glossary_text is None else glossary_text
            now = utc_now_iso()
            folder_dir = self._ensure_folder_layout(row["slug"])
            if glossary_text is not None:
                glossary_path = _ensure_within(folder_dir, folder_dir / "glossary.txt")
                glossary_path.write_text(new_glossary, encoding="utf-8")
            self._conn.execute(
                """
                UPDATE folders
                SET name = ?, description = ?, glossary_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_name, new_desc, new_glossary, now, folder_id),
            )
            self._conn.commit()
            return self.get_folder(folder_id, sync_disk=False)  # type: ignore[return-value]

    def delete_folder(self, folder_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
            self._conn.commit()

    def list_context_docs(self, folder_id: str, *, sync_disk: bool = True) -> list[ContextDoc]:
        with self._lock:
            if sync_disk:
                frow = self._conn.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
                if frow is not None:
                    self._sync_folder_from_disk_locked(frow)
            rows = self._conn.execute(
                "SELECT * FROM context_docs WHERE folder_id = ? ORDER BY pinned DESC, updated_at DESC",
                (folder_id,),
            ).fetchall()
            return [self._row_to_doc(r) for r in rows]

    def get_context_doc(self, doc_id: str) -> ContextDoc | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM context_docs WHERE id = ?", (doc_id,)).fetchone()
            if row is None:
                return None
            frow = self._conn.execute("SELECT * FROM folders WHERE id = ?", (row["folder_id"],)).fetchone()
            if frow is not None:
                self._sync_folder_from_disk_locked(frow)
            row = self._conn.execute("SELECT * FROM context_docs WHERE id = ?", (doc_id,)).fetchone()
            return self._row_to_doc(row) if row is not None else None

    def read_context_doc_content(self, doc: ContextDoc) -> str:
        with self._lock:
            frow = self._conn.execute("SELECT slug FROM folders WHERE id = ?", (doc.folder_id,)).fetchone()
            if frow is None:
                return ""
            folder_dir = self._ensure_folder_layout(frow["slug"])
            target = _ensure_within(folder_dir / "docs", Path(doc.disk_path))
            if not target.is_file():
                return ""
            return target.read_text(encoding="utf-8")

    def save_context_doc(
        self,
        folder_id: str,
        filename: str,
        content: str,
        *,
        title: str | None = None,
        pinned: bool = True,
    ) -> ContextDoc:
        with self._lock:
            frow = self._conn.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
            if frow is None:
                raise KeyError(f"Folder not found: {folder_id}")
            folder_dir = self._ensure_folder_layout(frow["slug"])
            docs_dir = folder_dir / "docs"
            safe_name = _sanitize_md_filename(filename)
            target = _ensure_within(docs_dir, docs_dir / safe_name)
            text = content or ""
            target.write_text(text, encoding="utf-8")
            chash = _sha256_text(text)
            tokens = estimate_tokens(text)
            now = utc_now_iso()
            existing = self._conn.execute(
                "SELECT * FROM context_docs WHERE folder_id = ? AND filename = ?",
                (folder_id, safe_name),
            ).fetchone()
            if existing is None:
                doc_id = str(uuid.uuid4())
                clean_title = (title or Path(safe_name).stem.replace("-", " ").replace("_", " ")).strip() or safe_name
                self._conn.execute(
                    """
                    INSERT INTO context_docs
                        (id, folder_id, title, filename, disk_path, pinned, content_hash, token_estimate, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (doc_id, folder_id, clean_title, safe_name, str(target), int(pinned), chash, tokens, now),
                )
            else:
                doc_id = existing["id"]
                clean_title = existing["title"] if title is None else (title.strip() or existing["title"])
                self._conn.execute(
                    """
                    UPDATE context_docs
                    SET title = ?, disk_path = ?, content_hash = ?, token_estimate = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clean_title, str(target), chash, tokens, now, doc_id),
                )
            self._conn.execute("UPDATE folders SET updated_at = ? WHERE id = ?", (now, folder_id))
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM context_docs WHERE id = ?", (doc_id,)).fetchone()
            return self._row_to_doc(row)

    def update_context_doc(
        self,
        doc_id: str,
        *,
        pinned: bool | None = None,
        content: str | None = None,
        title: str | None = None,
    ) -> ContextDoc:
        with self._lock:
            row = self._conn.execute("SELECT * FROM context_docs WHERE id = ?", (doc_id,)).fetchone()
            if row is None:
                raise KeyError(f"Context doc not found: {doc_id}")
            frow = self._conn.execute("SELECT * FROM folders WHERE id = ?", (row["folder_id"],)).fetchone()
            if frow is None:
                raise KeyError(f"Folder not found for doc: {doc_id}")
            folder_dir = self._ensure_folder_layout(frow["slug"])
            target = _ensure_within(folder_dir / "docs", Path(row["disk_path"]))
            new_pinned = int(row["pinned"]) if pinned is None else int(bool(pinned))
            new_title = row["title"] if title is None else (title.strip() or row["title"])
            new_hash = row["content_hash"]
            new_tokens = int(row["token_estimate"])
            if content is not None:
                target.write_text(content, encoding="utf-8")
                new_hash = _sha256_text(content)
                new_tokens = estimate_tokens(content)
            now = utc_now_iso()
            self._conn.execute(
                """
                UPDATE context_docs
                SET title = ?, pinned = ?, content_hash = ?, token_estimate = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_pinned, new_hash, new_tokens, now, doc_id),
            )
            self._conn.execute("UPDATE folders SET updated_at = ? WHERE id = ?", (now, row["folder_id"]))
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM context_docs WHERE id = ?", (doc_id,)).fetchone()
            return self._row_to_doc(updated)

    def delete_context_doc(self, doc_id: str) -> None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM context_docs WHERE id = ?", (doc_id,)).fetchone()
            if row is None:
                return
            frow = self._conn.execute("SELECT slug FROM folders WHERE id = ?", (row["folder_id"],)).fetchone()
            if frow is not None:
                folder_dir = self._ensure_folder_layout(frow["slug"])
                try:
                    target = _ensure_within(folder_dir / "docs", Path(row["disk_path"]))
                    if target.is_file():
                        target.unlink()
                except (ValueError, OSError):
                    pass
            self._conn.execute("DELETE FROM context_docs WHERE id = ?", (doc_id,))
            self._conn.commit()

    def create_meeting(
        self,
        title: str,
        folder_id: str | None = None,
        template_id: str = "general",
        *,
        meeting_id: str | None = None,
        audio_path: str | None = None,
        status: str = "recording",
    ) -> Meeting:
        with self._lock:
            mid = meeting_id or str(uuid.uuid4())
            now = utc_now_iso()
            clean_title = (title or "").strip() or f"Meeting {now[:16].replace('T', ' ')}"
            resolved_folder = folder_id or None
            if resolved_folder is not None:
                exists = self._conn.execute("SELECT 1 FROM folders WHERE id = ?", (resolved_folder,)).fetchone()
                if exists is None:
                    raise KeyError(f"Folder not found: {resolved_folder}")
            self._conn.execute(
                """
                INSERT INTO meetings (id, folder_id, title, template_id, started_at, audio_path, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, resolved_folder, clean_title, template_id or "general", now, audio_path, status),
            )
            if resolved_folder:
                self._conn.execute("UPDATE folders SET updated_at = ? WHERE id = ?", (now, resolved_folder))
            self._conn.commit()
            return self.get_meeting(mid)  # type: ignore[return-value]

    def get_meeting(self, meeting_id: str) -> Meeting | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            return self._row_to_meeting(row) if row is not None else None

    def list_meetings(self, folder_id: str | None = None, query: str = "") -> list[Meeting]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if folder_id:
                clauses.append("m.folder_id = ?")
                params.append(folder_id)
            q = (query or "").strip().lower()
            if q:
                like = f"%{q}%"
                clauses.append(
                    """
                    (
                        LOWER(m.title) LIKE ?
                        OR LOWER(m.summary_md) LIKE ?
                        OR LOWER(m.scratchpad_md) LIKE ?
                        OR EXISTS (
                            SELECT 1 FROM transcript_segments s
                            WHERE s.meeting_id = m.id AND LOWER(s.text) LIKE ?
                        )
                    )
                    """
                )
                params.extend([like, like, like, like])
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._conn.execute(
                f"SELECT m.* FROM meetings m {where_sql} ORDER BY m.started_at DESC",
                params,
            ).fetchall()
            return [self._row_to_meeting(r) for r in rows]

    def update_meeting(
        self,
        meeting_id: str,
        *,
        title: str | None = None,
        folder_id: str | None = None,
        set_folder: bool = False,
        template_id: str | None = None,
        ended_at: str | None = None,
        audio_path: str | None = None,
        status: str | None = None,
        scratchpad_md: str | None = None,
        summary_md: str | None = None,
        decisions: list[str] | None = None,
        action_items: list[str] | None = None,
        open_questions: list[str] | None = None,
        follow_up_email: str | None = None,
        live_summary_json: str | None = None,
    ) -> Meeting:
        with self._lock:
            row = self._conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            if row is None:
                raise KeyError(f"Meeting not found: {meeting_id}")
            updates: dict[str, Any] = {}
            if title is not None:
                updates["title"] = title.strip() or row["title"]
            if set_folder:
                if folder_id:
                    exists = self._conn.execute("SELECT 1 FROM folders WHERE id = ?", (folder_id,)).fetchone()
                    if exists is None:
                        raise KeyError(f"Folder not found: {folder_id}")
                updates["folder_id"] = folder_id or None
            if template_id is not None:
                updates["template_id"] = template_id
            if ended_at is not None:
                updates["ended_at"] = ended_at
            if audio_path is not None:
                updates["audio_path"] = audio_path
            if status is not None:
                updates["status"] = status
            if scratchpad_md is not None:
                updates["scratchpad_md"] = scratchpad_md
            if summary_md is not None:
                updates["summary_md"] = summary_md
            if decisions is not None:
                updates["decisions_json"] = json.dumps(decisions)
            if action_items is not None:
                updates["action_items_json"] = json.dumps(action_items)
            if open_questions is not None:
                updates["open_questions_json"] = json.dumps(open_questions)
            if follow_up_email is not None:
                updates["follow_up_email"] = follow_up_email
            if live_summary_json is not None:
                updates["live_summary_json"] = live_summary_json
            if updates:
                assignments = ", ".join(f"{col} = ?" for col in updates.keys())
                self._conn.execute(
                    f"UPDATE meetings SET {assignments} WHERE id = ?",
                    [*updates.values(), meeting_id],
                )
                self._conn.commit()
            return self.get_meeting(meeting_id)  # type: ignore[return-value]

    def delete_meeting(self, meeting_id: str) -> None:
        with self._lock:
            row = self._conn.execute("SELECT audio_path FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            self._conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
            self._conn.commit()
        if row and row["audio_path"]:
            try:
                audio = _ensure_within(self.recordings_dir, Path(row["audio_path"]))
                if audio.is_file():
                    audio.unlink()
            except (ValueError, OSError):
                pass
        try:
            img_dir = self._meeting_images_dir(meeting_id)
            if img_dir.is_dir():
                shutil.rmtree(img_dir, ignore_errors=True)
        except ValueError:
            pass

    def mark_orphaned_meetings_interrupted(self) -> int:
        with self._lock:
            now = utc_now_iso()
            cur = self._conn.execute(
                """
                UPDATE meetings
                SET status = 'interrupted', ended_at = COALESCE(ended_at, ?)
                WHERE status IN ('recording', 'paused', 'finalizing')
                """,
                (now,),
            )
            self._conn.commit()
            return int(cur.rowcount)

    def add_segment(
        self,
        meeting_id: str,
        *,
        kind: SegmentKind = SegmentKind.SPEECH,
        start_s: float = 0.0,
        end_s: float = 0.0,
        speaker: str = "You",
        text: str = "",
        is_provisional: bool = False,
        segment_id: str | None = None,
    ) -> TranscriptSegment:
        with self._lock:
            sid = segment_id or str(uuid.uuid4())
            self._conn.execute(
                """
                INSERT INTO transcript_segments
                    (id, meeting_id, kind, start_s, end_s, speaker, text, is_provisional)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, meeting_id, kind.value, float(start_s), float(end_s), speaker, text, int(is_provisional)),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM transcript_segments WHERE id = ?", (sid,)).fetchone()
            return self._row_to_segment(row)

    def list_segments(self, meeting_id: str) -> list[TranscriptSegment]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? ORDER BY start_s ASC, rowid ASC",
                (meeting_id,),
            ).fetchall()
            return [self._row_to_segment(r) for r in rows]

    def update_segment(self, segment_id: str, text: str, speaker: str | None = None) -> TranscriptSegment:
        with self._lock:
            row = self._conn.execute("SELECT * FROM transcript_segments WHERE id = ?", (segment_id,)).fetchone()
            if row is None:
                raise KeyError(f"Segment not found: {segment_id}")
            new_speaker = row["speaker"] if speaker is None else speaker
            self._conn.execute(
                "UPDATE transcript_segments SET text = ?, speaker = ? WHERE id = ?",
                (text, new_speaker, segment_id),
            )
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM transcript_segments WHERE id = ?", (segment_id,)).fetchone()
            return self._row_to_segment(updated)

    def add_meeting_image(
        self,
        meeting_id: str,
        raw_bytes: bytes,
        *,
        start_s: float = 0.0,
        caption: str = "",
        filename: str = "screenshot.png",
    ) -> MeetingImage:
        if not raw_bytes:
            raise ValueError("Image data is empty")
        try:
            with Image.open(BytesIO(raw_bytes)) as probe:
                probe.verify()
            with Image.open(BytesIO(raw_bytes)) as opened:
                img = ImageOps.exif_transpose(opened)
                img.load()
                has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
                if has_alpha:
                    normalized = img.convert("RGBA")
                elif img.mode not in ("RGB", "RGBA"):
                    normalized = img.convert("RGB")
                else:
                    normalized = img
                width, height = normalized.size
                png_buf = BytesIO()
                normalized.save(png_buf, format="PNG")
                png_bytes = png_buf.getvalue()
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise ValueError(f"Invalid image data: {exc}") from exc

        clean_name = _sanitize_image_filename(filename)
        image_id = str(uuid.uuid4())
        now = utc_now_iso()
        target_dir = self._meeting_images_dir(meeting_id)

        with self._lock:
            exists = self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            if exists is None:
                raise KeyError(f"Meeting not found: {meeting_id}")
            target_dir.mkdir(parents=True, exist_ok=True)
            target_path = _ensure_within(self.images_dir, target_dir / f"{image_id}.png")
            target_path.write_bytes(png_bytes)
            try:
                self._conn.execute(
                    """
                    INSERT INTO meeting_images
                        (id, meeting_id, start_s, filename, disk_path, caption, width, height, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        image_id,
                        meeting_id,
                        float(start_s),
                        clean_name,
                        str(target_path),
                        (caption or "").strip(),
                        int(width),
                        int(height),
                        now,
                    ),
                )
                self._conn.commit()
            except Exception:
                try:
                    target_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            row = self._conn.execute("SELECT * FROM meeting_images WHERE id = ?", (image_id,)).fetchone()
            return self._row_to_image(row)

    def list_meeting_images(self, meeting_id: str) -> list[MeetingImage]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM meeting_images
                WHERE meeting_id = ?
                ORDER BY start_s ASC, created_at ASC, rowid ASC
                """,
                (meeting_id,),
            ).fetchall()
            return [self._row_to_image(r) for r in rows]

    def get_meeting_image(self, image_id: str) -> MeetingImage | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM meeting_images WHERE id = ?", (image_id,)).fetchone()
            return self._row_to_image(row) if row is not None else None

    def update_meeting_image_caption(self, image_id: str, caption: str) -> MeetingImage:
        with self._lock:
            row = self._conn.execute("SELECT * FROM meeting_images WHERE id = ?", (image_id,)).fetchone()
            if row is None:
                raise KeyError(f"Meeting image not found: {image_id}")
            self._conn.execute(
                "UPDATE meeting_images SET caption = ? WHERE id = ?",
                ((caption or "").strip(), image_id),
            )
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM meeting_images WHERE id = ?", (image_id,)).fetchone()
            return self._row_to_image(updated)

    def delete_meeting_image(self, image_id: str) -> None:
        with self._lock:
            row = self._conn.execute("SELECT disk_path FROM meeting_images WHERE id = ?", (image_id,)).fetchone()
            if row is None:
                return
            self._conn.execute("DELETE FROM meeting_images WHERE id = ?", (image_id,))
            self._conn.commit()
        try:
            target = _ensure_within(self.images_dir, Path(row["disk_path"]))
            if target.is_file():
                target.unlink()
        except (ValueError, OSError):
            pass

    def add_chat_message(
        self,
        folder_id: str,
        role: str,
        content: str,
        sources: list[str] | None = None,
        *,
        message_id: str | None = None,
    ) -> ChatMessage:
        with self._lock:
            mid = message_id or str(uuid.uuid4())
            now = utc_now_iso()
            self._conn.execute(
                """
                INSERT INTO chat_messages (id, folder_id, role, content, sources_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (mid, folder_id, role, content, json.dumps(sources or []), now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM chat_messages WHERE id = ?", (mid,)).fetchone()
            return self._row_to_chat(row)

    def list_chat_messages(self, folder_id: str) -> list[ChatMessage]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM chat_messages WHERE folder_id = ? ORDER BY created_at ASC, rowid ASC",
                (folder_id,),
            ).fetchall()
            return [self._row_to_chat(r) for r in rows]

    def clear_folder_chat(self, folder_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM chat_messages WHERE folder_id = ?", (folder_id,))
            self._conn.commit()

    def write_meeting_export(self, meeting: Meeting, markdown: str) -> Path:
        date_part = (meeting.started_at or utc_now_iso())[:10]
        filename = f"{date_part}-{slugify_name(meeting.title)}.md"
        if meeting.folder_id:
            folder = self.get_folder(meeting.folder_id, sync_disk=False)
            if folder is not None:
                notes_dir = self._ensure_folder_layout(folder.slug) / "notes"
                target = _ensure_within(notes_dir, notes_dir / filename)
                target.write_text(markdown, encoding="utf-8")
                return target
        target = _ensure_within(self.exports_dir, self.exports_dir / filename)
        target.write_text(markdown, encoding="utf-8")
        return target

    def resolve_safe_data_path(self, subpath: str = "") -> Path:
        clean = (subpath or "").strip().lstrip("/\\")
        if not clean:
            return self.data_dir
        return _ensure_within(self.data_dir, self.data_dir / clean)
