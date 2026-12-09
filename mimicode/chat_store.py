from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import STATE_DIR

CHATS_PATH = STATE_DIR / "chats.json"


@dataclass
class ChatSession:
    id: str
    workspace_path: str
    title: str = "Новый чат"
    messages: List[Dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


class ChatStore:
    """Persists CLI chat sessions so users can resume any recent conversation."""

    def __init__(self, path: Path = CHATS_PATH) -> None:
        self.path = path
        self.sessions: Dict[str, ChatSession] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for item in raw.get("sessions", []):
                sess = ChatSession(**item)
                self.sessions[sess.id] = sess
        except Exception:
            self.sessions = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ordered = sorted(self.sessions.values(), key=lambda s: s.updated_at, reverse=True)[:50]
        self.path.write_text(
            json.dumps({"sessions": [asdict(s) for s in ordered]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def create(self, workspace_path: str, title: str = "Новый чат") -> ChatSession:
        cid = f"chat_{uuid.uuid4().hex[:8]}"
        sess = ChatSession(id=cid, workspace_path=str(Path(workspace_path).resolve()), title=title)
        self.sessions[cid] = sess
        self._save()
        return sess

    def get(self, chat_id: str) -> Optional[ChatSession]:
        return self.sessions.get(chat_id)

    def delete(self, chat_id: str) -> bool:
        if chat_id in self.sessions:
            self.sessions.pop(chat_id, None)
            self._save()
            return True
        return False

    def list_recent(self) -> List[ChatSession]:
        return sorted(
            [s for s in self.sessions.values() if s.messages],
            key=lambda s: s.updated_at,
            reverse=True,
        )

    def append_message(self, chat_id: str, entry: Dict[str, Any]) -> None:
        sess = self.sessions.get(chat_id)
        if not sess:
            return
        sess.messages.append(entry)
        sess.updated_at = time.time()
        if sess.title == "Новый чат" and entry.get("role") == "user":
            raw = " ".join(str(entry.get("text", "")).strip().split())
            if raw:
                sess.title = raw[:48] + ("..." if len(raw) > 48 else "")
        self._save()

    def build_prior_history(self, chat_id: str, max_turns: int = 8) -> List[Dict[str, str]]:
        sess = self.sessions.get(chat_id)
        if not sess:
            return []
        turns: List[Dict[str, str]] = []
        for m in sess.messages[-max_turns * 2 :]:
            if m.get("role") == "user" and m.get("text"):
                turns.append({"role": "user", "content": str(m["text"])})
            elif m.get("role") == "assistant" and m.get("answer"):
                turns.append({"role": "assistant", "content": str(m["answer"])[:1500]})
        return turns
