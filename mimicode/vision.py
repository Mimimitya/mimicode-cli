from __future__ import annotations

import asyncio
import base64
import io
import re
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

from ._rt_codec import (
    DEFAULT_VISION_URL,
    VISION_DISPLAY_NAME,
    VISION_TAG,
    ensure_vision_started,
    install_vision_weights_sync,
    is_vision_installed_local,
)
from .config import CLIConfig


def _capture_screen_png_bytes() -> Optional[bytes]:
    """Captures the current desktop screen as PNG bytes (for $computer / 3D viewport inspection)."""
    try:
        from PIL import ImageGrab  # type: ignore

        img = ImageGrab.grab()
        if img.width > 1600:
            ratio = 1600 / float(img.width)
            img = img.resize((1600, max(1, int(img.height * ratio))))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        pass
    try:
        import mss  # type: ignore
        import mss.tools  # type: ignore

        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(mon)
            return mss.tools.to_png(raw.rgb, raw.size)
    except Exception:
        return None


class VisionEngine:
    """
    Visual inspection engine powered by native MimiAI Vision 1-o (runs on isolated local port 11440).
    Can be called autonomously by MimiAI Graphite 2.3 (for 3D models, UI layout checks, $computer)
    or forced manually by the user via /vision.
    """

    async def is_installed(self, cfg: CLIConfig) -> bool:
        return await asyncio.to_thread(is_vision_installed_local)

    async def install(self, cfg: CLIConfig, on_status: Any = None) -> Dict[str, Any]:
        return await asyncio.to_thread(install_vision_weights_sync, DEFAULT_VISION_URL, on_status)

    async def analyze(
        self,
        cfg: CLIConfig,
        target: str,
        prompt: str,
        browser_engine: Any = None,
    ) -> Dict[str, Any]:
        if not cfg.vision_enabled:
            return {
                "ok": False,
                "error": f"{VISION_DISPLAY_NAME} отключена в настройках. Включите через /vision on.",
            }

        if not await self.is_installed(cfg):
            return {
                "ok": False,
                "error": f"{VISION_DISPLAY_NAME} не установлена (экономия памяти). Установите командой: /vision install",
            }

        started, start_err = await asyncio.to_thread(ensure_vision_started, cfg.compute_device)
        if not started:
            return {"ok": False, "error": start_err or f"Не удалось запустить {VISION_DISPLAY_NAME}."}

        img_bytes: Optional[bytes] = None
        resolved_source = target
        clean_target = (target or "screenshot").strip()
        low = clean_target.lower()

        if low in ("", "screen", "screenshot", "экран", "desktop"):
            img_bytes = await asyncio.to_thread(_capture_screen_png_bytes)
            resolved_source = "скриншот экрана"
        elif low.startswith(("http://", "https://")) or low.endswith((".html", ".htm")):
            if browser_engine is not None:
                bres = await browser_engine.inspect_page(cfg, target=clean_target, viewport="desktop")
                b64 = bres.get("screenshot_b64") if isinstance(bres, dict) else None
                if b64:
                    img_bytes = base64.b64decode(b64)
                    resolved_source = f"веб-страница {clean_target}"
            if img_bytes is None:
                img_bytes = await asyncio.to_thread(_capture_screen_png_bytes)
                resolved_source = "скриншот экрана (fallback)"
        else:
            p = Path(clean_target)
            if not p.is_absolute():
                p = Path(cfg.workspace_path) / p
            if p.exists() and p.is_file():
                img_bytes = p.read_bytes()
                resolved_source = str(p.name)
            else:
                return {"ok": False, "error": f"Изображение не найдено: {clean_target}"}

        if not img_bytes:
            return {"ok": False, "error": "Не удалось получить изображение/скриншот для анализа."}

        img_b64 = base64.b64encode(img_bytes).decode("ascii")
        sys_msg = (
            f"Ты — визуальный анализатор {VISION_DISPLAY_NAME} команды MimiAI. "
            "Отвечай чётко, технически и по-русски. Если проверяешь интерфейс, 3D-модель или сцену — "
            "перечисли конкретные визуальные дефекты, перекосы, обрезанные элементы или подтверди, что всё ровно. "
            "Если помогаешь $computer — опиши, что видно на экране и где находятся нужные элементы/кнопки."
        )
        payload = {
            "model": VISION_TAG,
            "stream": False,
            "temperature": 0.15,
            "max_tokens": 1024,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [
                {"role": "system", "content": sys_msg},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": prompt.strip() or "Проанализируй изображение: опиши, что на нём, и укажи любые визуальные дефекты.",
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                        },
                    ],
                },
            ],
        }

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
                resp = await client.post(f"{DEFAULT_VISION_URL}/v1/chat/completions", json=payload)
                if resp.status_code >= 400:
                    return {
                        "ok": False,
                        "error": f"Ошибка {VISION_DISPLAY_NAME} (HTTP {resp.status_code}): {resp.text[:200]}",
                    }
                choices = resp.json().get("choices") or []
                text = (((choices[0].get("message") or {}).get("content") or "") if choices else "").strip()
                text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
                return {
                    "ok": True,
                    "model": VISION_DISPLAY_NAME,
                    "source": resolved_source,
                    "analysis": text or "(пустой ответ визуального анализатора)",
                }
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка соединения с {VISION_DISPLAY_NAME}: {exc}"}
