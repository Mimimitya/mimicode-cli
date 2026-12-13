from __future__ import annotations

import asyncio
import difflib
import fnmatch
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import CLIConfig
from .context_store import ContextStore
from .engine import GraphiteEngine, estimate_tokens
from .native_bridge import native_list_files, native_search_code, native_tolerant_replace

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next"}


@dataclass
class PendingPatch:
    patch_id: str
    action: str
    file: str
    explanation: str
    diff: str
    place: Optional[str] = None
    replacement: Optional[str] = None
    content: Optional[str] = None
    status: str = "pending"
    error: Optional[str] = None
    _event: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "patch_id": self.patch_id,
            "action": self.action,
            "file": self.file,
            "explanation": self.explanation,
            "diff": self.diff,
            "status": self.status,
            "error": self.error,
        }


def _tolerant_replace(original: str, place: str, replacement: str) -> Tuple[Optional[str], Optional[str]]:
    native_res = native_tolerant_replace(original, place, replacement)
    if native_res is not None:
        if native_res.get("ok") and isinstance(native_res.get("updated"), str):
            return native_res["updated"], None
        return None, str(native_res.get("error") or "Фрагмент <<<PLACE>>> не найден в файле.")
    if not place:
        return None, "Пустой блок <<<PLACE>>>"
    if place in original:
        return original.replace(place, replacement, 1), None
    orig_lf = original.replace("\r\n", "\n")
    place_lf = place.replace("\r\n", "\n")
    repl_lf = replacement.replace("\r\n", "\n")
    if place_lf in orig_lf:
        return orig_lf.replace(place_lf, repl_lf, 1), None

    orig_lines = orig_lf.splitlines()
    place_lines = [ln.strip() for ln in place_lf.splitlines() if ln.strip()]
    if not place_lines:
        return None, "Блок <<<PLACE>>> не содержит значимых строк"
    non_empty = [(idx, ln.strip()) for idx, ln in enumerate(orig_lines) if ln.strip()]
    plen = len(place_lines)
    for i in range(len(non_empty) - plen + 1):
        if [non_empty[i + j][1] for j in range(plen)] == place_lines:
            start_idx = non_empty[i][0]
            end_idx = non_empty[i + plen - 1][0]
            new_lines = orig_lines[:start_idx] + repl_lf.splitlines() + orig_lines[end_idx + 1 :]
            return "\n".join(new_lines) + ("\n" if orig_lf.endswith("\n") else ""), None
    return None, "Фрагмент <<<PLACE>>> не найден в файле."


class WorkspaceTools:
    def __init__(self, engine: GraphiteEngine, context_store: ContextStore) -> None:
        self.engine = engine
        self.context_store = context_store
        self.pending_patches: Dict[str, PendingPatch] = {}
        self.remote: Any = None  # Optional RemoteClient connected via /remote <code>

    def _resolve_path(self, cfg: CLIConfig, rel_or_abs: str) -> Tuple[Path, str]:
        ws = Path(cfg.workspace_path).resolve()
        cleaned = (rel_or_abs or ".").strip().lstrip("/\\") or "."
        cand = Path(rel_or_abs)
        target = cand.resolve() if cand.is_absolute() else (ws / cleaned).resolve()
        try:
            rel = str(target.relative_to(ws)).replace("\\", "/")
        except ValueError:
            raise PermissionError(f"Доступ за пределы проекта запрещен: {rel_or_abs}")
        return target, rel

    def list_files(self, cfg: CLIConfig, subpath: str = ".", max_entries: int = 120) -> Dict[str, Any]:
        if self.remote is not None:
            return self.remote.call_sync("list_files", {"path": subpath, "max_entries": max_entries})
        native_res = native_list_files(cfg.workspace_path, subpath, max_entries)
        if native_res and native_res.get("ok"):
            return native_res
        try:
            target, rel = self._resolve_path(cfg, subpath)
            if not target.exists():
                return {"ok": False, "error": f"Путь не найден: {subpath}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        ws = Path(cfg.workspace_path).resolve()
        entries: List[Dict[str, Any]] = []
        for root, dirs, files in os.walk(target):
            dirs[:] = sorted([d for d in dirs if d not in SKIP_DIRS])
            for fname in sorted(files):
                fpath = Path(root) / fname
                try:
                    entries.append({"path": str(fpath.relative_to(ws)).replace("\\", "/"), "size": fpath.stat().st_size})
                except Exception:
                    continue
                if len(entries) >= max_entries:
                    return {"ok": True, "root": rel, "files": entries, "truncated": True}
        return {"ok": True, "root": rel, "files": entries, "truncated": False}

    async def read_file(self, cfg: CLIConfig, file_path: str, lines: Optional[List[int]] = None) -> Dict[str, Any]:
        if self.remote is not None:
            return await self.remote.call_async("read_file", {"file": file_path, "lines": lines})
        try:
            target, rel = self._resolve_path(cfg, file_path)
            if not target.exists() or not target.is_file():
                return {"ok": False, "error": f"Файл не найден: {file_path}"}
            raw_text = target.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

        all_lines = raw_text.splitlines()
        total = len(all_lines)
        if lines and len(lines) >= 2:
            start = max(1, int(lines[0]))
            end = min(total, int(lines[1]))
            if end - start + 1 > cfg.max_read_lines:
                end = start + cfg.max_read_lines - 1
            numbered = "\n".join(f"{start + i}: {ln}" for i, ln in enumerate(all_lines[start - 1 : end]))
            return {"ok": True, "mode": "range", "file": rel, "total_lines": total, "content": numbered}

        toks = estimate_tokens(raw_text)
        if toks < cfg.max_file_raw_tokens:
            numbered = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(all_lines))
            return {"ok": True, "mode": "raw", "file": rel, "total_lines": total, "content": numbered}

        region_map = await self.engine.index_large_file(cfg, rel, raw_text)
        return {
            "ok": True,
            "mode": "graphite_index",
            "file": rel,
            "total_lines": total,
            "content": f"[SYSTEM: FILE TOO LARGE ({toks} tokens). GRAPHITE 2.3 INDEX MAP FOR {rel}]\n{region_map}",
        }

    def search_code(self, cfg: CLIConfig, query: str, glob: Optional[str] = None, max_matches: int = 60) -> Dict[str, Any]:
        if self.remote is not None:
            return self.remote.call_sync("search_code", {"query": query, "glob": glob, "max_matches": max_matches})
        native_res = native_search_code(cfg.workspace_path, query, glob or "", max_matches)
        if native_res and native_res.get("ok"):
            return native_res
        ws = Path(cfg.workspace_path).resolve()
        if shutil.which("rg"):
            cmd = ["rg", "-n", "--no-heading", "--color", "never", "-m", "10", query, str(ws)]
            if glob:
                cmd.extend(["-g", glob])
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
                ws_prefix = str(ws) + os.sep
                lines = [
                    (ln[len(ws_prefix):].replace("\\", "/") if ln.startswith(ws_prefix) else ln)
                    for ln in res.stdout.splitlines() if ln.strip()
                ][:max_matches]
                return {"ok": True, "engine": "ripgrep", "matches": lines, "count": len(lines)}
            except Exception:
                pass
        matches: List[str] = []
        try:
            rx = re.compile(query, re.IGNORECASE)
        except re.error:
            rx = re.compile(re.escape(query), re.IGNORECASE)
        for root, dirs, files in os.walk(ws):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for fname in files:
                if glob and not fnmatch.fnmatch(fname, glob):
                    continue
                fpath = Path(root) / fname
                try:
                    if fpath.stat().st_size > 1_000_000:
                        continue
                    content = fpath.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    continue
                rel = str(fpath.relative_to(ws)).replace("\\", "/")
                for idx, ln in enumerate(content.splitlines(), start=1):
                    if rx.search(ln):
                        matches.append(f"{rel}:{idx}: {ln.strip()[:160]}")
                        if len(matches) >= max_matches:
                            return {"ok": True, "engine": "python", "matches": matches, "count": len(matches)}
        return {"ok": True, "engine": "python", "matches": matches, "count": len(matches)}

    async def run_command(self, cfg: CLIConfig, command: str) -> Dict[str, Any]:
        if self.remote is not None:
            return await self.remote.call_async("run_command", {"command": command, "timeout": cfg.command_timeout_sec})
        ws = Path(cfg.workspace_path).resolve()
        try:
            proc = await asyncio.create_subprocess_shell(
                command, cwd=str(ws), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
            )
            try:
                stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=float(cfg.command_timeout_sec))
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
                return {"ok": False, "exit_code": -1, "output": f"[TIMEOUT: {cfg.command_timeout_sec}s]"}
            raw_out = stdout_bytes.decode("utf-8", errors="replace")
            lines = raw_out.splitlines()
            truncated = len(lines) > 60
            out = "\n".join(lines[:20] + [f"... [обрезано {len(lines) - 60} строк] ..."] + lines[-40:]) if truncated else raw_out
            return {"ok": proc.returncode == 0, "exit_code": proc.returncode, "truncated": truncated, "output": out.strip() or "(пустой вывод)"}
        except Exception as exc:
            return {"ok": False, "exit_code": -1, "output": f"Ошибка: {exc}"}

    async def apply_or_queue_change(self, cfg: CLIConfig, file_path: str, explanation: str, place: str, replacement: str) -> Dict[str, Any]:
        if self.remote is not None:
            return await self.remote.call_async(
                "add_change",
                {"file": file_path, "explanation": explanation, "place": place, "replacement": replacement},
            )
        try:
            target, rel = self._resolve_path(cfg, file_path)
            if not target.exists():
                return {"ok": False, "error": f"Файл не найден: {file_path}"}
            original = target.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        updated, err = _tolerant_replace(original, place, replacement)
        if err or updated is None:
            return {"ok": False, "error": f"{err} ({rel})"}
        diff_text = "".join(difflib.unified_diff(original.splitlines(keepends=True), updated.splitlines(keepends=True), fromfile=f"a/{rel}", tofile=f"b/{rel}", n=2))
        if cfg.permission_mode == "ASK_MODE":
            pid = f"patch_{uuid.uuid4().hex[:8]}"
            patch = PendingPatch(pid, "add_change", rel, explanation, diff_text, place=place, replacement=replacement)
            self.pending_patches[pid] = patch
            return {"ok": True, "status": "pending_approval", "patch": patch.to_public_dict(), "patch_obj": patch}
        target.write_text(updated, encoding="utf-8")
        return {"ok": True, "status": "applied", "file": rel, "bytes": target.stat().st_size, "explanation": explanation, "diff": diff_text}

    async def apply_or_queue_create(self, cfg: CLIConfig, file_path: str, explanation: str, content: str) -> Dict[str, Any]:
        if not content:
            return {"ok": False, "error": f"Пустое содержимое для {file_path}"}
        if self.remote is not None:
            return await self.remote.call_async(
                "create_file",
                {"file": file_path, "explanation": explanation, "content": content},
            )
        try:
            target, rel = self._resolve_path(cfg, file_path)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if target.exists() and target.stat().st_size > 0:
            line_cnt = len(target.read_text(encoding="utf-8", errors="replace").splitlines())
            return {
                "ok": False,
                "error": (
                    f"Файл {rel} УЖЕ СУЩЕСТВУЕТ ({line_cnt} строк). "
                    "Запрещено переписывать существующий файл с нуля через create_file! "
                    "Сначала вызови read_file для анализа текущего кода, затем внеси точечные правки через add_change (<<<PLACE>>>...<<<WITH>>>...<<<END>>>)."
                ),
            }
        existing = ""
        diff_text = "".join(difflib.unified_diff([], content.splitlines(keepends=True), fromfile="/dev/null", tofile=f"b/{rel}", n=2))
        if cfg.permission_mode == "ASK_MODE":
            pid = f"patch_{uuid.uuid4().hex[:8]}"
            patch = PendingPatch(pid, "create_file", rel, explanation, diff_text, content=content)
            self.pending_patches[pid] = patch
            return {"ok": True, "status": "pending_approval", "patch": patch.to_public_dict(), "patch_obj": patch}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        if explanation and explanation.strip():
            self.context_store.update_file_description(rel, explanation.strip()[:220])
        else:
            asyncio.create_task(self.context_store.index_file_async(cfg, rel, content))
        return {"ok": True, "status": "applied", "file": rel, "bytes": target.stat().st_size, "explanation": explanation, "diff": diff_text}

    async def wait_for_patch_decision(self, patch: PendingPatch, timeout: float = 300.0) -> PendingPatch:
        try:
            await asyncio.wait_for(patch._event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            if patch.status == "pending":
                patch.status = "rejected"
                patch.error = "Истек таймаут подтверждения"
        return patch

    async def resolve_patch(self, cfg: CLIConfig, patch_id: str, approve: bool) -> Dict[str, Any]:
        patch = self.pending_patches.get(patch_id)
        if not patch or patch.status != "pending":
            return {"ok": False, "error": "Патч недоступен"}
        if not approve:
            patch.status = "rejected"
            patch._event.set()
            return {"ok": True, "patch": patch.to_public_dict()}
        try:
            target, rel = self._resolve_path(cfg, patch.file)
            if patch.action == "add_change":
                orig = target.read_text(encoding="utf-8", errors="replace")
                updated, err = _tolerant_replace(orig, patch.place or "", patch.replacement or "")
                if err or updated is None:
                    patch.status = "rejected"
                    patch.error = err
                    patch._event.set()
                    return {"ok": False, "error": err}
                target.write_text(updated, encoding="utf-8")
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(patch.content or "", encoding="utf-8")
                asyncio.create_task(self.context_store.index_file_async(cfg, rel, patch.content or ""))
            patch.status = "approved"
            patch._event.set()
            return {"ok": True, "patch": patch.to_public_dict(), "bytes": target.stat().st_size}
        except Exception as exc:
            patch.status = "rejected"
            patch.error = str(exc)
            patch._event.set()
            return {"ok": False, "error": str(exc)}
