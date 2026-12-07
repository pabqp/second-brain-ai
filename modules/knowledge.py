"""Knowledge Explorer, Note CRUD, Inbox, and Draft Approval module."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.permissions import PermissionLevel, PermissionManager
from memory.connections import ConnectionEngine
from memory.database import Database
from memory.indexer import VaultIndexer
from memory.vault_manager import VaultManager


class KnowledgeModule:
    """Provides safe read/write/browse/approve workflows over the Obsidian vault."""

    def __init__(
        self,
        *,
        db: Database,
        vault: VaultManager,
        indexer: VaultIndexer,
        connections: ConnectionEngine,
        permissions: PermissionManager,
    ) -> None:
        self.db = db
        self.vault = vault
        self.indexer = indexer
        self.connections = connections
        self.permissions = permissions

    def list_notes(
        self,
        *,
        folder: str = "",
        category: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            clauses = []
            params: list[Any] = []
            if folder:
                clauses.append("LOWER(folder) LIKE ?")
                params.append(f"{folder.strip().strip('/').lower()}%")
            if category:
                clauses.append("LOWER(category) = ?")
                params.append(category.strip().lower())
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(limit)
            rows = conn.execute(
                f"""
                SELECT n.id, n.path, n.stem, n.title, n.folder, n.category, n.note_type,
                       n.status, n.word_count, n.excerpt, n.updated_at,
                       (SELECT COUNT(*) FROM links l WHERE l.target_path = n.path) AS backlinks
                FROM notes n
                {where}
                ORDER BY n.updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()

            note_ids = [int(r["id"]) for r in rows]
            tags_map: dict[int, list[str]] = {nid: [] for nid in note_ids}
            if note_ids:
                ph = ",".join("?" for _ in note_ids)
                for tr in conn.execute(
                    f"SELECT note_id, tag FROM tags WHERE note_id IN ({ph})",
                    tuple(note_ids),
                ).fetchall():
                    tags_map.setdefault(int(tr["note_id"]), []).append(str(tr["tag"]))

            results = []
            for r in rows:
                item = dict(r)
                item["tags"] = tags_map.get(int(r["id"]), [])
                item["wikilink"] = f"[[{r['stem']}]]"
                results.append(item)
            return results

    def get_folder_tree(self) -> list[dict[str, Any]]:
        if not self.vault.is_configured():
            return []
        folders = self.vault.list_folders()
        with self.db.connection() as conn:
            counts = conn.execute(
                "SELECT folder, COUNT(*) AS cnt FROM notes GROUP BY folder"
            ).fetchall()
        count_map = {str(r["folder"]): int(r["cnt"]) for r in counts}
        tree = [{"folder": "(raíz)", "path": "", "count": count_map.get("", 0)}]
        for f in folders:
            tree.append({"folder": f, "path": f, "count": count_map.get(f, 0)})
        return tree

    def read_note_detail(self, rel_path: str) -> dict[str, Any]:
        parsed = self.vault.parse_note(rel_path)
        with self.db.connection() as conn:
            backlinks = conn.execute(
                """
                SELECT DISTINCT l.source_path AS path, n.title, n.stem, l.context_snippet
                FROM links l
                JOIN notes n ON n.id = l.source_note_id
                WHERE l.target_path = ?
                """,
                (parsed.rel_path,),
            ).fetchall()
            outgoing = conn.execute(
                """
                SELECT l.target_name, l.target_path, l.alias
                FROM links l
                JOIN notes n ON n.id = l.source_note_id
                WHERE n.path = ?
                """,
                (parsed.rel_path,),
            ).fetchall()

        related = self.connections.find_related_notes(parsed.rel_path, limit=6)
        return {
            "path": parsed.rel_path,
            "stem": parsed.stem,
            "title": parsed.title,
            "wikilink": f"[[{parsed.stem}]]",
            "folder": parsed.folder,
            "category": parsed.category,
            "note_type": parsed.note_type,
            "status": parsed.status,
            "frontmatter": parsed.frontmatter,
            "body": parsed.body,
            "raw_content": parsed.raw_content,
            "tags": [t for t, _ in parsed.tags],
            "tasks": parsed.tasks,
            "headings": parsed.headings,
            "word_count": parsed.word_count,
            "updated_at": parsed.updated_at,
            "backlinks": [dict(b) for b in backlinks],
            "outgoing_links": [dict(o) for o in outgoing],
            "related_notes": related,
        }

    def save_note(self, rel_path: str, content: str, *, overwrite: bool = False) -> dict[str, Any]:
        written_path, backup_path = self.vault.write_note(
            rel_path,
            content,
            overwrite=overwrite,
            create_backup=True,
        )
        self.indexer.index_single_file(written_path)
        self.db.log_audit(
            action="save_note_ui",
            level=int(PermissionLevel.WRITE),
            target_path=written_path,
            backup_path=backup_path,
            approved_by="user_ui",
        )
        return {"ok": True, "path": written_path, "backup_path": backup_path}

    def delete_note(self, rel_path: str, *, delete_asset: bool = False) -> dict[str, Any]:
        asset_deleted = ""
        if delete_asset:
            try:
                parsed = self.vault.parse_note(rel_path)
                asset_rel = str(parsed.frontmatter.get("asset") or "").strip()
                if asset_rel and self.vault.resolve_safe_path(asset_rel, allow_missing=True).is_file():
                    self.vault.delete_note(asset_rel)
                    asset_deleted = asset_rel
            except Exception:
                pass

        backup_path = self.vault.delete_note(rel_path)
        self.indexer.remove_single_file(rel_path)
        with self.db.connection(write=True) as conn:
            conn.execute("DELETE FROM ai_relations WHERE source_path = ? OR target_path = ?", (rel_path, rel_path))
            conn.execute("DELETE FROM suggestions WHERE source_path = ? OR target_path = ?", (rel_path, rel_path))
        self.db.log_audit(
            action="delete_note_ui",
            level=int(PermissionLevel.DESTRUCTIVE),
            target_path=rel_path,
            backup_path=backup_path,
            approved_by="user_ui",
            details={"asset_deleted": asset_deleted},
        )
        return {"ok": True, "deleted_path": rel_path, "asset_deleted": asset_deleted, "backup_path": backup_path}

    def list_inbox_and_drafts(self) -> dict[str, Any]:
        inbox = self.list_notes(folder="00_INBOX", limit=100) + self.list_notes(folder="Borradores", limit=100)
        drafts = self.list_notes(folder="90_AI/Drafts", limit=100)
        return {"inbox": inbox, "drafts": drafts}

    def approve_draft(self, draft_path: str, target_folder: str = "Notas/Conceptos") -> dict[str, Any]:
        """Promotes a reviewed draft to its target folder with status: processed."""
        parsed = self.vault.parse_note(draft_path)
        fm = dict(parsed.frontmatter)
        fm["status"] = "processed"
        updated_content = self.vault.render_markdown(fm, parsed.body)
        self.vault.write_note(parsed.rel_path, updated_content, overwrite=True, create_backup=True)

        clean_folder = target_folder.replace("\\", "/").strip().strip("/") or "Notas/Conceptos"
        filename = Path(parsed.rel_path).name
        dest_rel = f"{clean_folder}/{filename}"
        if dest_rel != parsed.rel_path:
            moved_path, backup_path = self.vault.move_note(parsed.rel_path, dest_rel, overwrite=False)
            self.indexer.remove_single_file(parsed.rel_path)
            self.indexer.index_single_file(moved_path)
        else:
            moved_path = parsed.rel_path
            backup_path = ""
            self.indexer.index_single_file(moved_path)

        self.db.log_audit(
            action="approve_draft",
            level=int(PermissionLevel.WRITE),
            target_path=moved_path,
            backup_path=backup_path,
            approved_by="user_ui",
            details={"from": draft_path, "to": moved_path},
        )
        return {"ok": True, "from": draft_path, "to": moved_path, "backup_path": backup_path}

    def clean_and_organize_vault(self) -> dict[str, Any]:
        """Migrates legacy numbered folders into clean Spanish structure, removes residual files and empty dirs."""
        import re
        import unicodedata
        from memory.vault_manager import FORBIDDEN_TOP_DIRS

        if not self.vault.is_configured():
            return {"ok": False, "error": "Bóveda no configurada."}

        root = self.vault.vault_root
        moved_files: list[dict[str, str]] = []
        removed_residuals: list[str] = []
        removed_dirs: list[str] = []

        # 1. Remove residual tiny/empty stubs in 00_INBOX/Capturas or empty markdown files
        for md_file in list(self.vault.iter_note_files()):
            rel = self.vault.to_rel_path(md_file)
            size = md_file.stat().st_size
            if rel.startswith("00_INBOX/Capturas/") and size < 350:
                self.vault.delete_note(rel)
                removed_residuals.append(rel)

        # 2. Migrate legacy assets cleanly to Adjuntos/ without timestamp prefix
        asset_rename_map: dict[str, str] = {}
        legacy_asset_dir = root / "00_INBOX" / "Assets"
        if legacy_asset_dir.is_dir():
            for item in list(legacy_asset_dir.iterdir()):
                if not item.is_file():
                    continue
                old_rel = self.vault.to_rel_path(item)
                clean_name = unicodedata.normalize("NFC", re.sub(r"^\d{8}_\d{6}_", "", item.name))
                dest_rel = f"Adjuntos/{clean_name}"
                if self.vault.resolve_safe_path(dest_rel, allow_missing=True).exists():
                    dest_rel = f"Adjuntos/{item.name}"
                new_rel, _ = self.vault.move_note(old_rel, dest_rel, overwrite=False)
                asset_rename_map[item.name] = Path(new_rel).name
                asset_rename_map[old_rel] = new_rel
                moved_files.append({"from": old_rel, "to": new_rel})

        # 3. Migrate legacy folders to intuitive Spanish structure
        folder_migrations = [
            ("03_KNOWLEDGE/Sources", "Notas/Documentos"),
            ("03_KNOWLEDGE/Concepts", "Notas/Conceptos"),
            ("03_KNOWLEDGE/People", "Notas/Personas"),
            ("03_KNOWLEDGE/Tools", "Notas/Herramientas"),
            ("03_KNOWLEDGE/Methods", "Notas/Métodos"),
            ("01_PROJECTS", "Proyectos"),
            ("04_DAILY", "Diario"),
            ("05_MAPS", "Mapas"),
            ("06_ARCHIVE", "Archivo"),
            ("00_INBOX/Ideas", "Ideas"),
        ]
        for md_file in list(self.vault.iter_note_files()):
            rel = self.vault.to_rel_path(md_file)
            parsed = self.vault.parse_note(rel)
            fm = dict(parsed.frontmatter)
            body = parsed.body
            changed_content = False

            # Fix broken asset links & clean dead capture links
            old_asset = str(fm.get("asset") or "")
            if old_asset in asset_rename_map:
                new_asset_rel = asset_rename_map[old_asset]
                old_name = Path(old_asset).name
                new_name = Path(new_asset_rel).name
                fm["asset"] = new_asset_rel
                body = body.replace(f"![[{old_name}]]", f"![[{new_name}]]").replace(f"`{old_asset}`", f"`{new_asset_rel}`")
                changed_content = True

            if "recommended_folder" in fm:
                fm.pop("recommended_folder", None)
                changed_content = True

            src_wl = str(fm.get("source") or "")
            if src_wl.startswith("[[2026-") and not any(
                self.vault.to_rel_path(f).endswith(src_wl.strip("[]") + ".md") for f in self.vault.iter_note_files()
            ):
                fm.pop("source", None)
                body = re.sub(r"-\s*Captura\s+(?:completa|original):\s*\[\[2026-[^\]]+\]\]\r?\n?", "", body)
                body = body.replace("## Fuente original", "## Fuente")
                changed_content = True

            if changed_content:
                updated_md = self.vault.render_markdown(fm, body)
                self.vault.write_note(rel, updated_md, overwrite=True, create_backup=True)

            for old_prefix, new_prefix in folder_migrations:
                if rel.startswith(old_prefix + "/"):
                    dest_rel = new_prefix + rel[len(old_prefix):]
                    dest_abs = self.vault.resolve_safe_path(dest_rel, allow_missing=True)
                    if not dest_abs.exists():
                        new_rel, _ = self.vault.move_note(rel, dest_rel, overwrite=False)
                        moved_files.append({"from": rel, "to": new_rel})
                    elif old_prefix == "04_DAILY" and dest_abs.is_file():
                        # Remove redundant legacy daily duplicate when Diario/<date>.md already exists
                        self.vault.delete_note(rel)
                        removed_residuals.append(rel)
                    break

        cur_daily = self.db.get_setting("daily_template", {}) or {}
        if cur_daily.get("folder") == "04_DAILY":
            self.db.set_setting("daily_template", {"folder": "Diario", "template_path": "Plantillas/Daily Note.md"})

        # 4. Remove empty non-protected folders bottom-up
        all_dirs = sorted(
            (p for p in root.rglob("*") if p.is_dir()),
            key=lambda p: len(p.parts),
            reverse=True,
        )
        for d in all_dirs:
            rel_parts = d.relative_to(root).parts
            if any(part.lower() in FORBIDDEN_TOP_DIRS for part in rel_parts):
                continue
            try:
                if not any(d.iterdir()):
                    d.rmdir()
                    removed_dirs.append(d.relative_to(root).as_posix())
            except OSError:
                pass

        stats = self.indexer.rebuild_index().to_dict()
        return {
            "ok": True,
            "moved": moved_files,
            "removed_residuals": removed_residuals,
            "removed_empty_dirs": removed_dirs,
            "index_stats": stats,
        }
