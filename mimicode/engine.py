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
    INDIUM_TAG,
    display_name_for_tag,
    ensure_graphite_weights_sync,
    ensure_runtime_started,
    get_graphite_model_path,
    get_indium_model_paths,
    is_authorized_tag,
    is_engine_online,
    is_indium_installed_local,
    verify_gguf_authenticity,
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
    Set MIMICODE_FORCE_LOCAL=1 to force local built-in MimiAI Engine mode.
    """
    if os.environ.get("MIMICODE_FORCE_LOCAL", "").strip().lower() in ("1", "true", "yes"):
        return None
    env_url = os.environ.get("MIMICODE_API_URL", "").strip()
    env_key = os.environ.get("MIMICODE_API_KEY", "").strip()
    env_model = os.environ.get("MIMICODE_API_MODEL", "").strip()
    if env_url and env_key:
        return env_url.rstrip("/"), env_key, env_model or "chat"

    candidates = [
        Path.home() / ".mimicode" / "cloud.json",
        PACKAGE_DIR.parent.parent / "agent_platform" / ".mimiai_state" / "config.json",
    ]
    for p in candidates:
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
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
    - Runs 100% offline via built-in native MimiAI Engine (`mimiai-engine` + `mimiai-graphite-2.3.gguf`).
    - Supports GPU (VRAM) / CPU (RAM) compute selection via /config.
    - Verifies model authenticity and strips official branding if a third-party model is substituted.
    """

    def __init__(self) -> None:
        self._resolved_tag: Optional[str] = None
        self.is_authentic: bool = True

    def _effective_cloud_runtime(self, cfg: Optional[CLIConfig] = None) -> Optional[Tuple[str, str, str]]:
        """When user explicitly selects MimiAI Indium 2.5 (installed locally), ALWAYS run the real local 35B engine."""
        if cfg is not None and self.is_indium_active(cfg):
            return None
        return _resolve_cloud_runtime()

    def is_local_mode(self, cfg: Optional[CLIConfig] = None) -> bool:
        return self._effective_cloud_runtime(cfg) is None

    def get_display_name(self, cfg: CLIConfig) -> str:
        if self._effective_cloud_runtime(cfg):
            return display_name_for_tag(cfg.runtime_model) if is_authorized_tag(cfg.runtime_model) else MODEL_DISPLAY_NAME
        if not self.is_authentic or not is_authorized_tag(cfg.runtime_model):
            return FALLBACK_LABEL
        return display_name_for_tag(cfg.runtime_model)

    @staticmethod
    def is_indium_active(cfg: CLIConfig) -> bool:
        return (cfg.runtime_model or "").strip().lower().startswith(INDIUM_TAG) and is_indium_installed_local()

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
            async with httpx.AsyncClient(timeout=2.5) as client:
                resp = await client.get(f"{base_url}/v1/models")
                if resp.status_code == 200:
                    data = resp.json()
                    names = [str(m.get("id", "")) for m in (data.get("data") or []) if m.get("id")]
                    return True, names or [AUTHORIZED_TAG], None
        except Exception as exc:
            return False, [], str(exc)
        return False, [], "Engine offline"

    async def _resolve_runtime_tag(self, cfg: CLIConfig) -> Tuple[Optional[str], Optional[str]]:
        online, names, err = await self._discover_runtime_models(cfg)
        install_err: Optional[str] = None

        # 1. Try 100% offline start from local mimiai-engine + selected model (Graphite 2.3 or Indium 2.5)
        if not online:
            started = await asyncio.to_thread(ensure_runtime_started, cfg.runtime_url, cfg.compute_device, 35.0, cfg.runtime_model)
            if started:
                online, names, err = await self._discover_runtime_models(cfg)

        # 2. If not installed yet on a fresh laptop, install built-in Graphite engine & weights automatically once
        if not online:
            res = await asyncio.to_thread(ensure_graphite_weights_sync, cfg.runtime_url, None, cfg.compute_device)
            if res.get("ok"):
                if res.get("runtime_url"):
                    cfg.runtime_url = str(res["runtime_url"])
                online, names, err = await self._discover_runtime_models(cfg)
            else:
                install_err = str(res.get("error") or "")

        if not online:
            detail = f" ({install_err})" if install_err else ""
            return None, f"Встроенный движок {display_name_for_tag(cfg.runtime_model)} не запущен{detail}. Выполните /update."

        preferred = cfg.runtime_model.strip() or AUTHORIZED_TAG
        chosen = preferred if any(n == preferred for n in names) else (names[0] if names else AUTHORIZED_TAG)
        self._resolved_tag = chosen

        authentic = await verify_runtime_integrity_async(cfg.runtime_url, chosen)
        self.is_authentic = authentic
        cfg.model_display_name = display_name_for_tag(chosen) if authentic else FALLBACK_LABEL
        return chosen, None

    async def check_health(self, cfg: CLIConfig) -> Dict[str, Any]:
        cloud = self._effective_cloud_runtime(cfg)
        if cloud:
            self.is_authentic = True
            lbl = self.get_display_name(cfg)
            cfg.model_display_name = lbl
            return {
                "online": True,
                "ready": True,
                "authentic": True,
                "model_name": lbl,
                "compute_device": cfg.compute_device,
                "runtime_url": cfg.runtime_url.rstrip("/"),
                "error": None,
            }
        # Fast non-downloading health check first (100% offline)
        online = await asyncio.to_thread(ensure_runtime_started, cfg.runtime_url, cfg.compute_device, 35.0, cfg.runtime_model)
        if online:
            if self.is_indium_active(cfg):
                p1, _ = get_indium_model_paths()
                self.is_authentic = verify_gguf_authenticity(p1, expected_tag=INDIUM_TAG)
            else:
                self.is_authentic = verify_gguf_authenticity(get_graphite_model_path(), expected_tag=AUTHORIZED_TAG) and is_authorized_tag(cfg.runtime_model)
            cfg.model_display_name = display_name_for_tag(cfg.runtime_model) if self.is_authentic else FALLBACK_LABEL
        label = self.get_display_name(cfg)
        return {
            "online": online,
            "ready": online,
            "authentic": self.is_authentic,
            "model_name": label,
            "compute_device": cfg.compute_device,
            "runtime_url": cfg.runtime_url.rstrip("/"),
            "error": None if online else f"Встроенная модель {label} ещё не установлена (выполните /update)",
        }

    async def warmup_model(self, cfg: CLIConfig) -> bool:
        """Starts built-in mimiai-engine in background so active model is warm in GPU/RAM (100% offline once installed)."""
        if self._effective_cloud_runtime(cfg):
            return True
        return await asyncio.to_thread(ensure_runtime_started, cfg.runtime_url, cfg.compute_device, 35.0, cfg.runtime_model)

    async def _stream_sse_chat(
        self,
        url: str,
        payload: Dict[str, Any],
        headers: Dict[str, str],
        label: str,
        timeout_sec: float = 120.0,
        enable_loop_guard: bool = False,
    ) -> AsyncGenerator[StreamChunk, None]:
        messages = payload.get("messages") or []
        prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
        out_acc = ""
        in_toks = 0
        out_toks = 0

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=15.0)) as client:
                async with client.stream("POST", url, json=payload, headers=headers) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        yield StreamChunk(
                            done=True,
                            error=f"Ошибка движка {label} (HTTP {resp.status_code}): {body.decode('utf-8', errors='replace')[:240]}",
                        )
                        return

                    loop_detected = False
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
                            delta_obj = choices[0].get("delta") or {}
                            delta = delta_obj.get("content") or ""
                            if delta:
                                out_acc += delta
                                yield StreamChunk(delta=delta)
                                if enable_loop_guard and len(out_acc) >= 240 and len(out_acc) % 40 < len(delta):
                                    tail = out_acc[-240:]
                                    for span in (24, 36, 48, 60):
                                        unit = tail[-span:]
                                        if unit.strip() and tail.count(unit) >= 4:
                                            loop_detected = True
                                            break
                                if loop_detected:
                                    break

            yield StreamChunk(
                done=True,
                input_tokens=in_toks or estimate_tokens("x" * prompt_chars),
                output_tokens=out_toks or estimate_tokens(out_acc),
            )
        except Exception as exc:
            yield StreamChunk(done=True, error=f"Ошибка соединения с {label}: {exc}")

    async def stream_chat(
        self,
        cfg: CLIConfig,
        messages: List[Dict[str, str]],
    ) -> AsyncGenerator[StreamChunk, None]:
        cloud = self._effective_cloud_runtime(cfg)
        if cloud:
            base_url, api_key, model_id = cloud
            payload = {
                "model": model_id,
                "messages": messages,
                "temperature": float(cfg.temperature),
                "stream": True,
                "stream_options": {"include_usage": True},
            }
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            async for ch in self._stream_sse_chat(f"{base_url}/v1/chat/completions", payload, headers, MODEL_DISPLAY_NAME, timeout_sec=120.0):
                yield ch
            return

        tag, err = await self._resolve_runtime_tag(cfg)
        if err or not tag:
            yield StreamChunk(done=True, error=err or f"Ошибка запуска {MODEL_DISPLAY_NAME}")
            return

        base_url = cfg.runtime_url.rstrip("/")
        is_indium = self.is_indium_active(cfg) or (tag or "").lower().startswith(INDIUM_TAG)
        if is_indium:
            # Indium 2.5 coding/agentic profile: concise reasoning in reasoning_content (budget 384),
            # NO harsh presence_penalty (which breaks repeated syntax/JSON/HTML/markers), generous max_tokens.
            eff_temp = max(0.45, float(cfg.temperature))
            payload = {
                "model": tag,
                "messages": messages,
                "temperature": eff_temp,
                "top_p": 0.95,
                "top_k": 20,
                "presence_penalty": 0.0,
                "repeat_penalty": 1.05,
                "max_tokens": 8192,
                "stream": True,
            }
            t_sec = 240.0
        else:
            payload = {
                "model": tag,
                "messages": messages,
                "temperature": float(cfg.temperature),
                "top_p": 0.9,
                "repeat_penalty": 1.18,
                "repeat_last_n": 128,
                "max_tokens": 2048,
                "stream": True,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            t_sec = 90.0
        headers = {"Content-Type": "application/json"}
        async for ch in self._stream_sse_chat(
            f"{base_url}/v1/chat/completions",
            payload,
            headers,
            self.get_display_name(cfg),
            timeout_sec=t_sec,
            enable_loop_guard=True,
        ):
            yield ch

    async def _call_oneshot(
        self,
        cfg: CLIConfig,
        system_prompt: str,
        user_prompt: str,
        num_predict: int = 600,
    ) -> Tuple[str, bool]:
        cloud = self._effective_cloud_runtime(cfg)
        if cloud:
            base_url, api_key, model_id = cloud
            payload = {
                "model": model_id,
                "stream": False,
                "temperature": 0.1,
                "max_tokens": num_predict,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            try:
                async with httpx.AsyncClient(timeout=25.0) as client:
                    resp = await client.post(
                        f"{base_url}/v1/chat/completions",
                        json=payload,
                        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    )
                    resp.raise_for_status()
                    choices = resp.json().get("choices") or []
                    content = (((choices[0].get("message") or {}).get("content") or "") if choices else "").strip()
                    return content, True
            except Exception:
                return "", False
        tag, err = await self._resolve_runtime_tag(cfg)
        if err or not tag:
            return "", False
        base_url = cfg.runtime_url.rstrip("/")
        payload = {
            "model": tag,
            "stream": False,
            "temperature": 0.1,
            "max_tokens": num_predict,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(f"{base_url}/v1/chat/completions", json=payload)
                resp.raise_for_status()
                choices = resp.json().get("choices") or []
                content = (((choices[0].get("message") or {}).get("content") or "") if choices else "").strip()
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
