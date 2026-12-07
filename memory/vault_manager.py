"""Obsidian Vault manager: safe filesystem access, Markdown parsing, and backups."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from config import RECOMMENDED_VAULT_FOLDERS

logger = logging.getLogger("second_brain.vault")

FORBIDDEN_TOP_DIRS = {".obsidian", ".git", ".trash"}
SUPPORTED_TEXT_EXTENSIONS = {
    ".md", ".markdown", ".txt", ".csv", ".json", ".yaml", ".yml",
    ".xml", ".log", ".py", ".js", ".ts", ".css", ".sql", ".ini", ".cfg",
}
SUPPORTED_HTML_EXTENSIONS = {".html", ".htm"}
SUPPORTED_INDEX_EXTENSIONS = {".md", ".markdown"}

_FRONTMATTER_RE = re.compile(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", re.DOTALL)
_FENCED_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\[\]\n]+?)\]\]")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_INLINE_TAG_RE = re.compile(r"(?<![A-Za-z0-9_/#&])#([A-Za-zÀ-ÿ0-9_-]+(?:/[A-Za-zÀ-ÿ0-9_-]+)*)")
_TASK_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.+?)\s*$")
_DUE_DATE_RE = re.compile(r"(?:📅|due:|@)\s*(\d{4}-\d{2}-\d{2})")


class VaultSecurityError(ValueError):
    """Raised when a path escapes the vault or targets protected Obsidian folders."""


class VaultNotConfiguredError(RuntimeError):
    """Raised when no valid Obsidian vault path is configured."""


@dataclass
class ParsedNote:
    """Structured representation of an Obsidian Markdown note."""

    rel_path: str
    stem: str
    title: str
    folder: str
    category: str
    note_type: str
    status: str
    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    raw_content: str = ""
    tags: list[tuple[str, str]] = field(default_factory=list)  # (tag, source)
    wikilinks: list[dict[str, str]] = field(default_factory=list)
    tasks: list[dict[str, Any]] = field(default_factory=list)
    headings: list[dict[str, Any]] = field(default_factory=list)
    excerpt: str = ""
    word_count: int = 0
    char_count: int = 0
    mtime: float = 0.0
    size: int = 0
    content_hash: str = ""
    created_at: str = ""
    updated_at: str = ""


def normalize_rel_path(rel_path: str) -> str:
    """Normalizes a relative vault path using forward slashes."""
    cleaned = rel_path.replace("\\", "/").strip().lstrip("/")
    while "//" in cleaned:
        cleaned = cleaned.replace("//", "/")
    return cleaned


def strip_code_blocks(text: str) -> str:
    """Removes fenced and inline code blocks for accurate tag/link extraction."""
    no_fenced = _FENCED_CODE_RE.sub("", text)
    return _INLINE_CODE_RE.sub("", no_fenced)


def infer_category(rel_path: str, frontmatter: dict[str, Any]) -> str:
    """Infers PARA/system category from folder prefix or frontmatter without enforcing structure."""
    fm_cat = str(frontmatter.get("category") or frontmatter.get("para") or "").strip().lower()
    if fm_cat in {"project", "projects", "area", "areas", "resource", "resources", "archive", "inbox", "daily", "knowledge", "map"}:
        return fm_cat

    top = normalize_rel_path(rel_path).split("/", 1)[0].lower()
    if top in {"00_inbox", "borradores"} or "inbox" in top:
        return "inbox"
    if top in {"01_projects", "projects", "proyectos"}:
        return "projects"
    if top in {"ideas"}:
        return "ideas"
    if top in {"02_areas", "areas"}:
        return "areas"
    if top in {"03_knowledge", "knowledge", "resources", "recursos", "zettelkasten", "notas"}:
        return "knowledge"
    if top in {"04_daily", "daily", "diario"}:
        return "daily"
    if top in {"05_maps", "maps", "mocs", "mapas"}:
        return "maps"
    if top in {"06_archive", "archive", "archivo"}:
        return "archive"
    if top in {"90_ai"}:
        return "ai"
    if top in {"99_templates", "templates", "plantillas"}:
        return "templates"
    return "general"


class VaultManager:
    """Manages safe read/write operations on an Obsidian vault."""

    def __init__(self, vault_path: str | Path | None, backups_dir: Path) -> None:
        self._vault_root: Path | None = Path(vault_path).resolve() if vault_path else None
        self.backups_dir = Path(backups_dir)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    @property
    def vault_root(self) -> Path:
        if not self._vault_root or not self._vault_root.exists() or not self._vault_root.is_dir():
            raise VaultNotConfiguredError("No hay una bóveda de Obsidian válida configurada.")
        return self._vault_root

    def set_vault_path(self, vault_path: str | Path) -> Path:
        resolved = Path(vault_path).resolve()
        if not resolved.exists() or not resolved.is_dir():
            raise VaultNotConfiguredError(f"La ruta de la bóveda no existe o no es una carpeta: {vault_path}")
        self._vault_root = resolved
        return resolved

    def is_configured(self) -> bool:
        return bool(self._vault_root and self._vault_root.exists() and self._vault_root.is_dir())

    def resolve_safe_path(self, rel_path: str, *, allow_missing: bool = True) -> Path:
        """Validates and resolves a vault-relative path, blocking traversal and .obsidian."""
        root = self.vault_root
        if not rel_path or not isinstance(rel_path, str):
            raise VaultSecurityError("Ruta vacía o inválida.")

        raw = rel_path.strip()
        # Reject absolute paths or Windows drive prefixes
        if Path(raw).is_absolute() or (len(raw) >= 2 and raw[1] == ":"):
            raise VaultSecurityError("No se permiten rutas absolutas fuera de la bóveda.")

        norm = normalize_rel_path(raw)
        if not norm or norm == ".":
            raise VaultSecurityError("Ruta relativa inválida.")

        parts = [p for p in norm.split("/") if p]
        if any(p in {".", ".."} for p in parts):
            raise VaultSecurityError("Path traversal detectado y bloqueado.")

        if parts[0].lower() in FORBIDDEN_TOP_DIRS or any(p.lower() == ".obsidian" for p in parts):
            raise VaultSecurityError("El acceso a .obsidian, .git o .trash está protegido y bloqueado.")

        candidate = (root / Path(*parts)).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise VaultSecurityError("La ruta intenta salir del directorio de la bóveda.") from exc

        if not allow_missing and not candidate.exists():
            raise FileNotFoundError(f"El archivo no existe: {norm}")
        return candidate

    def to_rel_path(self, abs_path: Path) -> str:
        rel = abs_path.resolve().relative_to(self.vault_root)
        return rel.as_posix()

    def iter_note_files(self) -> list[Path]:
        """Lists all Markdown files in the vault using pruned os.walk, skipping .obsidian/.git/.trash."""
        root = self.vault_root
        results: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in FORBIDDEN_TOP_DIRS]
            for fn in filenames:
                if Path(fn).suffix.lower() in SUPPORTED_INDEX_EXTENSIONS:
                    results.append(Path(dirpath) / fn)
        results.sort(key=lambda p: p.as_posix().lower())
        return results

    def list_folders(self) -> list[str]:
        """Lists all non-protected folders in the vault using pruned os.walk."""
        root = self.vault_root
        folders: list[str] = []
        for dirpath, dirnames, _ in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d.lower() not in FORBIDDEN_TOP_DIRS)
            for d in dirnames:
                folders.append((Path(dirpath) / d).relative_to(root).as_posix())
        folders.sort(key=str.lower)
        return folders

    def get_obsidian_metadata(self) -> dict[str, Any]:
        """Read-only check of Obsidian configuration metadata without modifying .obsidian."""
        root = self.vault_root
        obs_dir = root / ".obsidian"
        info: dict[str, Any] = {"has_obsidian_dir": obs_dir.is_dir(), "daily_folder": None, "daily_template": None}
        if not obs_dir.is_dir():
            return info

        daily_cfg = obs_dir / "daily-notes.json"
        if daily_cfg.is_file():
            try:
                data = json.loads(daily_cfg.read_text(encoding="utf-8"))
                info["daily_folder"] = data.get("folder")
                info["daily_template"] = data.get("template")
            except Exception:
                pass
        return info

    def create_recommended_structure(self) -> list[str]:
        """Creates the optional PARA + CODE + Zettelkasten folders if missing (non-destructive)."""
        created: list[str] = []
        for folder in RECOMMENDED_VAULT_FOLDERS:
            target = self.resolve_safe_path(folder, allow_missing=True)
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
                created.append(folder)
        return created

    def create_folder(self, rel_folder: str) -> str:
        """Creates a folder safely inside the vault."""
        norm = normalize_rel_path(rel_folder)
        target = self.resolve_safe_path(norm, allow_missing=True)
        target.mkdir(parents=True, exist_ok=True)
        return self.to_rel_path(target)

    def read_raw(self, rel_path: str) -> str:
        target = self.resolve_safe_path(rel_path, allow_missing=False)
        return target.read_text(encoding="utf-8", errors="replace")

    def parse_note(self, rel_path: str) -> ParsedNote:
        """Reads and parses a Markdown note into metadata, links, tags, and tasks."""
        target = self.resolve_safe_path(rel_path, allow_missing=False)
        norm = self.to_rel_path(target)
        stat = target.stat()
        raw = target.read_text(encoding="utf-8", errors="replace")
        return self.parse_markdown_text(
            rel_path=norm,
            raw_content=raw,
            mtime=stat.st_mtime,
            size=stat.st_size,
            created_ts=getattr(stat, "st_birthtime", stat.st_ctime),
        )

    def parse_markdown_text(
        self,
        rel_path: str,
        raw_content: str,
        mtime: float = 0.0,
        size: int | None = None,
        created_ts: float | None = None,
    ) -> ParsedNote:
        """Parses Markdown string without requiring disk stat (useful for tests/previews)."""
        norm = normalize_rel_path(rel_path)
        p = Path(norm)
        stem = p.stem
        folder = p.parent.as_posix() if p.parent.as_posix() != "." else ""

        frontmatter: dict[str, Any] = {}
        body = raw_content
        fm_match = _FRONTMATTER_RE.match(raw_content)
        if fm_match:
            yaml_block = fm_match.group(1)
            try:
                loaded = yaml.safe_load(yaml_block)
                if isinstance(loaded, dict):
                    frontmatter = loaded
            except yaml.YAMLError:
                frontmatter = {}
            body = raw_content[fm_match.end() :]

        headings: list[dict[str, Any]] = []
        for h_match in _HEADING_RE.finditer(strip_code_blocks(body)):
            headings.append({"level": len(h_match.group(1)), "text": h_match.group(2).strip()})

        title = str(frontmatter.get("title") or "").strip()
        if not title and headings:
            h1 = next((h["text"] for h in headings if h["level"] == 1), None)
            title = h1 or stem
        if not title:
            title = stem

        # Extract tags from frontmatter + inline prose
        tags_seen: dict[str, str] = {}
        raw_fm_tags = frontmatter.get("tags") or frontmatter.get("tag")
        if isinstance(raw_fm_tags, str):
            for part in re.split(r"[,\s]+", raw_fm_tags.strip()):
                clean = part.lstrip("#").strip()
                if clean:
                    tags_seen.setdefault(clean, "frontmatter")
        elif isinstance(raw_fm_tags, list):
            for item in raw_fm_tags:
                clean = str(item).lstrip("#").strip()
                if clean:
                    tags_seen.setdefault(clean, "frontmatter")

        prose = strip_code_blocks(body)
        for tag_match in _INLINE_TAG_RE.finditer(prose):
            t = tag_match.group(1).strip()
            # Skip pure numeric hashes like #123
            if t and not t.isdigit():
                tags_seen.setdefault(t, "inline")

        # Extract wikilinks
        wikilinks: list[dict[str, str]] = []
        lines = body.splitlines()
        for line_idx, line in enumerate(lines):
            clean_line = strip_code_blocks(line)
            for wl_match in _WIKILINK_RE.finditer(clean_line):
                inner = wl_match.group(1).strip()
                if not inner:
                    continue
                target_part, _, alias_part = inner.partition("|")
                target_clean = target_part.split("#", 1)[0].strip()
                if target_clean:
                    wikilinks.append(
                        {
                            "target_name": target_clean,
                            "alias": alias_part.strip(),
                            "context_snippet": line.strip()[:220],
                        }
                    )

        # Also extract wikilinks inside frontmatter (e.g. related: ["[[Machine Learning]]"])
        related_fm = frontmatter.get("related")
        if isinstance(related_fm, list):
            for item in related_fm:
                for wl_match in _WIKILINK_RE.finditer(str(item)):
                    inner = wl_match.group(1).strip()
                    target_part, _, alias_part = inner.partition("|")
                    target_clean = target_part.split("#", 1)[0].strip()
                    if target_clean:
                        wikilinks.append(
                            {
                                "target_name": target_clean,
                                "alias": alias_part.strip(),
                                "context_snippet": f"frontmatter.related: {item}",
                            }
                        )

        # Extract tasks
        tasks: list[dict[str, Any]] = []
        for idx, line in enumerate(lines, start=1):
            t_match = _TASK_RE.match(line)
            if t_match:
                mark, task_text = t_match.group(1), t_match.group(2).strip()
                due_match = _DUE_DATE_RE.search(task_text)
                tasks.append(
                    {
                        "line_number": idx,
                        "text": task_text,
                        "completed": mark.lower() == "x",
                        "due_date": due_match.group(1) if due_match else "",
                    }
                )

        # Build clean excerpt
        plain_lines = [
            ln.strip()
            for ln in prose.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        excerpt = " ".join(plain_lines)[:280].strip()

        words = re.findall(r"\b\w+\b", prose, flags=re.UNICODE)
        content_hash = hashlib.sha256(raw_content.encode("utf-8", errors="replace")).hexdigest()

        created_iso = str(frontmatter.get("created") or "").strip()
        if not created_iso:
            ts = created_ts if created_ts is not None else mtime
            created_iso = (
                datetime.fromtimestamp(ts, tz=timezone.utc).replace(microsecond=0).isoformat()
                if ts
                else datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            )
        updated_iso = (
            datetime.fromtimestamp(mtime, tz=timezone.utc).replace(microsecond=0).isoformat()
            if mtime
            else datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        )

        category = infer_category(norm, frontmatter)
        note_type = str(frontmatter.get("type") or category or "note").strip().lower()
        status = str(frontmatter.get("status") or "active").strip().lower()

        return ParsedNote(
            rel_path=norm,
            stem=stem,
            title=title,
            folder=folder,
            category=category,
            note_type=note_type,
            status=status,
            frontmatter=frontmatter,
            body=body,
            raw_content=raw_content,
            tags=list(tags_seen.items()),
            wikilinks=wikilinks,
            tasks=tasks,
            headings=headings,
            excerpt=excerpt,
            word_count=len(words),
            char_count=len(raw_content),
            mtime=mtime,
            size=size if size is not None else len(raw_content.encode("utf-8")),
            content_hash=content_hash,
            created_at=created_iso,
            updated_at=updated_iso,
        )

    @staticmethod
    def render_markdown(frontmatter: dict[str, Any] | None, body: str) -> str:
        """Serializes YAML frontmatter and Markdown body cleanly."""
        cleaned_body = body.lstrip("\r\n")
        if not frontmatter:
            return cleaned_body if cleaned_body.endswith("\n") else cleaned_body + "\n"
        yaml_str = yaml.safe_dump(
            frontmatter,
            sort_keys=False,
            allow_unicode=True,
            default_flow_style=False,
        ).strip()
        out = f"---\n{yaml_str}\n---\n\n{cleaned_body}"
        return out if out.endswith("\n") else out + "\n"

    def backup_file(self, rel_path: str) -> str:
        """Creates a timestamped backup copy of an existing vault file in backups/."""
        target = self.resolve_safe_path(rel_path, allow_missing=False)
        norm = self.to_rel_path(target)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        safe_rel = norm.replace("/", "__")
        backup_target = self.backups_dir / f"{stamp}__{safe_rel}"
        backup_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup_target)
        logger.info("Backup created for %s -> %s", norm, backup_target.name)
        return str(backup_target)

    def write_note(
        self,
        rel_path: str,
        content: str,
        *,
        overwrite: bool = False,
        create_backup: bool = True,
    ) -> tuple[str, str]:
        """Writes a Markdown or Canvas file inside the vault, returning (rel_path, backup_path)."""
        norm = normalize_rel_path(rel_path)
        if not norm.lower().endswith((".md", ".markdown", ".canvas", ".txt")):
            norm = f"{norm}.md"
        target = self.resolve_safe_path(norm, allow_missing=True)

        backup_path = ""
        if target.exists():
            if not overwrite:
                raise FileExistsError(f"La nota ya existe y no se autorizó sobrescribirla: {norm}")
            if create_backup:
                backup_path = self.backup_file(norm)

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return self.to_rel_path(target), backup_path

    def move_note(self, src_rel_path: str, dst_rel_path: str, *, overwrite: bool = False) -> tuple[str, str]:
        """Moves/renames a file inside the vault safely, creating a backup first."""
        src = self.resolve_safe_path(src_rel_path, allow_missing=False)
        dst_norm = normalize_rel_path(dst_rel_path)
        dst = self.resolve_safe_path(dst_norm, allow_missing=True)
        if dst.exists() and not overwrite:
            raise FileExistsError(f"El destino ya existe: {dst_norm}")
        backup_path = self.backup_file(self.to_rel_path(src))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return self.to_rel_path(dst), backup_path

    def delete_note(self, rel_path: str) -> str:
        """Deletes a file from the vault ONLY after creating a backup copy."""
        target = self.resolve_safe_path(rel_path, allow_missing=False)
        backup_path = self.backup_file(self.to_rel_path(target))
        target.unlink()
        return backup_path

    def save_asset(self, filename: str, raw_bytes: bytes) -> str:
        """Stores an uploaded binary/media asset cleanly under Adjuntos/ without cluttering names."""
        safe_name = re.sub(r'[<>:"/\\|?*]+', "_", Path(filename).name).strip() or "archivo"
        rel_path = f"Adjuntos/{safe_name}"
        target = self.resolve_safe_path(rel_path, allow_missing=True)
        if target.exists():
            try:
                if target.read_bytes() == raw_bytes:
                    return self.to_rel_path(target)
            except OSError:
                pass
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            rel_path = f"Adjuntos/{Path(safe_name).stem}_{stamp}{Path(safe_name).suffix}"
            target = self.resolve_safe_path(rel_path, allow_missing=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw_bytes)
        return self.to_rel_path(target)

    def extract_text_from_uploaded_file(self, filename: str, raw_bytes: bytes) -> str:
        """Extracts readable text from supported documents via MediaProcessor."""
        from modules.media import MediaProcessor

        extracted = MediaProcessor().process_file(filename, raw_bytes)
        return extracted.text
