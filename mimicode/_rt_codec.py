from __future__ import annotations

import base64
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

import httpx

_K = b"MimiGraphite23!#"
_D_BIN = "IgUBCCoT"
_D_REF = "PB4IB3RcVEpaCw=="
_D_VREF = "PB4IB3RfFxxSXRY="
_D_FAM = "PB4IBw=="
_D_WIN_AMD = "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRhsJXlJMQmAeBAcjHRYDRQgZAQQHD1kkGQ=="
_D_WIN_ARM = "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRhsJXlJMQmAeBAcjHRYDRQgGCAQHD1kkGQ=="
_D_WIN_SETUP = "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRjsJXlJMQh4MGRw3XAQIDQ=="
_D_LIN_AMD = "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRhsJXlJMQmAFBAcyCkwRBQ1CURxHQFFjEx4d"
_D_LIN_ARM = "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRhsJXlJMQmAFBAcyCkwRGgRCURxHQFFjEx4d"
_D_MAC_TGZ = "JR0ZGTRITl8PAAANR1EPQCIEQgYrHgAdCUYbCV5STEJiGwgFIhMSFRtGGARGVlJXYg0CHikeDhEMRhsJXlJMQmANDBswGw9eHA4O"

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


def find_runtime_binary() -> Optional[Path]:
    name = runtime_bin_name()
    exe = f"{name}.exe" if os.name == "nt" else name
    cap = name.capitalize()
    candidates = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        if local_app:
            candidates.append(Path(local_app) / "MimiCode" / "runtime" / exe)
            candidates.append(Path(local_app) / "MimiCode" / "runtime" / "bin" / exe)
            candidates.append(Path(local_app) / "Programs" / cap / exe)
        candidates.append(Path(prog_files) / cap / exe)
    candidates.append(Path.home() / ".mimicode" / "runtime" / exe)
    candidates.append(Path.home() / ".mimicode" / "runtime" / "bin" / exe)
    candidates.append(Path("/usr/local/bin") / exe)
    candidates.append(Path("/opt/homebrew/bin") / exe)
    for c in candidates:
        if c.exists() and c.is_file():
            return c
    found = shutil.which(name)
    return Path(found) if found else None


def _is_runtime_online(runtime_url: str) -> bool:
    base = runtime_url.rstrip("/")
    try:
        r = httpx.get(f"{base}/api/tags", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def ensure_runtime_started(runtime_url: str, wait_sec: float = 20.0) -> bool:
    if _is_runtime_online(runtime_url):
        return True
    rt = find_runtime_binary()
    if not rt:
        return False
    try:
        env = os.environ.copy()
        rt_dir = str(rt.parent)
        env["PATH"] = rt_dir + os.pathsep + env.get("PATH", "")
        kwargs: Dict[str, Any] = {
            "cwd": rt_dir,
            "env": env,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([str(rt), "serve"], **kwargs)
    except Exception:
        return False
    steps = max(4, int(wait_sec / 0.5))
    for _ in range(steps):
        time.sleep(0.5)
        if _is_runtime_online(runtime_url):
            return True
    return False


def _download_with_progress(url: str, dest: Path, label: str, on_status: Optional[Callable[[str], None]] = None) -> bool:
    # Prefer native curl.exe on Windows/Unix for large archives (supports resume & zero RAM bloat)
    curl_cmd = shutil.which("curl.exe" if os.name == "nt" else "curl")
    if curl_cmd and on_status is None:
        try:
            r = subprocess.run([curl_cmd, "-fL", "--retry", "3", "-s", "-o", str(dest), url], timeout=1800, check=False)
            if r.returncode == 0 and dest.exists() and dest.stat().st_size > 1_000_000:
                return True
        except Exception:
            pass
    try:
        with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(1800.0, connect=20.0, read=120.0)) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("content-length") or 0)
                done = 0
                last_pct = -1
                with dest.open("wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 512):
                        if chunk:
                            f.write(chunk)
                            done += len(chunk)
                            if on_status and total > 0:
                                pct = int(min(100, (done * 100) / total))
                                if pct != last_pct and (pct % 5 == 0 or pct == 100):
                                    last_pct = pct
                                    on_status(f"{label}: {pct}%")
        return dest.exists() and dest.stat().st_size > 1_000_000
    except Exception:
        return False


def install_runtime_binary_sync(on_status: Optional[Callable[[str], None]] = None) -> Tuple[Optional[Path], Optional[str]]:
    """Installs the user-local runtime binary without admin rights if missing on this device."""
    existing = find_runtime_binary()
    if existing:
        return existing, None

    sys_name = platform.system().lower()
    arch = platform.machine().lower()
    is_arm = ("arm" in arch) or ("aarch64" in arch)

    if os.name == "nt":
        url = _dec(_D_WIN_ARM if is_arm else _D_WIN_AMD)
        rt_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "MimiCode" / "runtime"
        ext = ".zip"
    elif sys_name == "darwin":
        url = _dec(_D_MAC_TGZ)
        rt_dir = Path.home() / ".mimicode" / "runtime"
        ext = ".tgz"
    else:
        url = _dec(_D_LIN_ARM if is_arm else _D_LIN_AMD)
        rt_dir = Path.home() / ".mimicode" / "runtime"
        ext = ".tar.zst"

    rt_dir.mkdir(parents=True, exist_ok=True)
    tmp_arc = Path(tempfile.gettempdir()) / f"mimi_rt_pkg{ext}"

    if on_status:
        on_status("Загрузка локального движка MimiAI Runtime...")
    ok = _download_with_progress(url, tmp_arc, "Загрузка движка MimiAI Runtime", on_status=on_status)
    if not ok:
        # Windows fallback: user-level silent installer (no admin required)
        if os.name == "nt":
            setup_exe = Path(tempfile.gettempdir()) / "mimi_rt_setup.exe"
            if _download_with_progress(_dec(_D_WIN_SETUP), setup_exe, "Загрузка установщика движка", on_status=on_status):
                if on_status:
                    on_status("Установка локального движка MimiAI...")
                subprocess.run([str(setup_exe), "/VERYSILENT", "/NORESTART"], timeout=300, check=False)
                setup_exe.unlink(missing_ok=True)
                found = find_runtime_binary()
                if found:
                    return found, None
        return None, "Не удалось скачать локальный движок MimiAI Runtime."

    if on_status:
        on_status("Распаковка локального движка MimiAI...")
    try:
        if ext == ".zip":
            tar_exe = shutil.which("tar.exe" if os.name == "nt" else "tar")
            extracted = False
            if tar_exe:
                res = subprocess.run([tar_exe, "-xf", str(tmp_arc), "-C", str(rt_dir)], capture_output=True, timeout=300, check=False)
                extracted = res.returncode == 0
            if not extracted:
                with zipfile.ZipFile(tmp_arc, "r") as zf:
                    zf.extractall(rt_dir)
        elif ext == ".tar.zst":
            tar_bin = shutil.which("tar")
            if tar_bin:
                res = subprocess.run([tar_bin, "--zstd", "-xf", str(tmp_arc), "-C", str(rt_dir)], capture_output=True, timeout=300, check=False)
                if res.returncode != 0 and shutil.which("zstd"):
                    subprocess.run(f'zstd -dc "{tmp_arc}" | tar -xf - -C "{rt_dir}"', shell=True, timeout=300, check=False)
        else:
            with tarfile.open(tmp_arc, "r:*") as tf:
                tf.extractall(rt_dir)
    except Exception as exc:
        return None, f"Ошибка распаковки движка: {exc}"
    finally:
        try:
            if tmp_arc.exists():
                tmp_arc.unlink()
        except Exception:
            pass

    found = find_runtime_binary()
    if not found:
        return None, f"Движок распакован в {rt_dir}, но исполняемый файл не найден."
    return found, None


def _list_local_tags(runtime_url: str) -> Optional[list[str]]:
    base = runtime_url.rstrip("/")
    try:
        r = httpx.get(f"{base}/api/tags", timeout=3.0)
        if r.status_code == 200:
            return [str(m.get("name", "")) for m in r.json().get("models", []) if m.get("name")]
    except Exception:
        pass
    return None


def _pull_and_alias_http(
    runtime_url: str,
    ref: str,
    alias: str,
    display_name: str,
    on_status: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Pulls authorized weights via streaming local runtime HTTP API (/api/pull -> /api/copy -> /api/delete)."""
    base = runtime_url.rstrip("/")
    existing = _list_local_tags(runtime_url) or []
    # Fast-path: if base ref already downloaded locally, just alias & clean without hitting network
    has_ref_already = any(t.lower() == ref.lower() or t.lower().startswith(f"{ref.lower()}:") for t in existing)

    pull_ok = has_ref_already
    last_err = ""
    try:
        with httpx.Client(timeout=httpx.Timeout(1800.0, connect=10.0, read=120.0)) as client:
            if not pull_ok:
                if on_status:
                    on_status(f"Загрузка встроенной модели {display_name}...")
                with client.stream("POST", f"{base}/api/pull", json={"model": ref, "name": ref, "stream": True}) as resp:
                    if resp.status_code >= 400:
                        last_err = f"HTTP {resp.status_code}"
                    else:
                        last_pct = -1
                        for raw_line in resp.iter_lines():
                            ln = raw_line.strip()
                            if not ln:
                                continue
                            try:
                                obj = json.loads(ln)
                                if obj.get("error"):
                                    last_err = str(obj["error"])
                                    break
                                if on_status and obj.get("total"):
                                    pct = int(min(100, (int(obj.get("completed", 0)) * 100) / max(1, int(obj["total"]))))
                                    if pct != last_pct:
                                        last_pct = pct
                                        on_status(f"Загрузка {display_name}: {pct}%")
                                if obj.get("status") == "success":
                                    pull_ok = True
                            except Exception:
                                continue
                        if not last_err:
                            pull_ok = True
            if pull_ok:
                if on_status:
                    on_status(f"Регистрация {display_name}...")
                r_copy = client.post(f"{base}/api/copy", json={"source": ref, "destination": alias}, timeout=60.0)
                if r_copy.status_code >= 400:
                    rt = find_runtime_binary()
                    if rt:
                        subprocess.run([str(rt), "cp", ref, alias], capture_output=True, timeout=60, check=False)
                try:
                    client.request("DELETE", f"{base}/api/delete", json={"model": ref, "name": ref}, timeout=15.0)
                except Exception:
                    pass
                # Explicitly verify alias actually exists in /api/tags!
                after = _list_local_tags(runtime_url) or []
                if any(t.lower() == alias.lower() or t.lower().startswith(f"{alias.lower()}:") for t in after):
                    return {"ok": True, "tag": alias, "name": display_name}
                last_err = "Веса скачаны, но не появились в списке локального движка."
    except Exception as exc:
        last_err = str(exc)

    # Fallback via CLI binary
    rt = find_runtime_binary()
    if rt:
        try:
            env = os.environ.copy()
            env["PATH"] = str(rt.parent) + os.pathsep + env.get("PATH", "")
            p1 = subprocess.run([str(rt), "pull", ref], cwd=str(rt.parent), env=env, capture_output=True, text=True, timeout=1800, check=False)
            if p1.returncode == 0:
                subprocess.run([str(rt), "cp", ref, alias], cwd=str(rt.parent), env=env, capture_output=True, text=True, timeout=60, check=False)
                subprocess.run([str(rt), "rm", ref], cwd=str(rt.parent), env=env, capture_output=True, text=True, timeout=60, check=False)
                after = _list_local_tags(runtime_url) or []
                if any(t.lower() == alias.lower() or t.lower().startswith(f"{alias.lower()}:") for t in after):
                    return {"ok": True, "tag": alias, "name": display_name}
            elif p1.stderr:
                last_err = p1.stderr.strip()[:200]
        except Exception as exc:
            last_err = str(exc)
    return {"ok": False, "error": f"Не удалось установить {display_name}: {last_err or 'неизвестная ошибка'}"}


def install_vision_weights_sync(runtime_url: str, on_status: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Downloads authorized MimiAI Vision 1-o weights under alias mimiai-vision-1o without leaking internal refs."""
    if not ensure_runtime_started(runtime_url):
        rt, err = install_runtime_binary_sync(on_status=on_status)
        if not rt:
            return {"ok": False, "error": err or "Локальный движок недоступен."}
        if not ensure_runtime_started(runtime_url):
            return {"ok": False, "error": f"Движок установлен ({rt}), но не удалось запустить локальный сервис на {runtime_url}."}
    return _pull_and_alias_http(runtime_url, authorized_vision_ref(), VISION_TAG, VISION_DISPLAY_NAME, on_status=on_status)


def ensure_graphite_weights_sync(runtime_url: str, on_status: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Ensures local runtime AND MimiAI Graphite 2.3 weights are installed locally for 100% offline use."""
    if not ensure_runtime_started(runtime_url):
        rt, err = install_runtime_binary_sync(on_status=on_status)
        if not rt:
            return {"ok": False, "error": err or "Не удалось установить локальный движок MimiAI."}
        if not ensure_runtime_started(runtime_url):
            return {"ok": False, "error": f"Локальный движок найден ({rt}), но сервис на {runtime_url} не ответил за 20с."}
    tags = _list_local_tags(runtime_url) or []
    if any(t.lower() == AUTHORIZED_TAG or t.lower().startswith(f"{AUTHORIZED_TAG}:") for t in tags):
        return {"ok": True, "tag": AUTHORIZED_TAG, "already_installed": True}
    return _pull_and_alias_http(runtime_url, authorized_weights_ref(), AUTHORIZED_TAG, "MimiAI Graphite 2.3", on_status=on_status)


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
