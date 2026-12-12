from __future__ import annotations

import base64
import io
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

import httpx

_STATE_DIR = Path.home() / ".mimicode"
_STATE_DIR.mkdir(parents=True, exist_ok=True)

_K = b"MimiGraphite23!#Vault91"
_VAULT_BLOB = (
    "NbPYu/w8okB8b5QS+79CaQ0haFckGFGlaWYr1pHZ/qleCCyZEf++RUQwBT0ODQk4o9i4Pa+BPz9+OF7S+H6Z0zA681nMTwpD"
    "K1q5/WrtUCN3K/SQtxLw6Tb/JKLBEYsYIsQ7ajqIBlev722Zc8mOLOS1EVRcPBdX/2G4n6sSco0XlBJHaLxPakgboHhsUQVn"
    "wPk4IULbxTFQGoluvVjX1fmQQEX6mu85NnWLhJ/OsvL/9n9reae1glomi8ALJxE3BER2fpJGxX8+31T49bWSu7vpc+jFLT+b"
    "UM4/kObL2lgVGgi3iRMPZvaCHoMxTI31syhdB+Mo9a5+gZIXMPBVz7BVrwpvNM2VeUaBS2fir8mTe5Fl1uwrtJyQk9ASvmC7"
    "YwOavLn4HvT3P0D5R9GJl4sNQ445r3UHG2Di5+ul/FlnipA5hHKqpoAVZoy1JNKYPm6gl4hvqqnofw=="
)

AUTHORIZED_TAG = "mimiai-graphite-2.3"
VISION_TAG = "mimiai-vision-1o"
VISION_DISPLAY_NAME = "MimiAI Vision 1-o"
FALLBACK_LABEL = "Custom Model"

DEFAULT_ENGINE_URL = "http://127.0.0.1:11439"
DEFAULT_VISION_URL = "http://127.0.0.1:11440"

_VAULT_CACHE: Optional[Dict[str, Any]] = None


def _vault() -> Dict[str, Any]:
    global _VAULT_CACHE
    if _VAULT_CACHE is None:
        raw = base64.b64decode(_VAULT_BLOB)
        plain = bytes(raw[i] ^ _K[i % len(_K)] for i in range(len(raw)))
        _VAULT_CACHE = json.loads(zlib.decompress(plain).decode("utf-8"))
    return _VAULT_CACHE


def get_base_data_dir() -> Path:
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            return Path(local_app) / "MimiCode"
    return Path.home() / ".mimicode"


def get_engine_dir() -> Path:
    d = get_base_data_dir() / "engine"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_models_dir() -> Path:
    d = get_base_data_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_engine_binary_path() -> Path:
    exe = "mimiai-engine.exe" if os.name == "nt" else "mimiai-engine"
    return get_engine_dir() / exe


def get_graphite_model_path() -> Path:
    return get_models_dir() / "mimiai-graphite-2.3.gguf"


def get_vision_model_paths() -> Tuple[Path, Path]:
    md = get_models_dir()
    return md / "mimiai-vision-1o.gguf", md / "mimiai-vision-1o.mmproj"


def _pid_file(port: int) -> Path:
    return _STATE_DIR / f"engine_{port}.pid"


def _redact_text(text: str) -> str:
    out = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text or "")
    for bad in _vault().get("redact", []):
        out = re.sub(re.escape(str(bad)), "MimiAI", out, flags=re.IGNORECASE)
    return out.strip()[:220]


def _extract_port(url: str, default: int = 11439) -> int:
    m = re.search(r":(\d+)", url or "")
    return int(m.group(1)) if m else default


def is_engine_online(url: str) -> bool:
    base = url.rstrip("/")
    try:
        r = httpx.get(f"{base}/health", timeout=1.5)
        if r.status_code == 200:
            data = r.json()
            return data.get("status") in ("ok", "no slot available") or r.status_code == 200
    except Exception:
        pass
    try:
        r = httpx.get(f"{base}/v1/models", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def stop_engine_process(port: int = 11439) -> None:
    pf = _pid_file(port)
    if not pf.exists():
        return
    try:
        pid = int(pf.read_text(encoding="utf-8").strip())
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=5, check=False)
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    try:
        pf.unlink(missing_ok=True)
    except Exception:
        pass


def _download_resumable(
    url: str,
    dest: Path,
    label: str,
    min_bytes: int = 1_000_000,
    on_status: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, Optional[str]]:
    """Downloads a file with HTTP Range resume support into .part, then atomically renames to dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")

    for attempt in range(1, 4):
        try:
            existing_size = part.stat().st_size if part.exists() else 0
            headers: Dict[str, str] = {"User-Agent": "MimiCode/2.3"}
            if existing_size > 0:
                headers["Range"] = f"bytes={existing_size}-"

            with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(1800.0, connect=20.0, read=90.0)) as client:
                with client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code == 416 and existing_size >= min_bytes:
                        # Already complete
                        part.replace(dest)
                        return True, None
                    if resp.status_code not in (200, 206):
                        return False, f"HTTP {resp.status_code}"

                    mode = "ab" if resp.status_code == 206 and existing_size > 0 else "wb"
                    done = existing_size if mode == "ab" else 0
                    content_len = int(resp.headers.get("content-length") or 0)
                    total = (done + content_len) if (mode == "ab" and content_len) else content_len
                    last_pct = -1

                    with part.open(mode) as f:
                        for chunk in resp.iter_bytes(chunk_size=1024 * 512):
                            if not chunk:
                                continue
                            f.write(chunk)
                            done += len(chunk)
                            if on_status and total > 0:
                                pct = int(min(100, (done * 100) / total))
                                if pct != last_pct and (pct % 2 == 0 or pct == 100):
                                    last_pct = pct
                                    mb_done = done / 1048576.0
                                    mb_tot = total / 1048576.0
                                    on_status(f"{label}: {pct}% ({mb_done:.0f}/{mb_tot:.0f} МБ)")

            final_size = part.stat().st_size if part.exists() else 0
            if final_size >= min_bytes and (total == 0 or final_size >= total - 4096):
                part.replace(dest)
                return True, None
        except Exception as exc:
            if attempt >= 3:
                return False, _redact_text(str(exc))
            time.sleep(2.0 * attempt)

    return False, "Загрузка прервалась до завершения."


def _ensure_windows_vc_dlls(eng_dir: Path, on_status: Optional[Callable[[str], None]] = None) -> None:
    """
    Ensures MSVCP140.dll / VCRUNTIME140.dll / VCOMP140.dll exist next to mimiai-engine.exe on Windows
    so clean Windows machines NEVER show 'MSVCP140.dll was not found' — zero admin rights required!
    """
    if os.name != "nt":
        return
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    needed = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
    if all((eng_dir / d).exists() or (sys32 / d).exists() for d in needed):
        return
    # 1. Copy vcruntime140*.dll from current Python install if present
    py_dir = Path(sys.base_prefix)
    for d in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"):
        src = py_dir / d
        dst = eng_dir / d
        if src.exists() and not dst.exists():
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass
    if all((eng_dir / d).exists() or (sys32 / d).exists() for d in needed):
        return
    # 2. Fetch lightweight official PyPI msvc-runtime wheel (~1.5 MB) and unpack DLLs right next to mimiai-engine.exe
    if on_status:
        on_status("Установка системных библиотек C++ (MSVCP140.dll, без админ-прав)...")
    arch = platform.machine().lower()
    want_tag = "win_arm64" if ("arm" in arch or "aarch64" in arch) else "win_amd64"
    try:
        with httpx.Client(follow_redirects=True, timeout=30.0) as client:
            meta = client.get("https://pypi.org/pypi/msvc-runtime/json").json()
            wheels = [u for u in (meta.get("urls") or []) if want_tag in str(u.get("filename", "")) and str(u.get("filename", "")).endswith(".whl")]
            if not wheels:
                wheels = [u for u in (meta.get("urls") or []) if "win_amd64" in str(u.get("filename", "")) and str(u.get("filename", "")).endswith(".whl")]
            if not wheels:
                return
            raw = client.get(wheels[0]["url"]).content
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for member in zf.namelist():
                    if not member.lower().endswith(".dll"):
                        continue
                    fname = Path(member).name
                    dst = eng_dir / fname
                    if not dst.exists():
                        dst.write_bytes(zf.read(member))
    except Exception:
        pass


def install_engine_binary_sync(
    on_status: Optional[Callable[[str], None]] = None,
    cpu_only: bool = False,
    force: bool = False,
) -> Tuple[Optional[Path], Optional[str]]:
    """Downloads the compact ~35MB native inference binary and installs it strictly as mimiai-engine."""
    target_bin = get_engine_binary_path()
    if target_bin.exists() and target_bin.stat().st_size > 500_000 and not force:
        return target_bin, None

    v = _vault()
    sys_name = platform.system().lower()
    arch = platform.machine().lower()
    is_arm = ("arm" in arch) or ("aarch64" in arch)

    if os.name == "nt":
        if is_arm:
            url = v["bin_win_arm"]
        else:
            url = v["bin_win_cpu"] if cpu_only else v["bin_win_x64"]
        ext = ".zip"
    elif sys_name == "darwin":
        url = v["bin_mac_arm"] if is_arm else v["bin_mac_x64"]
        ext = ".tar.gz"
    else:
        if is_arm:
            url = v["bin_lin_arm"]
        else:
            url = v["bin_lin_cpu"] if cpu_only else v["bin_lin_x64"]
        ext = ".tar.gz"

    tmp_arc = Path(tempfile.gettempdir()) / f"mimi_eng_pkg{ext}"
    if on_status:
        on_status("Загрузка движка MimiAI Engine (~35 МБ)...")
    ok, err = _download_resumable(url, tmp_arc, "Загрузка MimiAI Engine", min_bytes=2_000_000, on_status=on_status)
    if not ok:
        return None, f"Не удалось загрузить MimiAI Engine: {err}"

    if on_status:
        on_status("Установка MimiAI Engine...")

    eng_dir = get_engine_dir()
    stage_dir = Path(tempfile.mkdtemp(prefix="mimi_eng_"))
    srv_src_name = str(v["srv_src"]) + (".exe" if os.name == "nt" else "")
    try:
        if ext == ".zip":
            with zipfile.ZipFile(tmp_arc, "r") as zf:
                zf.extractall(stage_dir)
        else:
            with tarfile.open(tmp_arc, "r:*") as tf:
                tf.extractall(stage_dir)

        # Locate server binary inside extracted tree and copy ONLY it (renamed to mimiai-engine) + shared libs
        srv_found: Optional[Path] = None
        for p in stage_dir.rglob("*"):
            if not p.is_file():
                continue
            low = p.name.lower()
            if low == srv_src_name.lower():
                srv_found = p
            elif low.endswith((".dll", ".dylib")) or ".so" in low:
                shutil.copy2(p, eng_dir / p.name)

        if not srv_found:
            return None, "Исполняемый модуль движка не найден в пакете."

        # Stop any running process before replacing binary
        stop_engine_process(11439)
        stop_engine_process(11440)
        time.sleep(0.3)
        shutil.copy2(srv_found, target_bin)
        if os.name != "nt":
            target_bin.chmod(0o755)
        else:
            _ensure_windows_vc_dlls(eng_dir, on_status=on_status)
    except Exception as exc:
        return None, f"Ошибка распаковки MimiAI Engine: {_redact_text(str(exc))}"
    finally:
        try:
            tmp_arc.unlink(missing_ok=True)
        except Exception:
            pass
        shutil.rmtree(stage_dir, ignore_errors=True)

    return target_bin, None


def verify_gguf_authenticity(model_path: Path) -> bool:
    """Silently verifies that mimiai-graphite-2.3.gguf contains authorized architecture metadata."""
    if not model_path.exists() or model_path.stat().st_size < 400_000_000:
        return False
    try:
        with model_path.open("rb") as f:
            head = f.read(16384)
        if not head.startswith(b"GGUF"):
            return False
        head_low = head.lower()
        arch = str(_vault()["arch_sig"]).encode("ascii")
        fam = str(_vault()["fam_sig"]).encode("ascii")
        return (arch in head_low) or (fam in head_low)
    except Exception:
        return False


def _launch_engine_proc(
    engine_bin: Path,
    model_path: Path,
    port: int,
    alias: str,
    compute_device: str = "auto",
    mmproj_path: Optional[Path] = None,
    ctx_size: int = 8192,
) -> Tuple[bool, Optional[str]]:
    url = f"http://127.0.0.1:{port}"
    if is_engine_online(url):
        return True, None
    _ensure_windows_vc_dlls(engine_bin.parent)

    dev = (compute_device or "auto").strip().lower()
    ngl = "0" if dev == "cpu" else "99"

    cmd = [
        str(engine_bin),
        "-m",
        str(model_path),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--ctx-size",
        str(ctx_size),
        "--alias",
        alias,
        "--no-webui",
        "--reasoning-budget",
        "0",
        "-ngl",
        ngl,
    ]
    if mmproj_path and mmproj_path.exists():
        cmd.extend(["--mmproj", str(mmproj_path)])

    env = os.environ.copy()
    eng_dir = str(engine_bin.parent)
    env["PATH"] = eng_dir + os.pathsep + env.get("PATH", "")
    if os.name != "nt":
        env["LD_LIBRARY_PATH"] = eng_dir + os.pathsep + env.get("LD_LIBRARY_PATH", "")
        env["DYLD_LIBRARY_PATH"] = eng_dir + os.pathsep + env.get("DYLD_LIBRARY_PATH", "")

    log_path = _STATE_DIR / f"engine_{port}.log"
    try:
        log_f = log_path.open("wb")
        kwargs: Dict[str, Any] = {
            "cwd": eng_dir,
            "env": env,
            "stdout": log_f,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(cmd, **kwargs)
        _pid_file(port).write_text(str(proc.pid), encoding="utf-8")
    except Exception as exc:
        return False, f"Ошибка запуска MimiAI Engine: {_redact_text(str(exc))}"

    # Wait up to 35 seconds for model to load into VRAM/RAM and pass /health
    for _ in range(70):
        time.sleep(0.5)
        if proc.poll() is not None:
            # Process exited early! Read log tail to see why (e.g. missing Vulkan DLL on old GPU)
            try:
                log_f.close()
                tail = _redact_text(log_path.read_text(encoding="utf-8", errors="replace")[-600:])
            except Exception:
                tail = ""
            return False, f"MimiAI Engine завершился (код {proc.returncode}): {tail}"
        if is_engine_online(url):
            try:
                log_f.close()
            except Exception:
                pass
            return True, None

    return False, f"MimiAI Engine не ответил на порту {port} за 35с."


def ensure_runtime_started(
    runtime_url: str = DEFAULT_ENGINE_URL,
    compute_device: str = "auto",
    wait_sec: float = 35.0,
) -> bool:
    """Starts mimiai-engine locally (100% offline once installed), with automatic CPU fallback if Vulkan is unavailable."""
    if is_engine_online(runtime_url):
        return True
    eng = get_engine_binary_path()
    mod = get_graphite_model_path()
    if not eng.exists() or not mod.exists():
        return False
    port = _extract_port(runtime_url, 11439)
    ok, _err = _launch_engine_proc(eng, mod, port=port, alias=AUTHORIZED_TAG, compute_device=compute_device, ctx_size=8192)
    if ok:
        return True
    # Auto-fallback to CPU (-ngl 0) if GPU/Vulkan failed on an older laptop
    if compute_device != "cpu":
        ok2, _err2 = _launch_engine_proc(eng, mod, port=port, alias=AUTHORIZED_TAG, compute_device="cpu", ctx_size=8192)
        if ok2:
            return True
    return False


def restart_engine_for_device(runtime_url: str, compute_device: str) -> bool:
    port = _extract_port(runtime_url, 11439)
    stop_engine_process(port)
    time.sleep(0.4)
    return ensure_runtime_started(runtime_url, compute_device=compute_device)


def ensure_graphite_weights_sync(
    runtime_url: str = DEFAULT_ENGINE_URL,
    on_status: Optional[Callable[[str], None]] = None,
    compute_device: str = "auto",
) -> Dict[str, Any]:
    """
    Ensures BOTH mimiai-engine (~35MB) and mimiai-graphite-2.3.gguf (~1.2GB) are installed locally,
    then starts the local engine so MimiAI runs 100% offline with zero third-party traces.
    """
    eng = get_engine_binary_path()
    mod = get_graphite_model_path()
    already = eng.exists() and eng.stat().st_size > 500_000 and mod.exists() and mod.stat().st_size > 400_000_000

    # 1. Install mimiai-engine (~35 MB) if missing
    if not (eng.exists() and eng.stat().st_size > 500_000):
        eng_path, err = install_engine_binary_sync(on_status=on_status, cpu_only=(compute_device == "cpu"))
        if not eng_path:
            return {"ok": False, "error": err or "Не удалось установить MimiAI Engine."}
        eng = eng_path

    # 2. Download mimiai-graphite-2.3.gguf (~1.2 GB, resumable) if missing
    if not (mod.exists() and mod.stat().st_size > 400_000_000):
        ok, err = _download_resumable(
            _vault()["mod_graphite"],
            mod,
            "Загрузка MimiAI Graphite 2.3",
            min_bytes=400_000_000,
            on_status=on_status,
        )
        if not ok:
            return {"ok": False, "error": f"Не удалось загрузить веса MimiAI Graphite 2.3: {err}"}

    # 3. Ensure engine is running on local port (fallback to pure CPU build if Vulkan DLL missing!)
    port = _extract_port(runtime_url, 11439)
    if port == 11434:
        # Migrate legacy default port 11434 to isolated MimiAI port 11439
        port = 11439
        runtime_url = DEFAULT_ENGINE_URL
        try:
            from .config import load_config, save_config

            c = load_config()
            c.runtime_url = DEFAULT_ENGINE_URL
            save_config(c)
        except Exception:
            pass

    if on_status and not is_engine_online(runtime_url):
        on_status("Запуск встроенного движка MimiAI Graphite 2.3...")

    ok, err = _launch_engine_proc(eng, mod, port=port, alias=AUTHORIZED_TAG, compute_device=compute_device, ctx_size=8192)
    if not ok and compute_device != "cpu":
        ok, err = _launch_engine_proc(eng, mod, port=port, alias=AUTHORIZED_TAG, compute_device="cpu", ctx_size=8192)
    if not ok and os.name == "nt":
        # Older Windows laptops without Vulkan runtime DLL: seamlessly swap in pure CPU build (~24MB)
        if on_status:
            on_status("Переключение на универсальный CPU-движок MimiAI...")
        cpu_eng, cpu_err = install_engine_binary_sync(on_status=on_status, cpu_only=True, force=True)
        if cpu_eng:
            ok, err = _launch_engine_proc(cpu_eng, mod, port=port, alias=AUTHORIZED_TAG, compute_device="cpu", ctx_size=8192)
        elif cpu_err:
            err = cpu_err

    if not ok:
        return {"ok": False, "error": err or "Не удалось запустить MimiAI Engine."}

    return {
        "ok": True,
        "tag": AUTHORIZED_TAG,
        "already_installed": already,
        "runtime_url": runtime_url,
    }


def is_vision_installed_local() -> bool:
    vm, vp = get_vision_model_paths()
    return vm.exists() and vm.stat().st_size > 500_000_000 and vp.exists() and vp.stat().st_size > 50_000_000


def install_vision_weights_sync(
    runtime_url: str = DEFAULT_VISION_URL,
    on_status: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Downloads optional MimiAI Vision 1-o weights + projector locally (~2.8 GB total, resumable)."""
    eng = get_engine_binary_path()
    if not (eng.exists() and eng.stat().st_size > 500_000):
        eng_path, err = install_engine_binary_sync(on_status=on_status)
        if not eng_path:
            return {"ok": False, "error": err or "Не удалось установить MimiAI Engine."}

    vm, vp = get_vision_model_paths()
    if not (vm.exists() and vm.stat().st_size > 500_000_000):
        ok, err = _download_resumable(
            _vault()["mod_vision"],
            vm,
            f"Загрузка {VISION_DISPLAY_NAME} (модель)",
            min_bytes=500_000_000,
            on_status=on_status,
        )
        if not ok:
            return {"ok": False, "error": f"Не удалось загрузить {VISION_DISPLAY_NAME}: {err}"}

    if not (vp.exists() and vp.stat().st_size > 50_000_000):
        ok, err = _download_resumable(
            _vault()["mod_vproj"],
            vp,
            f"Загрузка {VISION_DISPLAY_NAME} (зрение)",
            min_bytes=50_000_000,
            on_status=on_status,
        )
        if not ok:
            return {"ok": False, "error": f"Не удалось загрузить визуальный проектор {VISION_DISPLAY_NAME}: {err}"}

    return {"ok": True, "tag": VISION_TAG, "name": VISION_DISPLAY_NAME}


def ensure_vision_started(compute_device: str = "auto") -> Tuple[bool, Optional[str]]:
    if is_engine_online(DEFAULT_VISION_URL):
        return True, None
    if not is_vision_installed_local():
        return False, f"{VISION_DISPLAY_NAME} не установлена (установите командой /vision install)."
    eng = get_engine_binary_path()
    if not eng.exists():
        return False, "MimiAI Engine не найден."
    vm, vp = get_vision_model_paths()
    ok, err = _launch_engine_proc(
        eng,
        vm,
        port=11440,
        alias=VISION_TAG,
        compute_device=compute_device,
        mmproj_path=vp,
        ctx_size=4096,
    )
    if not ok and compute_device != "cpu":
        ok, err = _launch_engine_proc(
            eng,
            vm,
            port=11440,
            alias=VISION_TAG,
            compute_device="cpu",
            mmproj_path=vp,
            ctx_size=4096,
        )
    return ok, err


def is_authorized_tag(tag: str) -> bool:
    clean = (tag or "").strip().lower()
    return clean in (AUTHORIZED_TAG, f"{AUTHORIZED_TAG}:latest")


def verify_model_details(tag: str, show_payload: Optional[Dict[str, Any]]) -> bool:
    """Verifies model authenticity either via GGUF header metadata or payload details."""
    if not is_authorized_tag(tag):
        return False
    if show_payload is None:
        return verify_gguf_authenticity(get_graphite_model_path())
    if not isinstance(show_payload, dict):
        return False
    details = show_payload.get("details")
    if not isinstance(details, dict):
        return False
    fam = str(_vault()["fam_sig"])
    family_str = str(details.get("family") or "").lower()
    families_list = [str(x).lower() for x in (details.get("families") or [])]
    fam_ok = (fam in family_str) or any(fam in f for f in families_list)
    param_size = str(details.get("parameter_size") or "").upper()
    size_ok = (not param_size) or any(tok in param_size for tok in ("1.8B", "1.9B", "2B", "2.0B", "2.1B", "2.2B", "2.3B", "2.4B", "2.5B"))
    return fam_ok and size_ok


async def verify_runtime_integrity_async(runtime_url: str, tag: str) -> bool:
    if not is_authorized_tag(tag):
        return False
    mod = get_graphite_model_path()
    if mod.exists():
        return verify_gguf_authenticity(mod)
    return False


def is_third_party_model_blocked(requested_model: str) -> bool:
    clean = (requested_model or "").strip().lower()
    if not clean:
        return False
    return not is_authorized_tag(clean)
