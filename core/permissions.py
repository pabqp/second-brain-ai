"""Three-tier Permission & Security Manager for SECOND BRAIN AI."""

from __future__ import annotations

import difflib
import json
import uuid
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from config import SAFE_DRAFT_FOLDERS
from memory.database import Database, utc_now_iso
from memory.vault_manager import VaultManager, VaultSecurityError, normalize_rel_path


class PermissionLevel(IntEnum):
    READ = 1
    WRITE = 2
    DESTRUCTIVE = 3


@dataclass
class PermissionDecision:
    allowed: bool
    requires_confirmation: bool
    level: PermissionLevel
    reason: str
    preview_diff: str = ""


class PermissionManager:
    """Enforces path safety, .obsidian isolation, 3-level authorization, and audit logging."""

    def __init__(self, db: Database, vault: VaultManager) -> None:
        self.db = db
        self.vault = vault

    def evaluate(
        self,
        tool_name: str,
        args: dict[str, Any],
        level: PermissionLevel,
        *,
        user_approved: bool = False,
    ) -> PermissionDecision:
        """Evaluates whether an operation can run immediately or requires user confirmation."""
        if level == PermissionLevel.READ:
            return PermissionDecision(True, False, level, "Operación de lectura autorizada automáticamente.")

        # Validate any target path arguments immediately so security violations fail fast
        target_path = str(args.get("path") or args.get("source_path") or args.get("folder") or "").strip()
        if target_path:
            try:
                self.vault.resolve_safe_path(target_path, allow_missing=True)
            except VaultSecurityError as exc:
                return PermissionDecision(False, False, level, f"Bloqueado por seguridad: {exc}")

        if args.get("target_path"):
            try:
                self.vault.resolve_safe_path(str(args["target_path"]), allow_missing=True)
            except VaultSecurityError as exc:
                return PermissionDecision(False, False, level, f"Bloqueado por seguridad: {exc}")

        if user_approved:
            return PermissionDecision(True, False, level, "Autorizado explícitamente por el usuario.")

        prefs = self.db.get_setting("permissions", {}) or {}
        auto_drafts = bool(prefs.get("auto_allow_safe_drafts", True))
        confirm_overwrite = bool(prefs.get("require_confirm_overwrite", True))
        confirm_destructive = bool(prefs.get("require_confirm_destructive", True))

        if level == PermissionLevel.DESTRUCTIVE:
            if confirm_destructive:
                return PermissionDecision(
                    False,
                    True,
                    level,
                    f"La operación '{tool_name}' es destructiva o masiva y requiere confirmación explícita.",
                    preview_diff=self._build_preview(tool_name, args),
                )
            return PermissionDecision(True, False, level, "Permitido por configuración.")

        # Level 2: WRITE
        if tool_name in {"update_note"}:
            exists = self._note_exists(target_path)
            if exists and confirm_overwrite:
                return PermissionDecision(
                    False,
                    True,
                    level,
                    f"Modificar o sobrescribir la nota existente '{target_path}' requiere tu aprobación.",
                    preview_diff=self._build_preview(tool_name, args),
                )
            return PermissionDecision(True, False, level, "Escritura autorizada.")

        if tool_name in {"create_note", "generate_canvas", "create_daily_note", "create_folder"}:
            exists = self._note_exists(target_path) if target_path and tool_name != "create_folder" else False
            if exists and confirm_overwrite:
                return PermissionDecision(
                    False,
                    True,
                    level,
                    f"El archivo '{target_path}' ya existe. Se requiere confirmación antes de sobrescribirlo.",
                    preview_diff=self._build_preview(tool_name, args),
                )

            norm = normalize_rel_path(target_path)
            is_safe_draft = any(norm.startswith(prefix) for prefix in SAFE_DRAFT_FOLDERS)
            if tool_name == "create_daily_note" or (auto_drafts and is_safe_draft):
                return PermissionDecision(True, False, level, "Creación permitida en carpeta autorizada.")

            if tool_name == "create_folder":
                return PermissionDecision(True, False, level, "Creación de carpeta dentro de la bóveda autorizada.")

            return PermissionDecision(
                False,
                True,
                level,
                f"Crear una nota fuera de borradores/inbox ('{norm}') requiere tu confirmación.",
                preview_diff=self._build_preview(tool_name, args),
            )

        return PermissionDecision(
            False,
            True,
            level,
            f"La operación de escritura '{tool_name}' requiere aprobación.",
            preview_diff=self._build_preview(tool_name, args),
        )

    def _note_exists(self, rel_path: str) -> bool:
        if not rel_path or not self.vault.is_configured():
            return False
        try:
            norm = normalize_rel_path(rel_path)
            if not norm.lower().endswith((".md", ".markdown", ".canvas", ".txt")):
                norm = f"{norm}.md"
            return self.vault.resolve_safe_path(norm, allow_missing=True).exists()
        except Exception:
            return False

    def _build_preview(self, tool_name: str, args: dict[str, Any]) -> str:
        path = str(args.get("path") or args.get("source_path") or "").strip()
        if tool_name == "delete_note" and path:
            return f"ELIMINAR archivo: {path}\n(Se guardará copia de seguridad en backups/ antes de borrar)."
        if tool_name in {"update_note", "create_note"} and path:
            new_content = str(args.get("content") or args.get("append_content") or "")
            if self._note_exists(path):
                try:
                    old = self.vault.read_raw(path)
                    if args.get("mode") == "append" and args.get("append_content"):
                        new_full = old.rstrip() + "\n\n" + str(args["append_content"]) + "\n"
                    else:
                        new_full = new_content
                    diff = list(
                        difflib.unified_diff(
                            old.splitlines(),
                            new_full.splitlines(),
                            fromfile=f"actual/{path}",
                            tofile=f"propuesto/{path}",
                            lineterm="",
                        )
                    )
                    return "\n".join(diff[:80]) if diff else "(Sin cambios textuales)"
                except Exception:
                    pass
            return f"NUEVO archivo: {path}\n\n{new_content[:1200]}"
        return json.dumps(args, ensure_ascii=False, indent=2)[:1200]

    def create_pending_confirmation(
        self,
        *,
        conversation_id: str,
        tool_name: str,
        args: dict[str, Any],
        level: PermissionLevel,
        description: str,
        preview_diff: str,
    ) -> dict[str, Any]:
        conf_id = uuid.uuid4().hex[:14]
        now = utc_now_iso()
        with self.db.connection(write=True) as conn:
            conn.execute(
                """
                INSERT INTO pending_confirmations(
                    id, conversation_id, tool_name, args_json, level,
                    description, preview_diff, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    conf_id,
                    conversation_id,
                    tool_name,
                    json.dumps(args, ensure_ascii=False),
                    int(level),
                    description,
                    preview_diff,
                    now,
                ),
            )
        return {
            "id": conf_id,
            "conversation_id": conversation_id,
            "tool_name": tool_name,
            "args": args,
            "level": int(level),
            "description": description,
            "preview_diff": preview_diff,
            "status": "pending",
            "created_at": now,
        }

    def list_confirmations(self, status: str = "pending") -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_confirmations WHERE status = ? ORDER BY created_at DESC LIMIT 50",
                (status,),
            ).fetchall()
        items = []
        for r in rows:
            try:
                args = json.loads(r["args_json"])
            except Exception:
                args = {}
            items.append(
                {
                    "id": str(r["id"]),
                    "conversation_id": str(r["conversation_id"]),
                    "tool_name": str(r["tool_name"]),
                    "args": args,
                    "level": int(r["level"]),
                    "description": str(r["description"]),
                    "preview_diff": str(r["preview_diff"]),
                    "status": str(r["status"]),
                    "created_at": str(r["created_at"]),
                }
            )
        return items

    def get_confirmation(self, conf_id: str) -> dict[str, Any] | None:
        with self.db.connection() as conn:
            r = conn.execute("SELECT * FROM pending_confirmations WHERE id = ?", (conf_id,)).fetchone()
        if not r:
            return None
        return {
            "id": str(r["id"]),
            "conversation_id": str(r["conversation_id"]),
            "tool_name": str(r["tool_name"]),
            "args": json.loads(r["args_json"]),
            "level": int(r["level"]),
            "description": str(r["description"]),
            "preview_diff": str(r["preview_diff"]),
            "status": str(r["status"]),
            "created_at": str(r["created_at"]),
        }

    def mark_confirmation(self, conf_id: str, status: str, result: dict[str, Any] | None = None) -> None:
        with self.db.connection(write=True) as conn:
            conn.execute(
                """
                UPDATE pending_confirmations
                SET status = ?, result_json = ?, resolved_at = ?
                WHERE id = ?
                """,
                (status, json.dumps(result or {}, ensure_ascii=False), utc_now_iso(), conf_id),
            )
