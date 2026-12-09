from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional

from .config import CLIConfig

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08
except Exception:
    pyautogui = None


class ComputerUseEngine:
    """Built-in $computer automation engine for MimiCode CLI (open_url, Chrome tabs, apps, mouse/keyboard)."""

    @staticmethod
    def _find_browser_exe(browser: str) -> Optional[str]:
        b = (browser or "default").lower()
        if b in ("chrome", "google-chrome", "google chrome"):
            for c in (
                shutil.which("chrome"),
                shutil.which("google-chrome"),
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ):
                if c and Path(c).exists():
                    return c
        elif b in ("edge", "msedge"):
            for c in (
                shutil.which("msedge"),
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            ):
                if c and Path(c).exists():
                    return c
        return None

    @staticmethod
    def _resolve_target(cfg: CLIConfig, raw_url: str) -> str:
        u = (raw_url or "").strip()
        if not u:
            return "about:blank"
        if u.startswith(("http://", "https://", "file://", "about:", "chrome://")):
            return u
        ws = Path(cfg.workspace_path).resolve()
        cand = Path(u)
        target = cand.resolve() if cand.is_absolute() else (ws / u.lstrip("/\\")).resolve()
        if target.exists():
            return target.as_uri()
        if "." in u and " " not in u:
            return "https://" + u
        return u

    @staticmethod
    def _focus_window_by_title(title_substr: str) -> bool:
        if os.name != "nt" or not title_substr:
            return False
        try:
            import ctypes

            user32 = ctypes.windll.user32
            needle = title_substr.lower()
            found = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def enum_cb(hwnd, _lparam):
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buf, length + 1)
                        if needle in buf.value.lower():
                            found.append(hwnd)
                            return False
                return True

            user32.EnumWindows(enum_cb, 0)
            if found:
                user32.ShowWindow(found[0], 9)
                user32.SetForegroundWindow(found[0])
                return True
        except Exception:
            pass
        return False

    async def execute_action(self, cfg: CLIConfig, payload: Dict[str, Any]) -> Dict[str, Any]:
        action = str(payload.get("action", "open_url")).lower()

        if action == "open_url":
            raw_url = str(payload.get("url") or payload.get("target") or "index.html")
            browser = str(payload.get("browser", "chrome")).lower()
            resolved = self._resolve_target(cfg, raw_url)
            try:
                exe = self._find_browser_exe(browser)
                if exe:
                    subprocess.Popen([exe, "--new-tab", resolved], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif sys.platform == "darwin" and "chrome" in browser:
                    subprocess.Popen(["open", "-a", "Google Chrome", resolved])
                else:
                    webbrowser.open_new_tab(resolved)
                time.sleep(0.35)
                return {"ok": True, "action": "open_url", "summary": f"Открыто в новой вкладке ({browser}): {resolved}"}
            except Exception as exc:
                return {"ok": False, "action": "open_url", "error": str(exc)}

        if action == "open_app":
            app_name = str(payload.get("app") or payload.get("name") or "").strip()
            if not app_name:
                return {"ok": False, "error": "Не указано имя приложения (app)"}
            try:
                exe = self._find_browser_exe(app_name)
                if exe:
                    subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif os.name == "nt":
                    subprocess.Popen(["cmd", "/c", "start", "", app_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", "-a", app_name])
                else:
                    subprocess.Popen([app_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.35)
                return {"ok": True, "action": "open_app", "summary": f"Запущено приложение: {app_name}"}
            except Exception as exc:
                return {"ok": False, "action": "open_app", "error": str(exc)}

        if action == "focus_window":
            title = str(payload.get("title") or "")
            ok = self._focus_window_by_title(title)
            return {"ok": ok, "action": "focus_window", "summary": f"Фокус: {title}" if ok else f"Окно '{title}' не найдено", "error": None if ok else "Окно не найдено"}

        if pyautogui is None:
            return {"ok": False, "error": "pyautogui не установлен (pip install pyautogui)"}

        try:
            if action == "move":
                pyautogui.moveTo(int(payload["x"]), int(payload["y"]), duration=0.2)
            elif action == "click":
                pyautogui.click(int(payload["x"]), int(payload["y"]))
            elif action == "double_click":
                pyautogui.doubleClick(int(payload["x"]), int(payload["y"]))
            elif action == "right_click":
                pyautogui.rightClick(int(payload["x"]), int(payload["y"]))
            elif action == "type":
                pyautogui.write(str(payload.get("text", "")), interval=0.02)
            elif action == "press_key":
                pyautogui.press(str(payload.get("key", "enter")))
            elif action == "hotkey":
                keys = payload.get("keys") or []
                if isinstance(keys, list) and keys:
                    pyautogui.hotkey(*[str(k) for k in keys])
            elif action == "scroll":
                pyautogui.scroll(int(payload.get("amount", -300)))
            elif action == "wait":
                time.sleep(min(5.0, float(payload.get("seconds", 1.0))))
            else:
                return {"ok": False, "error": f"Неизвестное действие $computer: {action}"}
            return {"ok": True, "action": action, "summary": f"Выполнено: {action}"}
        except Exception as exc:
            return {"ok": False, "action": action, "error": str(exc)}
