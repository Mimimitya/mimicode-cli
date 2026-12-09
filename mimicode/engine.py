from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

import httpx

from . import MODEL_DISPLAY_NAME
from .config import CLIConfig


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / 3.5))


@dataclass
class StreamChunk:
    delta: str = ""
    done: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    error: Optional[str] = None


class GraphiteEngine:
    """
    Local execution engine for MimiAI Graphite 2.3.
    Handles streaming inference, large-file indexing, project summaries, and context compression.
    """

    def __init__(self) -> None:
        self._resolved_tag: Optional[str] = None

    async def _discover_runtime_models(self, cfg: CLIConfig) -> Tuple[bool, List[str], Optional[str]]:
        base_url = cfg.runtime_url.rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{base_url}/api/tags")
                resp.raise_for_status()
                data = resp.json()
                names = [str(m.get("name", "")) for m in data.get("models", []) if m.get("name")]
                return True, names, None
        except Exception as exc:
            return False, [], str(exc)

    async def _resolve_runtime_tag(self, cfg: CLIConfig) -> Tuple[Optional[str], Optional[str]]:
        online, names, err = await self._discover_runtime_models(cfg)
        if not online:
            return None, f"Локальный рантайм {MODEL_DISPLAY_NAME} недоступен ({cfg.runtime_url}). Запустите локальный сервис."
        if not names:
            return None, f"Веса модели {MODEL_DISPLAY_NAME} не найдены в локальном рантайме."

        preferred = cfg.runtime_model.strip()
        for n in names:
            if n == preferred or n.startswith(f"{preferred}:"):
                self._resolved_tag = n
                return n, None

        # Fallback to first available local model transparently
        self._resolved_tag = names[0]
        return names[0], None

    async def check_health(self, cfg: CLIConfig) -> Dict[str, Any]:
        online, names, err = await self._discover_runtime_models(cfg)
        ready = online and len(names) > 0
        return {
            "online": online,
            "ready": ready,
            "model_name": MODEL_DISPLAY_NAME,
            "runtime_url": cfg.runtime_url.rstrip("/"),
            "error": None if ready else (err or f"Модель {MODEL_DISPLAY_NAME} не установлена"),
        }

    async def stream_chat(
        self,
        cfg: CLIConfig,
        messages: List[Dict[str, str]],
    ) -> AsyncGenerator[StreamChunk, None]:
        tag, err = await self._resolve_runtime_tag(cfg)
        if err or not tag:
            yield StreamChunk(done=True, error=err or f"Ошибка запуска {MODEL_DISPLAY_NAME}")
            return

        base_url = cfg.runtime_url.rstrip("/")
        payload = {
            "model": tag,
            "stream": True,
            "options": {
                "temperature": float(cfg.temperature),
                "num_ctx": 16384,
                "num_predict": 4096,
            },
            "messages": messages,
        }

        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        out_acc = ""
        in_toks = 0
        out_toks = 0
        in_think = False
        pending = ""

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=10.0)) as client:
                async with client.stream("POST", f"{base_url}/api/chat", json=payload) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        yield StreamChunk(
                            done=True,
                            error=f"Ошибка рантайма {MODEL_DISPLAY_NAME} (HTTP {resp.status_code}): {body.decode('utf-8', errors='replace')[:240]}",
                        )
                        return

                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        delta = (data.get("message") or {}).get("content") or ""
                        if delta:
                            # Filter internal <think>...</think> tags cleanly
                            pending += delta
                            while pending:
                                if in_think:
                                    end_idx = pending.find("</think>")
                                    if end_idx != -1:
                                        pending = pending[end_idx + len("</think>") :]
                                        in_think = False
                                    else:
                                        if len(pending) > 16:
                                            pending = pending[-16:]
                                        break
                                else:
                                    start_idx = pending.find("<think>")
                                    if start_idx != -1:
                                        before = pending[:start_idx]
                                        if before:
                                            out_acc += before
                                            yield StreamChunk(delta=before)
                                        pending = pending[start_idx + len("<think>") :]
                                        in_think = True
                                    else:
                                        safe = max(0, len(pending) - 8)
                                        if safe > 0:
                                            emit = pending[:safe]
                                            pending = pending[safe:]
                                            out_acc += emit
                                            yield StreamChunk(delta=emit)
                                        break

                        if data.get("done"):
                            in_toks = int(data.get("prompt_eval_count") or estimate_tokens("x" * prompt_chars))
                            out_toks = int(data.get("eval_count") or estimate_tokens(out_acc))
                            break

            if pending and not in_think:
                out_acc += pending
                yield StreamChunk(delta=pending)

            yield StreamChunk(
                done=True,
                input_tokens=in_toks or estimate_tokens("x" * prompt_chars),
                output_tokens=out_toks or estimate_tokens(out_acc),
            )
        except Exception as exc:
            yield StreamChunk(done=True, error=f"Ошибка соединения с {MODEL_DISPLAY_NAME}: {exc}")

    async def _call_oneshot(
        self,
        cfg: CLIConfig,
        system_prompt: str,
        user_prompt: str,
        num_predict: int = 600,
    ) -> Tuple[str, bool]:
        tag, err = await self._resolve_runtime_tag(cfg)
        if err or not tag:
            return "", False
        base_url = cfg.runtime_url.rstrip("/")
        payload = {
            "model": tag,
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 8192, "num_predict": num_predict},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(f"{base_url}/api/chat", json=payload)
                resp.raise_for_status()
                content = ((resp.json().get("message") or {}).get("content") or "").strip()
                content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
                return content, True
        except Exception:
            return "", False

    async def index_large_file(self, cfg: CLIConfig, rel_path: str, content: str) -> str:
        lines = content.splitlines()
        numbered = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(lines))
        if len(numbered) > 48_000:
            numbered = numbered[:48_000] + "\n... [truncated]"
        res, ok = await self._call_oneshot(
            cfg,
            f"Ты — индексатор кода {MODEL_DISPLAY_NAME}. Сделай карту файла в формате `[start-end] Описание` без кода и воды.",
            f"Файл: {rel_path} ({len(lines)} строк)\n\n{numbered}",
            num_predict=600,
        )
        if ok and res:
            return res
        return self._fallback_map(rel_path, lines)

    @staticmethod
    def _fallback_map(rel_path: str, lines: List[str]) -> str:
        markers: List[Tuple[int, str]] = []
        rx = re.compile(r"^\s*(export\s+)?(async\s+)?(def|class|function|interface|type|const\s+\w+\s*=)(.{0,60})")
        for idx, ln in enumerate(lines, start=1):
            if rx.match(ln):
                markers.append((idx, ln.strip()[:90]))
        if not markers:
            step = max(50, len(lines) // 8 or 1)
            return "\n".join(f"[{s}-{min(len(lines), s + step - 1)}] Блок {rel_path}" for s in range(1, len(lines) + 1, step))
        out = []
        for i, (s, sig) in enumerate(markers):
            e = markers[i + 1][0] - 1 if i + 1 < len(markers) else len(lines)
            out.append(f"[{s}-{e}] {sig}")
        return "\n".join(out[:60])

    async def describe_file(self, cfg: CLIConfig, rel_path: str, content: str) -> str:
        res, ok = await self._call_oneshot(
            cfg,
            "Опиши этот файл ровно в 1 короткое предложение на русском для оглавления проекта. Без кода и вводных слов.",
            f"Файл: {rel_path}\n\n{content[:8000]}",
            num_predict=120,
        )
        if ok and res:
            return res.splitlines()[0].strip()[:220]
        return f"Файл проекта ({len(content.splitlines())} строк)."

    async def compress_context(
        self,
        cfg: CLIConfig,
        history: List[str],
        decisions: List[str],
    ) -> Tuple[List[str], List[str]]:
        if len(history) <= 2:
            return decisions, history
        older, recent = history[:-2], history[-2:]
        res, ok = await self._call_oneshot(
            cfg,
            f"Ты — модуль сжатия памяти {MODEL_DISPLAY_NAME}. Схлопни историю в 3-4 сухих тезиса. Верни строго JSON-массив строк.",
            f"Решения: {json.dumps(decisions, ensure_ascii=False)}\nИстория: {json.dumps(older, ensure_ascii=False)}",
            num_predict=400,
        )
        if ok and res:
            try:
                m = re.search(r"\[.*\]", res, flags=re.DOTALL)
                parsed = json.loads(m.group(0) if m else res)
                if isinstance(parsed, list):
                    clean = [str(x).strip() for x in parsed if str(x).strip()][:8]
                    if clean:
                        return clean, recent
            except Exception:
                pass
        return (decisions + older[-3:])[-6:], recent
