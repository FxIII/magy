from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .models import AiAnalysis, TrackedEntry, TrackStatus, Workspace

DEFAULT_STATE_PATH = Path.home() / ".config" / "agy-track" / "state.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "workspace"


class StateStore:
    """Manages persistent user decisions (kept/ignored/done, notes, workspaces)."""

    def __init__(self, path: Path = DEFAULT_STATE_PATH) -> None:
        self.path = path
        self.workspaces: list[Workspace] = [Workspace(id="default", name="Default")]
        self.entries: dict[str, TrackedEntry] = {}
        self.ai_cache: dict[str, AiAnalysis] = {}
        self._undo_stack: list[
            tuple[str, list[Workspace], dict[str, TrackedEntry], dict[str, AiAnalysis]]
        ] = []
        self.load()

    def _push_undo(self, label: str) -> None:
        self._undo_stack.append(
            (
                label,
                copy.deepcopy(self.workspaces),
                copy.deepcopy(self.entries),
                copy.deepcopy(self.ai_cache),
            )
        )
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)

    def undo(self) -> str | None:
        if not self._undo_stack:
            return None
        label, workspaces, entries, ai_cache = self._undo_stack.pop()
        self.workspaces = workspaces
        self.entries = entries
        self.ai_cache = ai_cache
        self.save()
        return label

    def load(self) -> None:
        if not self.path.exists():
            self._ensure_default_workspace()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._ensure_default_workspace()
            return

        ws_list = raw.get("workspaces", [])
        self.workspaces = [
            Workspace(id=str(w["id"]), name=str(w["name"]))
            for w in ws_list
            if isinstance(w, dict) and "id" in w and "name" in w
        ]
        self._ensure_default_workspace()

        self.entries = {}
        for cid, data in raw.get("entries", {}).items():
            if not isinstance(data, dict):
                continue
            status = data.get("status")
            if status not in ("kept", "ignored", "done"):
                continue
            self.entries[str(cid)] = TrackedEntry(
                status=status,
                workspace_id=str(data.get("workspace_id") or "default"),
                note=str(data.get("note") or ""),
                custom_title=str(data.get("custom_title") or ""),
                custom_cwd=str(data.get("custom_cwd") or ""),
                updated_at=str(data.get("updated_at") or ""),
            )

        self.ai_cache = {}
        for cid, data in raw.get("ai_cache", {}).items():
            if not isinstance(data, dict):
                continue
            self.ai_cache[str(cid)] = AiAnalysis(
                title=str(data.get("title") or ""),
                goal=str(data.get("goal") or ""),
                status=str(data.get("status") or ""),
                next_step=str(data.get("next_step") or ""),
                suggested_status=str(data.get("suggested_status") or ""),
                model=str(data.get("model") or ""),
                analyzed_step_count=int(data.get("analyzed_step_count") or 0),
                analyzed_at=str(data.get("analyzed_at") or ""),
            )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "workspaces": [asdict(w) for w in self.workspaces],
            "entries": {cid: asdict(e) for cid, e in self.entries.items()},
            "ai_cache": {cid: asdict(a) for cid, a in self.ai_cache.items()},
        }
        tmp_path = self.path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, self.path)

    def _ensure_default_workspace(self) -> None:
        if not any(w.id == "default" for w in self.workspaces):
            self.workspaces.insert(0, Workspace(id="default", name="Default"))

    def get_workspace(self, workspace_id: str) -> Workspace | None:
        for w in self.workspaces:
            if w.id == workspace_id:
                return w
        return None

    def workspace_by_index(self, index: int) -> Workspace | None:
        if 0 <= index < len(self.workspaces):
            return self.workspaces[index]
        return None

    def workspace_index(self, workspace_id: str) -> int | None:
        for idx, w in enumerate(self.workspaces):
            if w.id == workspace_id:
                return idx
        return None

    def workspace_name(self, workspace_id: str) -> str:
        ws = self.get_workspace(workspace_id)
        return ws.name if ws else "Default"

    def create_workspace(self, name: str) -> Workspace:
        clean = name.strip()
        if not clean:
            raise ValueError("Il nome del workspace non può essere vuoto")
        base_id = _slugify(clean)
        ws_id = base_id
        counter = 2
        existing = {w.id for w in self.workspaces}
        while ws_id in existing:
            ws_id = f"{base_id}-{counter}"
            counter += 1
        ws = Workspace(id=ws_id, name=clean)
        self._push_undo(f"crea workspace '{clean}'")
        self.workspaces.append(ws)
        self.save()
        return ws

    def rename_workspace(self, workspace_id: str, new_name: str) -> bool:
        clean = new_name.strip()
        if not clean:
            return False
        ws = self.get_workspace(workspace_id)
        if ws is None:
            return False
        self._push_undo(f"rinomina workspace '{ws.name}'")
        ws.name = clean
        self.save()
        return True

    def delete_workspace(self, workspace_id: str) -> bool:
        if workspace_id == "default":
            return False
        ws = self.get_workspace(workspace_id)
        if ws is None:
            return False
        self._push_undo(f"elimina workspace '{ws.name}'")
        self.workspaces = [w for w in self.workspaces if w.id != workspace_id]
        # Reassign orphaned kept conversations to default
        for entry in self.entries.values():
            if entry.workspace_id == workspace_id:
                entry.workspace_id = "default"
                entry.updated_at = _now_iso()
        self.save()
        return True

    def set_status(
        self,
        conversation_id: str,
        status: TrackStatus,
        workspace_id: str | None = None,
    ) -> TrackedEntry:
        self._push_undo(f"stato -> {status}")
        existing = self.entries.get(conversation_id)
        target_ws = workspace_id or (existing.workspace_id if existing else "default")
        if self.get_workspace(target_ws) is None:
            target_ws = "default"
        entry = TrackedEntry(
            status=status,
            workspace_id=target_ws,
            note=existing.note if existing else "",
            custom_title=existing.custom_title if existing else "",
            custom_cwd=existing.custom_cwd if existing else "",
            updated_at=_now_iso(),
        )
        self.entries[conversation_id] = entry
        self.save()
        return entry

    def set_title(self, conversation_id: str, title: str) -> None:
        clean = title.strip()
        existing = self.entries.get(conversation_id)
        if existing is None:
            if not clean:
                return
            self._push_undo("rinomina sessione")
            self.entries[conversation_id] = TrackedEntry(
                status="kept",
                workspace_id="default",
                custom_title=clean,
                updated_at=_now_iso(),
            )
        else:
            self._push_undo("rinomina sessione")
            existing.custom_title = clean
            existing.updated_at = _now_iso()
        self.save()

    def set_note(self, conversation_id: str, note: str) -> None:
        self._push_undo("modifica nota")
        existing = self.entries.get(conversation_id)
        if existing is None:
            # Adding a note implicitly keeps the conversation in default workspace
            existing = TrackedEntry(
                status="kept",
                workspace_id="default",
                note=note.strip(),
                updated_at=_now_iso(),
            )
            self.entries[conversation_id] = existing
        else:
            existing.note = note.strip()
            existing.updated_at = _now_iso()
        self.save()

    def untrack(self, conversation_id: str) -> None:
        if conversation_id in self.entries:
            self._push_undo("rimuovi stato")
            del self.entries[conversation_id]
            self.save()

    def kept_ids_for_workspace(self, workspace_id: str) -> list[str]:
        return [
            cid
            for cid, entry in self.entries.items()
            if entry.status == "kept" and entry.workspace_id == workspace_id
        ]

    def get_ai_analysis(self, conversation_id: str) -> AiAnalysis | None:
        return self.ai_cache.get(conversation_id)

    def set_ai_analysis(self, conversation_id: str, analysis: AiAnalysis) -> None:
        self.ai_cache[conversation_id] = analysis
        self.save()

    def clear_ai_analysis(self, conversation_id: str) -> bool:
        if conversation_id not in self.ai_cache:
            return False
        self._push_undo("rimuovi analisi AI")
        del self.ai_cache[conversation_id]
        self.save()
        return True
