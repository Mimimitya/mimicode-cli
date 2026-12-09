from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

_CACHED_VERSIONS: Dict[str, Optional[str]] = {}


def _probe_version(cmd: list[str], key: str) -> Optional[str]:
    if key in _CACHED_VERSIONS:
        return _CACHED_VERSIONS[key]
    if not shutil.which(cmd[0]):
        _CACHED_VERSIONS[key] = None
        return None
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1.5, check=False)
        out = (res.stdout or res.stderr or "").strip().splitlines()
        val = out[0].strip() if out else None
    except Exception:
        val = None
    _CACHED_VERSIONS[key] = val
    return val


def collect_preflight_snapshot(workspace_path: str) -> Dict[str, Any]:
    t0 = time.perf_counter()
    ws = Path(workspace_path)
    pkg_manager = "unknown"
    scripts: Dict[str, str] = {}

    if ws.exists():
        if (ws / "pnpm-lock.yaml").exists():
            pkg_manager = "pnpm"
        elif (ws / "yarn.lock").exists():
            pkg_manager = "yarn"
        elif (ws / "bun.lockb").exists() or (ws / "bun.lock").exists():
            pkg_manager = "bun"
        elif (ws / "package-lock.json").exists() or (ws / "package.json").exists():
            pkg_manager = "npm"
        elif (ws / "uv.lock").exists():
            pkg_manager = "uv"
        elif (ws / "poetry.lock").exists():
            pkg_manager = "poetry"
        elif (ws / "requirements.txt").exists() or (ws / "pyproject.toml").exists():
            pkg_manager = "pip"

        pkg_json = ws / "package.json"
        if pkg_json.exists():
            try:
                parsed = json.loads(pkg_json.read_text(encoding="utf-8"))
                if isinstance(parsed.get("scripts"), dict):
                    scripts = {str(k): str(v) for k, v in list(parsed["scripts"].items())[:25]}
            except Exception:
                pass

    return {
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "shell": "powershell" if os.name == "nt" else os.environ.get("SHELL", "sh"),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "node": _probe_version(["node", "-v"], "node"),
        "package_manager": pkg_manager,
        "workspace_root": str(ws.resolve()) if ws.exists() else workspace_path,
        "package_scripts": scripts,
        "has_ripgrep": bool(shutil.which("rg")),
        "collected_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def format_preflight_block(snapshot: Dict[str, Any]) -> str:
    scripts_text = ", ".join(f"{k}: {v}" for k, v in snapshot.get("package_scripts", {}).items()) or "нет"
    return (
        "[PREFLIGHT SNAPSHOT]\n"
        f"OS: {snapshot.get('os')}\n"
        f"Shell: {snapshot.get('shell')}\n"
        f"Python: {snapshot.get('python')}\n"
        f"Node: {snapshot.get('node') or 'не установлен'}\n"
        f"Package Manager: {snapshot.get('package_manager')}\n"
        f"Workspace: {snapshot.get('workspace_root')}\n"
        f"package.json scripts: {scripts_text}\n"
        "Запрещено тратить токены на команды node -v, python --version, uname -a."
    )
