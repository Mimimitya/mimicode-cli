from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


def generate_nonce() -> str:
    return f"@@CMD_{secrets.token_hex(3).upper()}@@"


@dataclass
class ParsedCommand:
    type: str
    payload: Dict[str, Any] = field(default_factory=dict)
    place: Optional[str] = None
    replacement: Optional[str] = None
    content: Optional[str] = None
    raw: str = ""


class StreamingProtocolParser:
    def __init__(self, nonce: str) -> None:
        self.nonce = nonce
        self.buffer = ""
        self.plan_text = ""
        self._plan_emitted_len = 0
        self._plan_closed = False
        self._parsed_block_count = 0

    def feed(self, chunk: str) -> List[Dict[str, Any]]:
        self.buffer += chunk
        events: List[Dict[str, Any]] = []

        if not self._plan_closed:
            start_idx = self.buffer.find("<plan>")
            if start_idx != -1:
                body_start = start_idx + len("<plan>")
                end_idx = self.buffer.find("</plan>", body_start)
                if end_idx != -1:
                    full_plan = self.buffer[body_start:end_idx]
                    delta = full_plan[self._plan_emitted_len:]
                    if delta:
                        events.append({"event": "plan_delta", "text": delta})
                    self.plan_text = full_plan.strip()
                    self._plan_emitted_len = len(full_plan)
                    self._plan_closed = True
                    events.append({"event": "plan_done", "plan": self.plan_text})
                else:
                    partial = self.buffer[body_start:]
                    safe_len = max(0, len(partial) - 7)
                    if safe_len > self._plan_emitted_len:
                        delta = partial[self._plan_emitted_len:safe_len]
                        self._plan_emitted_len = safe_len
                        events.append({"event": "plan_delta", "text": delta})

        parts = self.buffer.split(self.nonce)
        completed_count = max(0, len(parts) - 2)
        while self._parsed_block_count < completed_count:
            block_raw = parts[self._parsed_block_count + 1]
            self._parsed_block_count += 1
            cmd = self._parse_command_block(block_raw)
            if cmd:
                events.append({"event": "command", "command": cmd})

        return events

    def finalize(self) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        if not self._plan_closed:
            start_idx = self.buffer.find("<plan>")
            if start_idx != -1:
                body = self.buffer[start_idx + len("<plan>"):]
                end_idx = body.find("</plan>")
                if end_idx != -1:
                    body = body[:end_idx]
                self.plan_text = body.strip()
                self._plan_closed = True
                events.append({"event": "plan_done", "plan": self.plan_text})

        parts = self.buffer.split(self.nonce)
        total_blocks = max(0, len(parts) - 1)
        while self._parsed_block_count < total_blocks:
            block_raw = parts[self._parsed_block_count + 1]
            self._parsed_block_count += 1
            cmd = self._parse_command_block(block_raw)
            if cmd:
                events.append({"event": "command", "command": cmd})

        # Resilient fallback for compact local models:
        # 1) Model wrote literal "[CURRENT_NONCE]" or bare JSON command blocks
        if total_blocks == 0:
            cleaned = re.sub(r"<plan>.*?</plan>", "", self.buffer, flags=re.DOTALL).strip()
            if "[CURRENT_NONCE]" in cleaned:
                for blk in cleaned.split("[CURRENT_NONCE]")[1:]:
                    cmd = self._parse_command_block(blk)
                    if cmd:
                        events.append({"event": "command", "command": cmd})
            elif re.search(r'^\s*\{"type"\s*:', cleaned, flags=re.MULTILINE):
                chunks = re.split(r'(?=^\s*\{"type"\s*:)', cleaned, flags=re.MULTILINE)
                for blk in chunks:
                    cmd = self._parse_command_block(blk)
                    if cmd:
                        events.append({"event": "command", "command": cmd})
            elif cleaned:
                events.append(
                    {
                        "event": "command",
                        "command": ParsedCommand(
                            type="final",
                            payload={
                                "type": "final",
                                "continue_editing": False,
                                "comment": "Ответ модели.",
                                "answer": cleaned,
                                "modified_files": [],
                                "_synthetic": True,
                            },
                            raw=cleaned,
                        ),
                    }
                )
        return events

    def _parse_command_block(self, raw_block: str) -> Optional[ParsedCommand]:
        text = raw_block.strip()
        if not text:
            return None
        lines = text.splitlines()
        json_idx = next((i for i, ln in enumerate(lines) if ln.strip().startswith("{")), -1)
        if json_idx == -1:
            return None
        payload, remainder = self._extract_leading_json("\n".join(lines[json_idx:]))
        if not isinstance(payload, dict):
            return None
        cmd_type = str(payload.get("type", "")).strip()
        if not cmd_type:
            return None

        cmd = ParsedCommand(type=cmd_type, payload=payload, raw=text)
        if cmd_type == "add_change":
            m = re.search(r"<<<PLACE>>>\r?\n?(.*?)\r?\n?<<<WITH>>>\r?\n?(.*?)(?:\r?\n?<<<END>>>|$)", remainder, flags=re.DOTALL)
            if m:
                cmd.place = m.group(1)
                cmd.replacement = m.group(2).rstrip()
        elif cmd_type == "create_file":
            m = re.search(r"<<<CONTENT>>>\r?\n?(.*?)(?:\r?\n?<<<END>>>|$)", remainder, flags=re.DOTALL)
            if m:
                raw_c = m.group(1)
                fence = re.match(r"^```[a-zA-Z0-9_-]*\r?\n(.*?)\r?\n```\s*$", raw_c.strip(), flags=re.DOTALL)
                cmd.content = fence.group(1) if fence else raw_c
        return cmd

    @staticmethod
    def _extract_leading_json(text: str) -> tuple[Optional[Dict[str, Any]], str]:
        decoder = json.JSONDecoder()
        try:
            obj, end_idx = decoder.raw_decode(text.lstrip())
            leading_ws = len(text) - len(text.lstrip())
            return obj, text[leading_ws + end_idx:]
        except json.JSONDecodeError:
            first_line = text.splitlines()[0].strip()
            try:
                return json.loads(first_line), "\n".join(text.splitlines()[1:])
            except Exception:
                return None, text
