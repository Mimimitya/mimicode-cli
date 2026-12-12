from __future__ import annotations

import asyncio
import hashlib
import importlib
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from . import __version__
from . import _rt_codec
from .config import PACKAGE_DIR, STATE_DIR, load_config


def _ensure_graphite_fresh(runtime_url: str, on_status: Any = None, compute_device: str = "auto") -> Dict[str, Any]:
    """Reloads _rt_codec from disk first so newly updated runtime-install logic runs immediately without restart."""
    try:
        mod = importlib.reload(_rt_codec)
    except Exception:
        mod = _rt_codec
    return mod.ensure_graphite_weights_sync(runtime_url, on_status=on_status, compute_device=compute_device)

REPO_OWNER = "Mimimitya"
REPO_NAME = "mimicode-cli"
REPO_BRANCH = "main"
ROOT_DIR = PACKAGE_DIR.parent
SHA_CACHE_PATH = STATE_DIR / "installed_sha.txt"


def _is_git_checkout() -> bool:
    return (ROOT_DIR / ".git").exists()


def _local_git_sha() -> Optional[str]:
    if not _is_git_checkout():
        return None
    try:
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def _get_saved_sha() -> Optional[str]:
    git_sha = _local_git_sha()
    if git_sha:
        return git_sha
    if SHA_CACHE_PATH.exists():
        return SHA_CACHE_PATH.read_text(encoding="utf-8").strip() or None
    return None


def _save_sha(sha: str) -> None:
    SHA_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    SHA_CACHE_PATH.write_text(sha.strip(), encoding="utf-8")


async def check_for_updates(timeout: float = 3.0) -> Dict[str, Any]:
    """
    Non-blocking check against GitHub main branch HEAD.
    Returns {available, local_sha, remote_sha, commit_message, error}.
    """
    local_sha = _get_saved_sha()
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/commits/{REPO_BRANCH}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "MimiCode-Updater"})
            resp.raise_for_status()
            data = resp.json()
            remote_sha = str(data.get("sha", "")).strip()
            msg = str((data.get("commit") or {}).get("message", "")).splitlines()[0].strip()
            available = bool(remote_sha and local_sha != remote_sha)
            return {
                "ok": True,
                "available": available,
                "local_sha": (local_sha or "")[:7],
                "remote_sha": remote_sha[:7],
                "remote_sha_full": remote_sha,
                "commit_message": msg,
                "version": __version__,
                "error": None,
            }
    except Exception as exc:
        return {
            "ok": False,
            "available": False,
            "local_sha": (local_sha or "")[:7],
            "remote_sha": "",
            "commit_message": "",
            "version": __version__,
            "error": str(exc),
        }


def _git_blob_sha(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("utf-8")
    return hashlib.sha1(header + data).hexdigest()


async def apply_incremental_update(on_status: Any = None) -> Dict[str, Any]:
    """
    Performs a true incremental delta update (adds new files, updates modified files,
    removes deleted files — NEVER a full reinstall) and ensures MimiAI Graphite 2.3
    runtime + weights are installed locally for offline execution.
    """
    check = await check_for_updates(timeout=8.0)
    if not check.get("ok"):
        return {"ok": False, "error": f"Не удалось проверить обновления: {check.get('error')}"}
    if not check.get("available"):
        cfg = load_config()
        w_res = await asyncio.to_thread(_ensure_graphite_fresh, cfg.runtime_url, on_status, cfg.compute_device)
        if not w_res.get("ok"):
            return {
                "ok": False,
                "error": f"Код актуален ({check.get('local_sha') or __version__}), но встроенная модель не установилась: {w_res.get('error')}",
            }
        weights_note = (
            " Встроенная модель MimiAI Graphite 2.3 установлена и готова к офлайн-работе."
            if not w_res.get("already_installed")
            else " Встроенная модель MimiAI Graphite 2.3 на месте (офлайн готова)."
        )
        return {
            "ok": True,
            "updated": not bool(w_res.get("already_installed")),
            "added": [],
            "modified": [],
            "removed": [],
            "message": f"Установлена актуальная версия ({check.get('local_sha') or __version__}).{weights_note}",
        }

    # Path A: Local git checkout -> compute exact file delta and fast-forward pull
    if _is_git_checkout():
        try:
            subprocess.run(["git", "fetch", "origin", REPO_BRANCH], cwd=str(ROOT_DIR), capture_output=True, timeout=20, check=True)
            diff_res = subprocess.run(
                ["git", "diff", "--name-status", f"HEAD..origin/{REPO_BRANCH}"],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            added: List[str] = []
            modified: List[str] = []
            removed: List[str] = []
            for line in diff_res.stdout.splitlines():
                parts = line.strip().split("\t")
                if len(parts) < 2:
                    continue
                status, fpath = parts[0][0], parts[-1]
                if status == "A":
                    added.append(fpath)
                elif status == "D":
                    removed.append(fpath)
                else:
                    modified.append(fpath)

            pull_res = subprocess.run(
                ["git", "pull", "--ff-only", "origin", REPO_BRANCH],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if pull_res.returncode != 0:
                return {"ok": False, "error": f"Не удалось применить git-обновление: {pull_res.stderr.strip()}"}

            _save_sha(check["remote_sha_full"])
            cfg = load_config()
            w_res = await asyncio.to_thread(_ensure_graphite_fresh, cfg.runtime_url, on_status, cfg.compute_device)
            if not w_res.get("ok"):
                w_note = f" (Внимание: модель не установилась — {w_res.get('error')})"
            elif not w_res.get("already_installed"):
                w_note = " + установлена встроенная модель MimiAI Graphite 2.3 (офлайн готова)."
            else:
                w_note = ""
            return {
                "ok": True,
                "updated": True,
                "mode": "git-delta",
                "remote_sha": check["remote_sha"],
                "commit_message": check["commit_message"],
                "added": added,
                "modified": modified,
                "removed": removed,
                "message": f"Обновлено до {check['remote_sha']} (+{len(added)} / ~{len(modified)} / -{len(removed)} файлов){w_note}",
            }
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка git-обновления: {exc}"}

    # Path B: Installed pip package (no .git) -> GitHub Tree SHA delta sync strictly on `mimicode/`
    tree_url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/git/trees/{REPO_BRANCH}?recursive=1"
    raw_base = f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/{REPO_BRANCH}"
    added = []
    modified = []
    removed = []

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(tree_url, headers={"Accept": "application/vnd.github+json", "User-Agent": "MimiCode-Updater"})
            resp.raise_for_status()
            tree = resp.json().get("tree", [])

            remote_pkg_files: Dict[str, str] = {}
            for item in tree:
                if item.get("type") != "blob":
                    continue
                p = str(item.get("path", ""))
                if p.startswith("mimicode/") and "__pycache__" not in p:
                    rel = p[len("mimicode/") :]
                    remote_pkg_files[rel] = str(item.get("sha", ""))

            # 1. Add or update only files whose git blob SHA differs
            for rel, remote_blob_sha in remote_pkg_files.items():
                local_file = PACKAGE_DIR / rel
                needs_download = False
                is_new = not local_file.exists()
                if is_new:
                    needs_download = True
                else:
                    local_bytes = local_file.read_bytes()
                    if _git_blob_sha(local_bytes) != remote_blob_sha:
                        # Also check LF-normalized SHA on Windows
                        lf_bytes = local_bytes.replace(b"\r\n", b"\n")
                        if _git_blob_sha(lf_bytes) != remote_blob_sha:
                            needs_download = True

                if needs_download:
                    f_resp = await client.get(f"{raw_base}/mimicode/{rel}", headers={"User-Agent": "MimiCode-Updater"})
                    f_resp.raise_for_status()
                    local_file.parent.mkdir(parents=True, exist_ok=True)
                    local_file.write_bytes(f_resp.content)
                    if is_new:
                        added.append(f"mimicode/{rel}")
                    else:
                        modified.append(f"mimicode/{rel}")

            # 2. Remove local files that were deleted in remote repo
            for local_file in list(PACKAGE_DIR.rglob("*")):
                if not local_file.is_file() or "__pycache__" in local_file.parts:
                    continue
                rel = str(local_file.relative_to(PACKAGE_DIR)).replace("\\", "/")
                if rel not in remote_pkg_files:
                    local_file.unlink(missing_ok=True)
                    removed.append(f"mimicode/{rel}")

        _save_sha(check["remote_sha_full"])
        cfg = load_config()
        w_res = await asyncio.to_thread(_ensure_graphite_fresh, cfg.runtime_url, on_status, cfg.compute_device)
        if not w_res.get("ok"):
            w_note = f" (Внимание: модель не установилась — {w_res.get('error')})"
        elif not w_res.get("already_installed"):
            w_note = " + установлена встроенная модель MimiAI Graphite 2.3 (офлайн готова)."
        else:
            w_note = ""
        return {
            "ok": True,
            "updated": True,
            "mode": "delta-sync",
            "remote_sha": check["remote_sha"],
            "commit_message": check["commit_message"],
            "added": added,
            "modified": modified,
            "removed": removed,
            "message": f"Обновлено до {check['remote_sha']} (+{len(added)} / ~{len(modified)} / -{len(removed)} файлов){w_note}",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Ошибка дельта-обновления: {exc}"}
