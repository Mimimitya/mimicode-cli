from __future__ import annotations

import asyncio
import base64
import json
import os
import platform
import secrets
import socket
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .preflight import collect_preflight_snapshot

REMOTE_CODE_PREFIX = "MIMI-RMT-"


def encode_remote_code(host: str, port: int, token: str) -> str:
    payload = json.dumps({"h": host.strip(), "p": int(port), "t": token.strip()}, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{REMOTE_CODE_PREFIX}{b64}"


def decode_remote_code(code: str) -> Tuple[str, int, str]:
    clean = (code or "").strip()
    if not clean.startswith(REMOTE_CODE_PREFIX):
        raise ValueError(f"Неверный формат кода подключения. Ожидается префикс {REMOTE_CODE_PREFIX}")
    b64 = clean[len(REMOTE_CODE_PREFIX) :].strip()
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(b64 + pad)
        data = json.loads(raw.decode("utf-8"))
        host = str(data["h"]).strip()
        port = int(data["p"])
        token = str(data["t"]).strip()
        if not host or not token or not (1 <= port <= 65535):
            raise ValueError("incomplete")
        return host, port, token
    except Exception as exc:
        raise ValueError(f"Повреждённый код подключения: {exc}") from exc


def _detect_public_or_lan_ip() -> str:
    try:
        r = httpx.get("https://api.ipify.org", timeout=2.5)
        if r.status_code == 200 and r.text.strip():
            return r.text.strip()
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _resolve_safe(root: Path, rel_path: str) -> Path:
    root_res = root.resolve()
    target = (root_res / rel_path).resolve()
    try:
        target.relative_to(root_res)
    except ValueError as exc:
        raise PermissionError(f"Выход за пределы рабочей директории сервера запрещён: {rel_path}") from exc
    return target


def _remote_tolerant_replace(original: str, place: str, replacement: str) -> Tuple[Optional[str], Optional[str]]:
    if not place:
        return None, "Пустой блок <<<PLACE>>>"
    if place in original:
        return original.replace(place, replacement, 1), None
    norm_orig = original.replace("\r\n", "\n")
    norm_place = place.replace("\r\n", "\n").strip("\n")
    norm_repl = replacement.replace("\r\n", "\n").strip("\n")
    if norm_place in norm_orig:
        return norm_orig.replace(norm_place, norm_repl, 1), None
    return None, "Фрагмент <<<PLACE>>> не найден в файле на сервере."


def _execute_remote_rpc(workspace: Path, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
    if action == "preflight":
        return {"ok": True, "snapshot": collect_preflight_snapshot(str(workspace))}

    if action == "list_files":
        sub = str(params.get("path", ".") or ".")
        max_entries = int(params.get("max_entries", 80))
        target = _resolve_safe(workspace, sub)
        if not target.exists():
            return {"ok": False, "error": f"Путь не найден: {sub}"}
        items: List[Dict[str, Any]] = []
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = [d for d in sorted(dirnames) if d not in skip_dirs]
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                rel = str(fp.relative_to(workspace.resolve())).replace("\\", "/")
                try:
                    sz = fp.stat().st_size
                except OSError:
                    sz = 0
                items.append({"path": rel, "size": sz})
                if len(items) >= max_entries:
                    return {"ok": True, "files": items, "truncated": True}
        return {"ok": True, "files": items, "truncated": False}

    if action == "read_file":
        rel = str(params.get("file", ""))
        lines_arg = params.get("lines")
        target = _resolve_safe(workspace, rel)
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"Файл не найден на сервере: {rel}"}
        raw = target.read_text(encoding="utf-8", errors="replace")
        all_lines = raw.splitlines()
        total = len(all_lines)
        if isinstance(lines_arg, list) and len(lines_arg) == 2:
            s = max(1, int(lines_arg[0]))
            e = min(total, max(s, int(lines_arg[1])))
            if e - s + 1 > 350:
                e = s + 349
            numbered = "\n".join(f"{i}: {all_lines[i - 1]}" for i in range(s, e + 1))
            return {"ok": True, "mode": "slice", "total_lines": total, "content": numbered}
        numbered = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(all_lines[:600]))
        return {"ok": True, "mode": "raw", "total_lines": total, "content": numbered}

    if action == "search_code":
        q = str(params.get("query", ""))
        max_matches = int(params.get("max_matches", 40))
        if not q:
            return {"ok": True, "matches": [], "count": 0}
        ql = q.lower()
        matches: List[str] = []
        for dirpath, dirnames, filenames in os.walk(workspace.resolve()):
            dirnames[:] = [d for d in sorted(dirnames) if d not in skip_dirs]
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                if fp.stat().st_size > 512_000:
                    continue
                try:
                    txt = fp.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                rel = str(fp.relative_to(workspace.resolve())).replace("\\", "/")
                for idx, ln in enumerate(txt.splitlines(), start=1):
                    if ql in ln.lower():
                        matches.append(f"{rel}:{idx}: {ln.strip()[:160]}")
                        if len(matches) >= max_matches:
                            return {"ok": True, "matches": matches, "count": len(matches)}
        return {"ok": True, "matches": matches, "count": len(matches)}

    if action == "run_command":
        cmd = str(params.get("command", ""))
        timeout = min(60, max(5, int(params.get("timeout", 30))))
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=str(workspace.resolve()),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            lines = combined.splitlines()
            if len(lines) > 60:
                combined = "\n".join(lines[:20] + [f"... [обрезано {len(lines) - 60} строк] ..."] + lines[-40:])
            return {"ok": proc.returncode == 0, "exit_code": proc.returncode, "output": combined or "(пустой вывод)"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "exit_code": -1, "output": f"Таймаут команды ({timeout}с)."}
        except Exception as exc:
            return {"ok": False, "exit_code": -1, "output": str(exc)}

    if action == "add_change":
        rel = str(params.get("file", ""))
        place = str(params.get("place", ""))
        replacement = str(params.get("replacement", ""))
        target = _resolve_safe(workspace, rel)
        if not target.exists():
            return {"ok": False, "error": f"Файл не найден на сервере: {rel}"}
        orig = target.read_text(encoding="utf-8", errors="replace")
        updated, err = _remote_tolerant_replace(orig, place, replacement)
        if err or updated is None:
            return {"ok": False, "error": err or "Не удалось применить патч"}
        target.write_text(updated, encoding="utf-8")
        return {"ok": True, "status": "applied", "file": rel, "bytes": len(updated.encode("utf-8"))}

    if action == "create_file":
        rel = str(params.get("file", ""))
        content = str(params.get("content", ""))
        target = _resolve_safe(workspace, rel)
        if target.exists():
            return {
                "ok": False,
                "error": f"Файл '{rel}' УЖЕ СУЩЕСТВУЕТ на сервере! Используй read_file + add_change.",
            }
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "status": "applied", "file": rel, "bytes": len(content.encode("utf-8"))}

    return {"ok": False, "error": f"Неизвестное RPC действие: {action}"}


def create_remote_server(
    workspace: Path,
    bind: str = "0.0.0.0",
    port: int = 8765,
    token: Optional[str] = None,
) -> Tuple[ThreadingHTTPServer, str]:
    tok = token or secrets.token_urlsafe(18)
    ws_root = workspace.resolve()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            got = self.headers.get("X-Mimi-Token", "")
            return secrets.compare_digest(got, tok)

        def do_GET(self) -> None:
            if self.path == "/health":
                if not self._check_auth():
                    self._send_json(401, {"ok": False, "error": "Unauthorized"})
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "workspace": str(ws_root),
                        "hostname": socket.gethostname(),
                        "os": f"{platform.system()} {platform.release()}",
                    },
                )
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            if self.path != "/rpc":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return
            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "Unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                res = _execute_remote_rpc(ws_root, str(data.get("action", "")), data.get("params") or {})
                self._send_json(200, res)
            except Exception as exc:
                self._send_json(200, {"ok": False, "error": str(exc)})

    server = ThreadingHTTPServer((bind, int(port)), _Handler)
    return server, tok


def run_remote_host(
    workspace_dir: Optional[str] = None,
    bind: str = "0.0.0.0",
    port: int = 8765,
    advertise_host: Optional[str] = None,
) -> None:
    ws = Path(workspace_dir or os.getcwd()).expanduser().resolve()
    ws.mkdir(parents=True, exist_ok=True)
    server, tok = create_remote_server(ws, bind=bind, port=port)
    actual_port = server.server_address[1]
    pub_host = (advertise_host or "").strip() or _detect_public_or_lan_ip()
    code = encode_remote_code(pub_host, actual_port, tok)
    print("")
    print("=" * 64)
    print("  MimiCode REMOTE HOST (VPS / VDS Mode)")
    print("  Модель НЕ загружается на сервер — вычисления идут на вашем ПК.")
    print("=" * 64)
    print(f"  Папка сервера:   {ws}")
    print(f"  Слушает:         {bind}:{actual_port}")
    print(f"  Код подключения: {code}")
    print("")
    print("  Вставьте на основном ПК внутри mimi:")
    print(f"  /remote {code}")
    print("=" * 64)
    print("  Нажмите Ctrl+C для остановки сервера.")
    print("")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nMimiCode Remote Host остановлен.")
    finally:
        server.server_close()


class RemoteClient:
    """Client running on the user's main PC that delegates file/terminal ops to a remote VPS/VDS."""

    def __init__(self, host: str, port: int, token: str, info: Optional[Dict[str, Any]] = None) -> None:
        self.host = host
        self.port = port
        self.token = token
        self.base_url = f"http://{host}:{port}"
        self.info = info or {}

    @property
    def label(self) -> str:
        h = self.info.get("hostname") or self.host
        ws = self.info.get("workspace") or ""
        return f"{h}:{self.port}" + (f" ({ws})" if ws else "")

    @classmethod
    async def connect(cls, code: str) -> "RemoteClient":
        host, port, token = decode_remote_code(code)
        base = f"http://{host}:{port}"
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.get(f"{base}/health", headers={"X-Mimi-Token": token})
            if resp.status_code == 401:
                raise PermissionError("Неверный токен подключения Remote.")
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                raise RuntimeError(data.get("error") or "Ошибка подключения к Remote серверу.")
            return cls(host=host, port=port, token=token, info=data)

    def call_sync(self, action: str, params: Optional[Dict[str, Any]] = None, timeout: float = 35.0) -> Dict[str, Any]:
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(
                    f"{self.base_url}/rpc",
                    headers={"X-Mimi-Token": self.token},
                    json={"action": action, "params": params or {}},
                )
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:
            return {"ok": False, "error": f"Remote VPS ошибка ({self.host}:{self.port}): {exc}"}

    async def call_async(self, action: str, params: Optional[Dict[str, Any]] = None, timeout: float = 45.0) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/rpc",
                    headers={"X-Mimi-Token": self.token},
                    json={"action": action, "params": params or {}},
                )
                resp.raise_for_status()
                return resp.json()
        except Exception as exc:
            return {"ok": False, "error": f"Remote VPS ошибка ({self.host}:{self.port}): {exc}"}
