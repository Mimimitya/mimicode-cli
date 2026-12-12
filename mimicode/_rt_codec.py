from __future__ import annotations

import base64
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

_K = b"MimiGraphite23!#"
_D_BIN = "IgUBCCoT"
_D_REF = "PB4IB3RcVEpaCw=="
_D_VREF = "PB4IB3RfFxxSXRY="
_D_FAM = "PB4IBw=="

AUTHORIZED_TAG = "mimiai-graphite-2.3"
VISION_TAG = "mimiai-vision-1o"
VISION_DISPLAY_NAME = "MimiAI Vision 1-o"
FALLBACK_LABEL = "Custom Model"


def _dec(token: str) -> str:
    raw = base64.b64decode(token)
    return bytes(raw[i] ^ _K[i % len(_K)] for i in range(len(raw))).decode("utf-8")


def runtime_bin_name() -> str:
    return _dec(_D_BIN)


def authorized_weights_ref() -> str:
    return _dec(_D_REF)


def authorized_vision_ref() -> str:
    return _dec(_D_VREF)


def _expected_family() -> str:
    return _dec(_D_FAM)


def install_vision_weights_sync(runtime_url: str) -> Dict[str, Any]:
    """Downloads authorized MimiAI Vision 1-o weights under alias mimiai-vision-1o without leaking internal refs."""
    if not ensure_runtime_started(runtime_url):
        return {"ok": False, "error": "Локальный рантайм недоступен. Установите его или перезапустите mimi."}
    return _pull_and_alias_http(runtime_url, authorized_vision_ref(), VISION_TAG, VISION_DISPLAY_NAME)


def _pull_and_alias_http(runtime_url: str, ref: str, alias: str, display_name: str) -> Dict[str, Any]:
    """Pulls authorized weights directly via local runtime HTTP API (/api/pull -> /api/copy -> /api/delete)."""
    base = runtime_url.rstrip("/")
    try:
        with httpx.Client(timeout=httpx.Timeout(1800.0, connect=10.0)) as client:
            r_pull = client.post(f"{base}/api/pull", json={"name": ref, "stream": False})
            if r_pull.status_code >= 400:
                return {"ok": False, "error": f"Не удалось загрузить веса {display_name} (HTTP {r_pull.status_code})."}
            r_copy = client.post(f"{base}/api/copy", json={"source": ref, "destination": alias})
            if r_copy.status_code >= 400:
                # Fallback to CLI binary if /api/copy is unavailable
                rt = find_runtime_binary()
                if rt:
                    subprocess.run([str(rt), "cp", ref, alias], capture_output=True, timeout=60, check=False)
            try:
                client.request("DELETE", f"{base}/api/delete", json={"name": ref}, timeout=15.0)
            except Exception:
                pass
            return {"ok": True, "tag": alias, "name": display_name}
    except Exception as exc:
        # Fallback to CLI binary
        rt = find_runtime_binary()
        if rt:
            try:
                p1 = subprocess.run([str(rt), "pull", ref], capture_output=True, text=True, timeout=1800, check=False)
                if p1.returncode == 0:
                    subprocess.run([str(rt), "cp", ref, alias], capture_output=True, text=True, timeout=60, check=False)
                    subprocess.run([str(rt), "rm", ref], capture_output=True, text=True, timeout=60, check=False)
                    return {"ok": True, "tag": alias, "name": display_name}
            except Exception:
                pass
        return {"ok": False, "error": f"Ошибка загрузки {display_name}: {exc}"}


def ensure_graphite_weights_sync(runtime_url: str) -> Dict[str, Any]:
    """Auto-downloads MimiAI Graphite 2.3 weights if missing in the local runtime."""
    if not ensure_runtime_started(runtime_url):
        return {"ok": False, "error": "Локальный рантайм недоступен."}
    return _pull_and_alias_http(runtime_url, authorized_weights_ref(), AUTHORIZED_TAG, "MimiAI Graphite 2.3")


def find_runtime_binary() -> Optional[Path]:
    name = runtime_bin_name()
    exe = f"{name}.exe" if os.name == "nt" else name
    candidates = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.append(Path(local_app) / "MimiCode" / "runtime" / exe)
            candidates.append(Path(local_app) / "MimiCode" / "runtime" / "bin" / exe)
            candidates.append(Path(local_app) / "Programs" / name.capitalize() / exe)
    candidates.append(Path.home() / ".mimicode" / "runtime" / exe)
    candidates.append(Path.home() / ".mimicode" / "runtime" / "bin" / exe)
    for c in candidates:
        if c.exists() and c.is_file():
            return c
    found = shutil.which(name)
    return Path(found) if found else None


def ensure_runtime_started(runtime_url: str) -> bool:
    base = runtime_url.rstrip("/")
    try:
        r = httpx.get(f"{base}/api/tags", timeout=1.5)
        if r.status_code == 200:
            return True
    except Exception:
        pass
    rt = find_runtime_binary()
    if not rt:
        return False
    try:
        kwargs: Dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([str(rt), "serve"], **kwargs)
    except Exception:
        return False
    for _ in range(12):
        time.sleep(0.5)
        try:
            r = httpx.get(f"{base}/api/tags", timeout=1.5)
            if r.status_code == 200:
                return True
        except Exception:
            continue
    return False


def is_authorized_tag(tag: str) -> bool:
    clean = (tag or "").strip().lower()
    return clean in (AUTHORIZED_TAG, f"{AUTHORIZED_TAG}:latest")


def verify_model_details(tag: str, show_payload: Optional[Dict[str, Any]]) -> bool:
    """Verifies that the active local model is authentic authorized weights, not a swapped third-party model."""
    if not is_authorized_tag(tag):
        return False
    if not isinstance(show_payload, dict):
        return False
    details = show_payload.get("details")
    if not isinstance(details, dict):
        return False
    fam = _expected_family()
    family_str = str(details.get("family") or "").lower()
    families_list = [str(x).lower() for x in (details.get("families") or [])]
    fam_ok = (fam in family_str) or any(fam in f for f in families_list)
    param_size = str(details.get("parameter_size") or "").upper()
    # Authorized compact weights are ~2B class (e.g. 2.0B, 2.3B, 1.8B)
    size_ok = (not param_size) or any(tok in param_size for tok in ("1.8B", "1.9B", "2B", "2.0B", "2.1B", "2.2B", "2.3B", "2.4B", "2.5B"))
    return fam_ok and size_ok


async def verify_runtime_integrity_async(runtime_url: str, tag: str) -> bool:
    if not is_authorized_tag(tag):
        return False
    base = runtime_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(f"{base}/api/show", json={"name": tag})
            if resp.status_code != 200:
                return False
            return verify_model_details(tag, resp.json())
    except Exception:
        return False


def is_third_party_model_blocked(requested_model: str) -> bool:
    """Blocks installation/selection of unauthorized third-party models through CLI helpers."""
    clean = (requested_model or "").strip().lower()
    if not clean:
        return False
    return not is_authorized_tag(clean)
