from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import CLIConfig, STATE_DIR

SHOTS_DIR = STATE_DIR / "browser_shots"
SHOTS_DIR.mkdir(parents=True, exist_ok=True)


class BuiltinBrowserEngine:
    """Playwright-powered browser self-check engine for MimiCode CLI."""

    def resolve_target_url(self, cfg: CLIConfig, raw_target: str) -> str:
        target = (raw_target or "").strip()
        if target.startswith(("http://", "https://", "file://")):
            return target
        ws = Path(cfg.workspace_path).resolve()
        rel = target.lstrip("/\\") or "index.html"
        fpath = (ws / rel).resolve()
        if fpath.exists() and fpath.is_file():
            return fpath.as_uri()
        return target

    async def inspect_page(
        self,
        cfg: CLIConfig,
        target: str,
        viewport: str = "desktop",
        actions: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        try:
            from playwright.async_api import async_playwright
        except Exception as exc:
            return {"ok": False, "error": f"Playwright не установлен: {exc}"}

        pw_url = self.resolve_target_url(cfg, target)
        width, height = (390, 844) if viewport == "mobile" else (1280, 800)
        console_errors: List[str] = []
        page_errors: List[str] = []
        failed_requests: List[str] = []

        try:
            async with async_playwright() as p:
                browser = None
                for kwargs in ({"channel": "msedge", "headless": True}, {"channel": "chrome", "headless": True}, {"headless": True}):
                    try:
                        browser = await p.chromium.launch(**kwargs)
                        break
                    except Exception:
                        continue
                if browser is None:
                    return {"ok": False, "error": "Браузер (Edge/Chromium) не найден"}

                context = await browser.new_context(viewport={"width": width, "height": height})
                page = await context.new_page()
                page.on("console", lambda m: console_errors.append(f"[{m.type}] {m.text}") if m.type in ("error", "warning") else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url}"))

                await page.goto(pw_url, wait_until="networkidle", timeout=20000)
                await page.wait_for_timeout(300)

                action_log: List[str] = []
                for act in actions or []:
                    kind = str(act.get("action", "")).lower()
                    sel = str(act.get("selector", ""))
                    try:
                        if kind == "click" and sel:
                            await page.locator(sel).first.click(timeout=5000)
                            action_log.append(f"click {sel}: OK")
                        elif kind == "fill" and sel:
                            await page.locator(sel).first.fill(str(act.get("text", "")), timeout=5000)
                            action_log.append(f"fill {sel}: OK")
                        elif kind == "scroll":
                            await page.mouse.wheel(0, int(act.get("y", 500)))
                            action_log.append("scroll: OK")
                        await page.wait_for_timeout(150)
                    except Exception as act_err:
                        action_log.append(f"{kind} {sel}: ERR ({act_err})")

                audit = await page.evaluate(
                    """() => {
                        const doc = document.documentElement;
                        const vw = window.innerWidth;
                        const horizontalOverflow = doc.scrollWidth > vw + 2;
                        const brokenImages = [];
                        document.querySelectorAll('img').forEach(img => {
                            if (!img.complete || img.naturalWidth === 0) brokenImages.push(img.getAttribute('src') || '(no src)');
                        });
                        const overflowing = [];
                        const zeroSize = [];
                        document.querySelectorAll('button, a, input, section, header, nav, h1, h2').forEach(el => {
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return;
                            const r = el.getBoundingClientRect();
                            if (r.right > vw + 4 && overflowing.length < 10) overflowing.push(el.tagName.toLowerCase());
                            if (['BUTTON', 'A', 'INPUT'].includes(el.tagName) && (r.width < 4 || r.height < 4) && zeroSize.length < 8) zeroSize.push(el.tagName.toLowerCase());
                        });
                        const textLen = (document.body ? document.body.innerText : '').trim().length;
                        return {
                            title: document.title || '',
                            scrollSize: { width: doc.scrollWidth, height: doc.scrollHeight },
                            horizontalOverflow,
                            brokenImages,
                            overflowing,
                            zeroSize,
                            hasBodyContent: textLen > 0
                        };
                    }"""
                )
                shot_path = SHOTS_DIR / f"shot_{int(time.time())}.jpg"
                await page.screenshot(path=str(shot_path), type="jpeg", quality=80)
                await browser.close()

            issues: List[str] = []
            if not audit.get("hasBodyContent"):
                issues.append("Пустая страница (нет текста).")
            if audit.get("horizontalOverflow"):
                issues.append(f"Горизонтальное переполнение: scrollWidth={audit['scrollSize']['width']}px > {width}px.")
            if audit.get("brokenImages"):
                issues.append(f"Битые изображения ({len(audit['brokenImages'])}): {', '.join(audit['brokenImages'][:4])}")
            if audit.get("overflowing"):
                issues.append(f"Элементы выходят за правый край ({len(audit['overflowing'])} шт.).")
            if audit.get("zeroSize"):
                issues.append(f"Нулевые кнопки/ссылки ({len(audit['zeroSize'])} шт.).")
            if page_errors:
                issues.append(f"JS-ошибки: {page_errors[0][:140]}")
            if console_errors:
                issues.append(f"Ошибки консоли: {console_errors[0][:140]}")
            if failed_requests:
                issues.append(f"Ошибки сети: {failed_requests[0][:140]}")

            return {
                "ok": True,
                "url": pw_url,
                "viewport": viewport,
                "title": audit.get("title", ""),
                "audit": audit,
                "issues": issues,
                "looks_clean": len(issues) == 0,
                "screenshot_path": str(shot_path),
                "action_log": action_log,
            }
        except Exception as exc:
            return {"ok": False, "url": pw_url, "error": str(exc)}
