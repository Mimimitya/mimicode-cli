from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from . import __version__
from .config import STATE_DIR

MCP_CONFIG_PATH = STATE_DIR / "mcp_servers.json"


@dataclass
class MCPServerSpec:
    name: str
    transport: str  # "http" | "stdio"
    url: str = ""
    command: str = ""
    args: List[str] = field(default_factory=list)
    headers: Dict[str, str] = field(default_factory=dict)
    description: str = ""
    tools: List[Dict[str, Any]] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)


class MCPManager:
    """Universal MCP client supporting stdio, HTTP JSON-RPC, and Streamable HTTP/SSE."""

    def __init__(self, path: Path = MCP_CONFIG_PATH) -> None:
        self.path = path
        self.servers: Dict[str, MCPServerSpec] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            for item in raw.get("servers", []):
                spec = MCPServerSpec(**item)
                self.servers[spec.name] = spec
        except Exception:
            self.servers = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"servers": [asdict(s) for s in self.servers.values()]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _slugify(name: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-_") or "mcp"

    async def register_server(
        self,
        name: str,
        transport: str,
        url: str = "",
        command: str = "",
        args: Optional[List[str]] = None,
        headers: Optional[Dict[str, str]] = None,
        description: str = "",
    ) -> Dict[str, Any]:
        slug = self._slugify(name)
        spec = MCPServerSpec(
            name=slug,
            transport=transport if transport in ("http", "stdio") else "stdio",
            url=url.strip(),
            command=command.strip(),
            args=args or [],
            headers=headers or {},
            description=description.strip(),
        )
        discovery = await self._discover_tools(spec)
        if discovery.get("ok"):
            spec.tools = discovery.get("tools", [])
        self.servers[slug] = spec
        self._save()
        return {"ok": True, "server": asdict(spec), "discovery": discovery}

    def delete_server(self, name: str) -> bool:
        slug = self._slugify(name)
        if slug in self.servers:
            self.servers.pop(slug, None)
            self._save()
            return True
        return False

    def list_servers(self) -> List[Dict[str, Any]]:
        return [
            {**asdict(s), "ping": f"${s.name}"}
            for s in sorted(self.servers.values(), key=lambda x: x.created_at, reverse=True)
        ]

    def resolve_mentions(self, message: str) -> List[MCPServerSpec]:
        mentioned = set(re.findall(r"\$([a-zA-Z0-9_-]+)", message))
        return [self.servers[m.lower()] for m in mentioned if m.lower() in self.servers]

    async def _discover_tools(self, spec: MCPServerSpec) -> Dict[str, Any]:
        return await (self._http_rpc(spec, "tools/list", {}) if spec.transport == "http" else self._stdio_rpc(spec, "tools/list", {}))

    async def call_tool(self, server_name: str, tool_name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        spec = self.servers.get(self._slugify(server_name))
        if not spec:
            return {"ok": False, "error": f"MCP-сервер '{server_name}' не зарегистрирован"}
        params = {"name": tool_name, "arguments": arguments or {}}
        return await (self._http_rpc(spec, "tools/call", params) if spec.transport == "http" else self._stdio_rpc(spec, "tools/call", params))

    @staticmethod
    def _parse_http_body(resp: httpx.Response) -> Optional[Dict[str, Any]]:
        ctype = (resp.headers.get("content-type") or "").lower()
        if "text/event-stream" in ctype or resp.text.lstrip().startswith(("event:", "data:")):
            last_obj = None
            for raw_line in resp.text.splitlines():
                line = raw_line.strip()
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload and payload != "[DONE]":
                        try:
                            obj = json.loads(payload)
                            if isinstance(obj, dict):
                                last_obj = obj
                        except Exception:
                            continue
            return last_obj
        try:
            return resp.json()
        except Exception:
            return None

    async def _http_rpc(self, spec: MCPServerSpec, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if not spec.url:
            return {"ok": False, "error": "Не указан URL MCP-сервера"}
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **spec.headers}
        try:
            async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
                try:
                    init_resp = await client.post(
                        spec.url,
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {
                                "protocolVersion": "2024-11-05",
                                "capabilities": {},
                                "clientInfo": {"name": "MimiCode", "version": __version__},
                            },
                        },
                        headers=headers,
                    )
                    sid = init_resp.headers.get("mcp-session-id") or init_resp.headers.get("Mcp-Session-Id")
                    if sid:
                        headers["Mcp-Session-Id"] = sid
                        await client.post(spec.url, json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, headers=headers)
                except Exception:
                    pass

                resp = await client.post(spec.url, json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params}, headers=headers)
                resp.raise_for_status()
                data = self._parse_http_body(resp)
                if not isinstance(data, dict):
                    return {"ok": False, "error": f"Некорректный ответ HTTP MCP: {resp.text[:200]}"}
                if "error" in data:
                    return {"ok": False, "error": str(data["error"])}
                result = data.get("result", data)
                if method == "tools/list":
                    return {"ok": True, "tools": result.get("tools", []) if isinstance(result, dict) else []}
                if isinstance(result, dict) and result.get("isError"):
                    errs = [c.get("text", "") for c in (result.get("content") or []) if isinstance(c, dict) and c.get("text")]
                    return {"ok": False, "error": " ".join(errs) or str(result), "result": result}
                return {"ok": True, "result": result}
        except Exception as exc:
            return {"ok": False, "error": f"HTTP MCP ошибка: {exc}"}

    async def _stdio_rpc(self, spec: MCPServerSpec, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if not spec.command:
            return {"ok": False, "error": "Не указана команда для stdio MCP-сервера"}
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                spec.command, *spec.args,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            assert proc.stdin and proc.stdout

            async def send_json(obj: Dict[str, Any]) -> None:
                proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                await proc.stdin.drain()

            async def read_response(expected_id: int, timeout: float = 45.0) -> Optional[Dict[str, Any]]:
                deadline = asyncio.get_running_loop().time() + timeout
                while True:
                    rem = deadline - asyncio.get_running_loop().time()
                    if rem <= 0:
                        return None
                    raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=rem)
                    if not raw_line:
                        return None
                    ln = raw_line.decode("utf-8", errors="replace").strip()
                    if not ln or not ln.startswith("{"):
                        continue
                    try:
                        msg = json.loads(ln)
                        if msg.get("id") == expected_id:
                            return msg
                    except Exception:
                        continue

            await send_json({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "MimiCode", "version": __version__},
                },
            })
            if await read_response(1, timeout=20.0) is None:
                return {"ok": False, "error": "MCP-сервер не ответил на initialize"}

            await send_json({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            await send_json({"jsonrpc": "2.0", "id": 2, "method": method, "params": params})
            msg = await read_response(2, timeout=45.0)

            try:
                proc.stdin.close()
                proc.terminate()
            except Exception:
                pass

            if msg is None:
                return {"ok": False, "error": "Таймаут ответа от stdio MCP-сервера"}
            if "error" in msg:
                return {"ok": False, "error": str(msg["error"])}
            res = msg.get("result", {})
            if method == "tools/list":
                return {"ok": True, "tools": res.get("tools", []) if isinstance(res, dict) else []}
            if isinstance(res, dict) and res.get("isError"):
                errs = [c.get("text", "") for c in (res.get("content") or []) if isinstance(c, dict) and c.get("text")]
                return {"ok": False, "error": " ".join(errs) or str(res), "result": res}
            return {"ok": True, "result": res}
        except Exception as exc:
            return {"ok": False, "error": f"stdio MCP ошибка: {exc}"}
        finally:
            if proc:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
