from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
BIN_NAME = "mimicode-core.exe" if os.name == "nt" else "mimicode-core"
NATIVE_BIN = ROOT_DIR / "native-core" / "target" / "release" / BIN_NAME


def has_native_core() -> bool:
    return NATIVE_BIN.exists()


def _run_native(args: list[str], stdin_text: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if not has_native_core():
        return None
    try:
        res = subprocess.run(
            [str(NATIVE_BIN), *args],
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        return json.loads(res.stdout.strip())
    except Exception:
        return None


def native_estimate_tokens(text: str) -> Optional[int]:
    if not text:
        return 0
    r = _run_native(["estimate-tokens"], stdin_text=text)
    if r and r.get("ok") and isinstance(r.get("tokens"), int):
        return int(r["tokens"])
    return None


def native_tolerant_replace(original: str, place: str, replacement: str) -> Optional[Dict[str, Any]]:
    return _run_native(
        ["patch"],
        stdin_text=json.dumps({"original": original, "place": place, "replacement": replacement}, ensure_ascii=False),
    )


def native_list_files(workspace_path: str, subpath: str = ".", max_entries: int = 120) -> Optional[Dict[str, Any]]:
    return _run_native(["list-files", workspace_path, subpath, str(max_entries)])


def native_search_code(workspace_path: str, query: str, glob: str = "", max_matches: int = 60) -> Optional[Dict[str, Any]]:
    return _run_native(["search", workspace_path, query, glob or "", str(max_matches)])
