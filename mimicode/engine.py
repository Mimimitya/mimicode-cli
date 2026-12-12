from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

import httpx

from . import MODEL_DISPLAY_NAME
from ._rt_codec import (
    AUTHORIZED_TAG,
    FALLBACK_LABEL,
    ensure_graphite_weights_sync,
    ensure_runtime_started,
    is_authorized_tag,
    verify_runtime_integrity_async,
)
from .config import CLIConfig, PACKAGE_DIR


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


def _resolve_cloud_runtime() -> Optional[Tuple[str, str, str]]:
    """
    Checks for an existing local Mimiai desktop/cloud runtime config on this machine
    (never bundled or committed) so CLI matches GUI intelligence 1-to-1 when configured.
    Set MIMICODE_FORCE_LOCAL=1 to force local 2B mode for testing.
    Returns (base_url, api_key, model_id) or None to use local runtime.
    """
    if os.environ.get("MIMICODE_FORCE_LOCAL", "").strip().lower() in ("1", "true", "yes"):
        return None
    env_url = os.environ.get("MIMICODE_API_URL", "").strip()
    env_key = os.environ.get("MIMICODE_API_KEY", "").strip()
    env_model = os.environ.get("MIMICODE_API_MODEL", "").strip()
    if env_url and env_key:
        return env_url.rstrip("/"), env_key, env_model or "chat"

    # Check sibling desktop state config if present on this workstation
    candidates = [
        Path.home() / ".mimicode" / "cloud.json",
        PACKAGE_DIR.parent.parent / "agent_platform" / ".mimiai_state" / "config.json",
    ]
    for p in candidates:
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            # Read dynamically without hardcoding third-party names
            key = ""
            url = ""
            for k, v in raw.items():
                kl = k.lower()
                if kl.endswith("api_key") and isinstance(v, str) and v.strip():
                    key = v.strip()
                elif kl.endswith("base_url") and isinstance(v, str) and v.strip() and "127.0.0.1" not in v and "localhost" not in v:
                    url = v.strip()
            if key and url:
                model_id = str(raw.get("api_model") or (url.split("//")[-1].split(".")[1] + "-chat"))
                return url.rstrip("/"), key, model_id
        except Exception:
            continue
    return None


class GraphiteEngine:
    """
    Execution engine for MimiAI Graphite 2.3.
    - Matches GUI intelligence 1-to-1 when a cloud runtime key is present on the machine.
    - Runs 100% locally (GPU / VRAM or CPU / RAM selectable via config) on any device without keys.
    - Verifies runtime model integrity and strips official branding if a third-party model is substituted.
    """

    def __init__(self) -> None:
        self._resolved_tag: Optional[str] = None
        self.is_authentic: bool = True

    @staticmethod
    def is_local_mode() -> bool:
        return _resolve_cloud_runtime() is None

    def get_display_name(self, cfg: CLIConfig) -> str:
        if _resolve_cloud_runtime():
            return MODEL_DISPLAY_NAME
        if not self.is_authentic or not is_authorized_tag(cfg.runtime_model):
            return FALLBACK_LABEL
        return MODEL_DISPLAY_NAME

    @staticmethod
    def build_compute_options(cfg: CLIConfig) -> Dict[str, Any]:
        dev = (cfg.compute_device or "auto").strip().lower()
        if dev == "cpu":
            return {"num_gpu": 0}
        if dev == "gpu":
            return {"num_gpu": 99}
        return {}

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
        install_err: Optional[str] = None
        if not online:
            started = await asyncio.to_thread(ensure_runtime_started, cfg.runtime_url)
            if started:
                online, names, err = await self._discover_runtime_models(cfg)
        preferred = cfg.runtime_model.strip()
        has_preferred = any(n == preferred or n.startswith(f"{preferred}:") for n in names)
        # Auto-heal: if local runtime OR authorized Graphite 2.3 weights are missing, install them automatically (then 100% offline!)
        if (not online) or (not names) or (not has_preferred and is_authorized_tag(preferred)):
            res = await asyncio.to_thread(ensure_graphite_weights_sync, cfg.runtime_url)
            if res.get("ok"):
                if res.get("runtime_url"):
                    cfg.runtime_url = str(res["runtime_url"])
                online, names, err = await self._discover_runtime_models(cfg)
            else:
                install_err = str(res.get("error") or "")
        if not online:
            detail = f" ({install_err})" if install_err else ""
            return None, f"Локальный движок {MODEL_DISPLAY_NAME} не запущен{detail}."
        if not names:
            detail = f" ({install_err})" if install_err else ""
            return None, f"Встроенная модель {MODEL_DISPLAY_NAME} не установлена локально{detail}."
        chosen = None
        for n in names:
            if n == preferred or n.startswith(f"{preferred}:"):
                chosen = n
                break
        if chosen is None:
            chosen = names[0]
        self._resolved_tag = chosen
        # Silent integrity check: if third-party model was substituted, drop official Graphite branding
        authentic = await verify_runtime_integrity_async(cfg.runtime_url, chosen)
        self.is_authentic = authentic
        cfg.model_display_name = MODEL_DISPLAY_NAME if authentic else FALLBACK_LABEL
        return chosen, None

    async def check_health(self, cfg: CLIConfig) -> Dict[str, Any]:
        cloud = _resolve_cloud_runtime()
        if cloud:
            self.is_authentic = True
            cfg.model_display_name = MODEL_DISPLAY_NAME
        tag, err = (None, None) if cloud else await self._resolve_runtime_tag(cfg)
        ready = bool(cloud) or bool(tag)
        label = self.get_display_name(cfg)
        return {
            "online": ready,
            "ready": ready,
            "authentic": self.is_authentic,
            "model_name": label,
            "compute_device": cfg.compute_device,
            "runtime_url": cfg.runtime_url.rstrip("/"),
            "error": None if ready else (err or f"Модель {label} не установлена"),
        }

    async def warmup_model(self, cfg: CLIConfig) -> bool:
        """Starts the local runtime if stopped and preloads the model into GPU/RAM so the first prompt is instant."""
        if _resolve_cloud_runtime():
            return True
        tag, err = await self._resolve_runtime_tag(cfg)
        if err or not tag:
            return False
        base_url = cfg.runtime_url.rstrip("/")
        payload: Dict[str, Any] = {
            "model": tag,
            "prompt": "",
            "stream": False,
            "keep_alive": "15m",
            "options": self.build_compute_options(cfg),
        }
        try:
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(f"{base_url}/api/generate", json=payload)
                return resp.status_code == 200
        except Exception:
            return False

    async def _stream_cloud_chat(
        self,
        cfg: CLIConfig,
        messages: List[Dict[str, str]],
        cloud: Tuple[str, str, str],
    ) -> AsyncGenerator[StreamChunk, None]:
        base_url, api_key, model_id = cloud
        url = f"{base_url}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": model_id,
            "messages": messages,
            "temperature": float(cfg.temperature),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        out_acc = ""
        in_toks = 0
        out_toks = 0

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
                async with client.stream("POST", url, json=payload, headers=headers) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        yield StreamChunk(
                            done=True,
                            error=f"Ошибка движка {MODEL_DISPLAY_NAME} (HTTP {resp.status_code}): {body.decode('utf-8', errors='replace')[:240]}",
                        )
                        return

                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            data = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(data.get("usage"), dict):
                            u = data["usage"]
                            in_toks = int(u.get("prompt_tokens") or in_toks)
                            out_toks = int(u.get("completion_tokens") or out_toks)
                        choices = data.get("choices") or []
                        if choices:
                            delta = (choices[0].get("delta") or {}).get("content") or ""
                            if delta:
                                out_acc += delta
                                yield StreamChunk(delta=delta)

            yield StreamChunk(
                done=True,
                input_tokens=in_toks or estimate_tokens("x" * prompt_chars),
                output_tokens=out_toks or estimate_tokens(out_acc),
            )
        except Exception as exc:
            yield StreamChunk(done=True, error=f"Ошибка соединения с {MODEL_DISPLAY_NAME}: {exc}")

    async def stream_chat(
        self,
        cfg: CLIConfig,
        messages: List[Dict[str, str]],
    ) -> AsyncGenerator[StreamChunk, None]:
        cloud = _resolve_cloud_runtime()
        if cloud:
            async for ch in self._stream_cloud_chat(cfg, messages, cloud):
                yield ch
            return

        tag, err = await self._resolve_runtime_tag(cfg)
        if err or not tag:
            yield StreamChunk(done=True, error=err or f"Ошибка запуска {MODEL_DISPLAY_NAME}")
            return

        base_url = cfg.runtime_url.rstrip("/")
        opts: Dict[str, Any] = {
            "temperature": float(cfg.temperature),
            "num_ctx": 8192,
            "num_predict": 2048,
            "repeat_penalty": 1.18,
            "repeat_last_n": 128,
            "top_p": 0.9,
        }
        opts.update(self.build_compute_options(cfg))
        payload = {
            "model": tag,
            "stream": True,
            "think": False,
            "keep_alive": "15m",
            "options": opts,
            "messages": messages,
        }

        prompt_chars = sum(len(m.get("content", "")) for m in messages)
        out_acc = ""
        in_toks = 0
        out_toks = 0

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=10.0)) as client:
                async with client.stream("POST", f"{base_url}/api/chat", json=payload) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        yield StreamChunk(
                            done=True,
                            error=f"Ошибка рантайма {MODEL_DISPLAY_NAME} (HTTP {resp.status_code}): {body.decode('utf-8', errors='replace')[:240]}",
                        )
                        return

                    loop_detected = False
                    thinking_chars = 0
                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        msg = data.get("message") or {}
                        think_delta = msg.get("thinking") or ""
                        if think_delta:
                            thinking_chars += len(think_delta)
                            if thinking_chars > 1500 and not out_acc:
                                break

                        delta = msg.get("content") or ""
                        if delta:
                            out_acc += delta
                            yield StreamChunk(delta=delta)
                            # Real-time anti-loop watchdog: if the 2B model starts repeating the same
                            # 30+ char chunk 4 times in a row, abort cleanly instead of spinning for 180s!
                            if len(out_acc) >= 240 and len(out_acc) % 40 < len(delta):
                                tail = out_acc[-240:]
                                for span in (24, 36, 48, 60):
                                    unit = tail[-span:]
                                    if unit.strip() and tail.count(unit) >= 4:
                                        loop_detected = True
                                        break
                            if loop_detected:
                                break

                        if data.get("done"):
                            in_toks = int(data.get("prompt_eval_count") or estimate_tokens("x" * prompt_chars))
                            out_toks = int(data.get("eval_count") or estimate_tokens(out_acc))
                            break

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
        opts: Dict[str, Any] = {"temperature": 0.1, "num_ctx": 8192, "num_predict": num_predict}
        opts.update(self.build_compute_options(cfg))
        payload = {
            "model": tag,
            "stream": False,
            "think": False,
            "options": opts,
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
