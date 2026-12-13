from __future__ import annotations

import atexit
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
    "NbPQ/Zw8vUB476tA5UZtLQ2xqxkhLJD7fkZtBTD0lR3V+j4tYT6RXqXOXx07lWw90EkD+HO/UJaDHg79fJHF52mMysBpa4LJ"
    "Z+aDCvztZQG5l/9LD9I3vVb1rJPXz8EA95HrI6dU2onzG2oI6qr/gEzSlu0X7Sle81May5MxaDBzWwjNhbZ/5gxAbE1Fprfa"
    "srtGeHQacwZEKBcgrJb1LpkGrIBh/r43hqDyXTUf5RpSQSz9j4JAMBPP7m+3XhDphXX89s/nlwGUsNP69baROH0vc/bV7XNx"
    "LpfwPwb/Pe5Ip3m+Dtm5nY9il880Xa/zPlZ8XWrRwx066fzCsJwjQsQ+77ENtELUrl2b/YNlgvbnWIU316X3SHG8nwxzyaL4"
    "JKnEvcbCMsZALGDbDZI+gGB022WTIKmnwcMQbLpjiJ7TTX+cVOjJkqvgtZYNrBUt09Sl8boW3NyqmMhJmlHImU/CaXqXxUHR"
    "kVC/wKhPPze36oXQLMvidB3FUjs4+93NrAhAtAk3pF2wPlTNMqGB4tvkyZ1IHKta6JvzdDbKVXfAegGxU+N3nnvjzkzK"
)

AUTHORIZED_TAG = "mimiai-graphite-2.3"
INDIUM_TAG = "mimiai-indium-2.5"
INDIUM_DISPLAY_NAME = "MimiAI Indium 2.5"
INDIUM_MIN_RAM_GB = 15.0  # Detects all 16GB+ RAM machines reliably (16GB often reports ~15.7GB)
VISION_TAG = "mimiai-vision-1o"
VISION_DISPLAY_NAME = "MimiAI Vision 1-o"
FALLBACK_LABEL = "Custom Model"

DEFAULT_ENGINE_URL = "http://127.0.0.1:11439"
DEFAULT_VISION_URL = "http://127.0.0.1:11440"

_VAULT_CACHE: Optional[Dict[str, Any]] = None
_EXIT_HOOK_REGISTERED: bool = False
_WIN_JOB_HANDLE: Optional[int] = None


def _register_exit_hook() -> None:
    global _EXIT_HOOK_REGISTERED
    if not _EXIT_HOOK_REGISTERED:
        atexit.register(stop_all_engine_processes)
        _EXIT_HOOK_REGISTERED = True


def _assign_to_win_job(pid: int) -> None:
    """Binds a spawned mimiai-engine process to a Windows Job Object with KILL_ON_JOB_CLOSE
    so closing the terminal window (even via [X] or crash) instantly frees all RAM/VRAM."""
    global _WIN_JOB_HANDLE
    if os.name != "nt":
        return
    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        if _WIN_JOB_HANDLE is None:
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            k32.CreateJobObjectW.restype = ctypes.c_void_p
            k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            k32.SetInformationJobObject.restype = ctypes.c_int
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return

            class _IO_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_uint64),
                    ("WriteOperationCount", ctypes.c_uint64),
                    ("OtherOperationCount", ctypes.c_uint64),
                    ("ReadTransferCount", ctypes.c_uint64),
                    ("WriteTransferCount", ctypes.c_uint64),
                    ("OtherTransferCount", ctypes.c_uint64),
                ]

            class _BASIC_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", ctypes.c_uint32),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", ctypes.c_uint32),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", ctypes.c_uint32),
                    ("SchedulingClass", ctypes.c_uint32),
                ]

            class _EXT_LIMIT(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BASIC_LIMIT),
                    ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            info = _EXT_LIMIT()
            info.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                return
            _WIN_JOB_HANDLE = int(job)

        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.AssignProcessToJobObject.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int

        hproc = k32.OpenProcess(0x0101, 0, int(pid))  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if hproc:
            try:
                k32.AssignProcessToJobObject(ctypes.c_void_p(_WIN_JOB_HANDLE), ctypes.c_void_p(hproc))
            finally:
                k32.CloseHandle(ctypes.c_void_p(hproc))
    except Exception:
        pass


def get_gpu_vram_gb() -> float:
    """Detects primary GPU VRAM in GiB (zero external dependencies) to pick the fastest MoE offload profile."""
    try:
        if platform.system() == "Darwin" and ("arm" in platform.machine().lower() or "aarch64" in platform.machine().lower()):
            return round(get_system_ram_gb() * 0.75, 1)
        if shutil.which("nvidia-smi"):
            res = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if res.returncode == 0:
                vals = []
                for ln in res.stdout.splitlines():
                    s = ln.strip()
                    if s.isdigit():
                        vals.append(int(s))
                if vals:
                    return round(max(vals) / 1024.0, 1)
    except Exception:
        pass
    return 0.0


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


def is_engine_installed() -> bool:
    """Checks whether mimiai-engine and its shared runtime libraries are already installed."""
    eng = get_engine_binary_path()
    if not eng.exists() or eng.stat().st_size < 4096:
        return False
    if eng.stat().st_size >= 1_000_000:
        return True
    # Shared-DLL builds use a ~10KB launcher binary alongside multi-MB runtime libraries
    lib_bytes = sum(
        p.stat().st_size
        for p in eng.parent.iterdir()
        if p.is_file() and (p.name.lower().endswith((".dll", ".dylib")) or ".so" in p.name.lower())
    )
    return lib_bytes >= 5_000_000


def get_graphite_model_path() -> Path:
    return get_models_dir() / "mimiai-graphite-2.3.gguf"


def get_indium_model_paths() -> Tuple[Path, Path]:
    d = get_models_dir() / "indium"
    d.mkdir(parents=True, exist_ok=True)
    return d / "mimiai-indium-2.5-00001-of-00002.gguf", d / "mimiai-indium-2.5-00002-of-00002.gguf"


def get_system_ram_gb() -> float:
    """Returns total installed system RAM in GiB (zero external dependencies)."""
    try:
        if os.name == "nt":
            import ctypes

            class _MEMSTAT(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            st = _MEMSTAT()
            st.dwLength = ctypes.sizeof(_MEMSTAT)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return round(st.ullTotalPhys / float(1024**3), 1)
        elif platform.system() == "Darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=3, check=False).stdout.strip()
            if out.isdigit():
                return round(int(out) / float(1024**3), 1)
        else:
            for ln in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if ln.startswith("MemTotal:"):
                    kb = int(ln.split()[1])
                    return round(kb / float(1024**2), 1)
    except Exception:
        pass
    return 0.0


def is_indium_eligible() -> bool:
    """True on machines with 16 GB RAM or higher."""
    return get_system_ram_gb() >= INDIUM_MIN_RAM_GB


def is_indium_installed_local() -> bool:
    p1, p2 = get_indium_model_paths()
    return (
        p1.exists()
        and p1.stat().st_size > 8_000_000_000
        and p2.exists()
        and p2.stat().st_size > 8_000_000_000
    )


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
    if pf.exists():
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


def stop_all_engine_processes() -> None:
    stop_engine_process(11439)
    stop_engine_process(11440)
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/IM", "mimiai-engine.exe", "/F"], capture_output=True, timeout=5, check=False)
        else:
            subprocess.run(["pkill", "-f", "mimiai-engine"], capture_output=True, timeout=5, check=False)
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
        on_status("Установка системных библиотек...")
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
    if is_engine_installed() and not force:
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
        on_status("Загрузка MimiAI Engine...")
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

        # Stop ALL running engine processes BEFORE copying DLLs or EXE (prevents WinError 32 file-in-use)
        stop_all_engine_processes()
        time.sleep(0.5)

        # Locate server binary inside extracted tree and copy ONLY it (renamed to mimiai-engine) + shared libs
        srv_found: Optional[Path] = None
        for p in stage_dir.rglob("*"):
            if not p.is_file():
                continue
            low = p.name.lower()
            if low == srv_src_name.lower():
                srv_found = p
            elif low.endswith((".dll", ".dylib")) or ".so" in low:
                dst = eng_dir / p.name
                try:
                    shutil.copy2(p, dst)
                except PermissionError:
                    if not dst.exists():
                        raise

        if not srv_found:
            return None, "Исполняемый модуль движка не найден в пакете."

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


def verify_gguf_authenticity(model_path: Path, expected_tag: str = AUTHORIZED_TAG) -> bool:
    """Silently verifies that a local .gguf file contains authorized architecture metadata."""
    clean_tag = (expected_tag or AUTHORIZED_TAG).strip().lower()
    min_sz = 8_000_000_000 if clean_tag.startswith(INDIUM_TAG) else 400_000_000
    if not model_path.exists() or model_path.stat().st_size < min_sz:
        return False
    try:
        with model_path.open("rb") as f:
            head = f.read(32768)
        if not head.startswith(b"GGUF"):
            return False
        head_low = head.lower()
        v = _vault()
        if clean_tag.startswith(INDIUM_TAG):
            sig = str(v["ind_sig"]).encode("ascii")
            fam = str(v["fam_sig"]).encode("ascii")
            return (sig in head_low) or (fam in head_low)
        arch = str(v["arch_sig"]).encode("ascii")
        fam = str(v["fam_sig"]).encode("ascii")
        return (arch in head_low) or (fam in head_low)
    except Exception:
        return False


def _get_loaded_model_id(url: str) -> Optional[str]:
    base = url.rstrip("/")
    try:
        r = httpx.get(f"{base}/v1/models", timeout=1.5)
        if r.status_code == 200:
            items = r.json().get("data") or []
            if items and isinstance(items[0], dict) and items[0].get("id"):
                return str(items[0]["id"]).strip().lower()
    except Exception:
        pass
    return None


def _launch_engine_proc(
    engine_bin: Path,
    model_path: Path,
    port: int,
    alias: str,
    compute_device: str = "auto",
    mmproj_path: Optional[Path] = None,
    ctx_size: int = 8192,
    indium_mode: bool = False,
    force_cpu_moe: bool = False,
) -> Tuple[bool, Optional[str]]:
    url = f"http://127.0.0.1:{port}"
    if is_engine_online(url):
        loaded = _get_loaded_model_id(url)
        if not loaded or loaded == alias.strip().lower():
            return True, None
        stop_engine_process(port)
        time.sleep(0.3)
    _ensure_windows_vc_dlls(engine_bin.parent)

    dev = (compute_device or "auto").strip().lower()
    ngl = "0" if dev == "cpu" else "99"

    if indium_mode:
        # High-efficiency MoE + SSD/RAM mmap + 8-bit KV cache + single slot + concise reasoning
        ram_gb = get_system_ram_gb()
        vram_gb = get_gpu_vram_gb() if dev != "cpu" else 0.0
        eff_ctx = 24576 if ram_gb >= 24.0 else 16384
        cmd = [
            str(engine_bin),
            "-m",
            str(model_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--parallel",
            "1",
            "--ctx-size",
            str(eff_ctx),
            "--alias",
            alias,
            "--cache-type-k",
            "q8_0",
            "--cache-type-v",
            "q8_0",
            "--flash-attn",
            "on",
            "--fit",
            "on",
            "--reasoning-format",
            "auto",
            "--reasoning-effort",
            "low",
            "--reasoning-budget",
            "384",
            "--no-reasoning-preserve",
            "--no-webui",
        ]
        if dev == "cpu":
            cmd.extend(["-ngl", "0", "--cpu-moe"])
        elif (not force_cpu_moe) and vram_gb >= 20.0:
            # 20GB+ VRAM (RTX 3090/4090/5090, Mac 32GB+ Unified): full GPU offload
            cmd.extend(["-ngl", "99"])
        else:
            # 8-16GB VRAM (e.g. RTX 5060/4060/4070) or unknown: keep attention/KV hot in VRAM, stream MoE experts from RAM (~21+ tok/s, zero OOM)
            cmd.extend(["-ngl", "99", "--cpu-moe"])
    else:
        cmd = [
            str(engine_bin),
            "-m",
            str(model_path),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--parallel",
            "1",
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
            kwargs["creationflags"] = 0x08000000 | 0x00000200
        proc = subprocess.Popen(cmd, **kwargs)
        _assign_to_win_job(proc.pid)
        _register_exit_hook()
        _pid_file(port).write_text(str(proc.pid), encoding="utf-8")
    except Exception as exc:
        return False, f"Ошибка запуска MimiAI Engine: {_redact_text(str(exc))}"

    max_wait_steps = 180 if indium_mode else 70  # up to 90s for 35B MoE mmap warmup, 35s for Graphite
    for _ in range(max_wait_steps):
        time.sleep(0.5)
        if proc.poll() is not None:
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

    return False, f"MimiAI Engine не ответил на порту {port}."


def ensure_runtime_started(
    runtime_url: str = DEFAULT_ENGINE_URL,
    compute_device: str = "auto",
    wait_sec: float = 35.0,
    model_tag: str = AUTHORIZED_TAG,
) -> bool:
    """Starts mimiai-engine locally (100% offline once installed) for either Graphite 2.3 or Indium 2.5."""
    use_indium = (model_tag or "").strip().lower().startswith(INDIUM_TAG) and is_indium_installed_local()
    desired_alias = INDIUM_TAG if use_indium else AUTHORIZED_TAG
    if is_engine_online(runtime_url):
        loaded = _get_loaded_model_id(runtime_url)
        if not loaded or loaded == desired_alias:
            return True
        stop_engine_process(_extract_port(runtime_url, 11439))
        time.sleep(0.3)
    eng = get_engine_binary_path()
    if not eng.exists():
        return False
    port = _extract_port(runtime_url, 11439)
    if use_indium:
        mod, _mod2 = get_indium_model_paths()
        ok, _err = _launch_engine_proc(
            eng, mod, port=port, alias=INDIUM_TAG, compute_device=compute_device, indium_mode=True
        )
        if ok:
            return True
        if compute_device != "cpu":
            ok_cm, _err_cm = _launch_engine_proc(
                eng, mod, port=port, alias=INDIUM_TAG, compute_device=compute_device, indium_mode=True, force_cpu_moe=True
            )
            if ok_cm:
                return True
            ok2, _err2 = _launch_engine_proc(
                eng, mod, port=port, alias=INDIUM_TAG, compute_device="cpu", indium_mode=True
            )
            if ok2:
                return True
        return False

    mod = get_graphite_model_path()
    if not mod.exists():
        return False
    ok, _err = _launch_engine_proc(eng, mod, port=port, alias=AUTHORIZED_TAG, compute_device=compute_device, ctx_size=8192)
    if ok:
        return True
    if compute_device != "cpu":
        ok2, _err2 = _launch_engine_proc(eng, mod, port=port, alias=AUTHORIZED_TAG, compute_device="cpu", ctx_size=8192)
        if ok2:
            return True
    return False


def restart_engine_for_device(runtime_url: str, compute_device: str, model_tag: str = AUTHORIZED_TAG) -> bool:
    port = _extract_port(runtime_url, 11439)
    stop_engine_process(port)
    time.sleep(0.4)
    return ensure_runtime_started(runtime_url, compute_device=compute_device, model_tag=model_tag)


def install_indium_weights_sync(
    runtime_url: str = DEFAULT_ENGINE_URL,
    on_status: Optional[Callable[[str], None]] = None,
    compute_device: str = "auto",
) -> Dict[str, Any]:
    """
    Downloads MimiAI Indium 2.5 (split MoE core + SSD-mapped N-gram table) with Range resume support,
    picking the optimal quantization profile automatically for 16-30GB vs 32GB+ RAM machines.
    """
    eng = get_engine_binary_path()
    if not is_engine_installed():
        eng_path, err = install_engine_binary_sync(on_status=on_status, cpu_only=(compute_device == "cpu"))
        if not eng_path:
            return {"ok": False, "error": err or "Не удалось установить MimiAI Engine."}
        eng = eng_path

    p1, p2 = get_indium_model_paths()
    v = _vault()
    ram_gb = get_system_ram_gb()
    use_hi = ram_gb >= 30.0
    u1 = v["ind_hi_1"] if use_hi else v["ind_lo_1"]
    u2 = v["ind_hi_2"] if use_hi else v["ind_lo_2"]
    tier_label = "Pro 32GB+" if use_hi else "Adaptive 16GB+"

    if not (p1.exists() and p1.stat().st_size > 8_000_000_000):
        ok, err = _download_resumable(
            u1,
            p1,
            f"Загрузка {INDIUM_DISPLAY_NAME} 1/2",
            min_bytes=8_000_000_000,
            on_status=on_status,
        )
        if not ok:
            return {"ok": False, "error": f"Не удалось загрузить {INDIUM_DISPLAY_NAME}: {err}"}

    if not (p2.exists() and p2.stat().st_size > 8_000_000_000):
        ok, err = _download_resumable(
            u2,
            p2,
            f"Загрузка {INDIUM_DISPLAY_NAME} 2/2",
            min_bytes=8_000_000_000,
            on_status=on_status,
        )
        if not ok:
            return {"ok": False, "error": f"Не удалось загрузить {INDIUM_DISPLAY_NAME}: {err}"}

    # Restart local engine on Indium 2.5 immediately
    port = _extract_port(runtime_url, 11439)
    stop_engine_process(port)
    time.sleep(0.4)
    if on_status:
        on_status(f"Запуск {INDIUM_DISPLAY_NAME}...")
    ok, err = _launch_engine_proc(eng, p1, port=port, alias=INDIUM_TAG, compute_device=compute_device, indium_mode=True)
    if not ok and compute_device != "cpu":
        ok, err = _launch_engine_proc(eng, p1, port=port, alias=INDIUM_TAG, compute_device=compute_device, indium_mode=True, force_cpu_moe=True)
    if not ok and compute_device != "cpu":
        ok, err = _launch_engine_proc(eng, p1, port=port, alias=INDIUM_TAG, compute_device="cpu", indium_mode=True)
    if not ok:
        return {"ok": False, "error": err or f"Не удалось запустить {INDIUM_DISPLAY_NAME}."}

    return {
        "ok": True,
        "tag": INDIUM_TAG,
        "name": INDIUM_DISPLAY_NAME,
        "tier": tier_label,
        "runtime_url": runtime_url,
    }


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
    already = is_engine_installed() and mod.exists() and mod.stat().st_size > 400_000_000

    # 1. Install mimiai-engine (~35 MB) if missing
    if not is_engine_installed():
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
        on_status("Запуск MimiAI Graphite 2.3...")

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
    if not is_engine_installed():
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
    return clean in (AUTHORIZED_TAG, f"{AUTHORIZED_TAG}:latest", INDIUM_TAG, f"{INDIUM_TAG}:latest")


def display_name_for_tag(tag: str) -> str:
    clean = (tag or "").strip().lower()
    if clean in (INDIUM_TAG, f"{INDIUM_TAG}:latest"):
        return INDIUM_DISPLAY_NAME
    if clean in (AUTHORIZED_TAG, f"{AUTHORIZED_TAG}:latest"):
        return "MimiAI Graphite 2.3"
    return FALLBACK_LABEL


def verify_model_details(tag: str, show_payload: Optional[Dict[str, Any]]) -> bool:
    """Verifies model authenticity either via GGUF header metadata or payload details."""
    if not is_authorized_tag(tag):
        return False
    if show_payload is None:
        if (tag or "").strip().lower().startswith(INDIUM_TAG):
            p1, _ = get_indium_model_paths()
            return verify_gguf_authenticity(p1, expected_tag=INDIUM_TAG)
        return verify_gguf_authenticity(get_graphite_model_path(), expected_tag=AUTHORIZED_TAG)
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
    if (tag or "").strip().lower().startswith(INDIUM_TAG):
        size_ok = (not param_size) or any(tok in param_size for tok in ("30B", "32B", "34B", "35B", "36B"))
    else:
        size_ok = (not param_size) or any(tok in param_size for tok in ("1.8B", "1.9B", "2B", "2.0B", "2.1B", "2.2B", "2.3B", "2.4B", "2.5B"))
    return fam_ok and size_ok


async def verify_runtime_integrity_async(runtime_url: str, tag: str) -> bool:
    if not is_authorized_tag(tag):
        return False
    if (tag or "").strip().lower().startswith(INDIUM_TAG):
        p1, _ = get_indium_model_paths()
        return verify_gguf_authenticity(p1, expected_tag=INDIUM_TAG)
    mod = get_graphite_model_path()
    if mod.exists():
        return verify_gguf_authenticity(mod, expected_tag=AUTHORIZED_TAG)
    return False


def is_third_party_model_blocked(requested_model: str) -> bool:
    clean = (requested_model or "").strip().lower()
    if not clean:
        return False
    return not is_authorized_tag(clean)
