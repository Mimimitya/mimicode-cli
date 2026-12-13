from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import CLIConfig, STATE_DIR
from .engine import GraphiteEngine, estimate_tokens

CONTEXT_PATH = STATE_DIR / "context.json"


class ContextStore:
    def __init__(self, engine: GraphiteEngine, path: Path = CONTEXT_PATH) -> None:
        self.engine = engine
        self.path = path
        self.data: Dict[str, Any] = self._default_data()
        self._lock = asyncio.Lock()
        self._load()

    def _default_data(self) -> Dict[str, Any]:
        return {
            "project_map": {},
            "decisions": [],
            "history": [],
            "last_compressed_at": None,
            "updated_at": time.time(),
        }

    def _load(self) -> None:
        if not self.path.exists():
            self._save()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.data = {
                "project_map": raw.get("project_map", {}),
                "decisions": raw.get("decisions", []),
                "history": raw.get("history", []),
                "last_compressed_at": raw.get("last_compressed_at"),
                "updated_at": raw.get("updated_at", time.time()),
            }
        except Exception:
            self.data = self._default_data()
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data["updated_at"] = time.time()
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")

    def get_serialized(self) -> str:
        return json.dumps(self.data, ensure_ascii=False, indent=2)

    def token_count(self) -> int:
        return estimate_tokens(self.get_serialized())

    def get_state_with_meta(self) -> Dict[str, Any]:
        return {**self.data, "estimated_tokens": self.token_count()}

    def update_file_description(self, rel_path: str, description: str) -> None:
        self.data["project_map"][rel_path] = description
        self._save()

    async def index_file_async(self, cfg: CLIConfig, rel_path: str, content: str) -> str:
        desc = await self.engine.describe_file(cfg, rel_path, content)
        self.update_file_description(rel_path, desc)
        return desc

    def append_task_record_zero_cost(
        self,
        user_request: str,
        comment: Optional[str],
        modified_files: List[Dict[str, str]],
    ) -> None:
        req_short = " ".join(user_request.strip().split())[:180]
        parts = [f"Запрос: {req_short}."]
        if modified_files:
            changes = "; ".join(f"{m.get('file', '?')}: {m.get('summary', 'изменен')}" for m in modified_files)
            parts.append(f"Изменения: {changes}.")
        elif comment:
            parts.append(f"Итог: {comment.strip()[:220]}.")
        self.data["history"].append(" ".join(parts))
        self._save()

    async def maybe_compress_background(self, cfg: CLIConfig) -> bool:
        if self.token_count() <= cfg.max_context_tokens or self._lock.locked():
            return False
        async with self._lock:
            if self.token_count() <= cfg.max_context_tokens:
                return False
            try:
                new_dec, new_hist = await self.engine.compress_context(
                    cfg, list(self.data.get("history", [])), list(self.data.get("decisions", []))
                )
            except Exception:
                return False
            self.data["decisions"] = new_dec
            self.data["history"] = new_hist
            self.data["last_compressed_at"] = time.time()
            self._save()
            return True

    def clear(self) -> None:
        self.data = self._default_data()
        self._save()
