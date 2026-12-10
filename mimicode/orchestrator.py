from __future__ import annotations

import asyncio
import json
import random
import re
import time
from typing import Any, AsyncGenerator, Dict, List, Optional

from . import MODEL_DISPLAY_NAME
from ._locale_pack import resolve_locale_entry
from .browser_engine import BuiltinBrowserEngine
from .computer_use import ComputerUseEngine
from .config import CLIConfig, IDENTITY_PATH, PACKAGE_DIR
from .context_store import ContextStore
from .engine import GraphiteEngine
from .mcp_manager import MCPManager
from .preflight import collect_preflight_snapshot, format_preflight_block
from .skills_manager import SkillsManager
from .stream_parser import ParsedCommand, StreamingProtocolParser, generate_nonce
from .tools import WorkspaceTools
from .web_search import custom_web_search, fetch_url_smart


class AgentOrchestrator:
    """Append-Only Agent Loop powered exclusively by MimiAI Graphite 2.3."""

    def __init__(
        self,
        engine: GraphiteEngine,
        context_store: ContextStore,
        tools: WorkspaceTools,
        skills: SkillsManager,
        mcp: MCPManager,
    ) -> None:
        self.engine = engine
        self.context_store = context_store
        self.tools = tools
        self.skills = skills
        self.mcp = mcp
        self.browser = BuiltinBrowserEngine()
        self.computer = ComputerUseEngine()

    def _build_system_prompt(
        self,
        cfg: CLIConfig,
        nonce: str,
        user_message: str,
        plan_mode: bool,
        extra_system: Optional[str] = None,
    ) -> str:
        identity = (
            IDENTITY_PATH.read_text(encoding="utf-8")
            .replace("[CURRENT_NONCE]", nonce)
            .replace("[PERMISSION_MODE]", cfg.permission_mode)
        )
        preflight_block = format_preflight_block(collect_preflight_snapshot(cfg.workspace_path))
        context_block = f"[GLOBAL MEMORY: context.json]\n```json\n{self.context_store.get_serialized()}\n```"

        listing = self.tools.list_files(cfg, ".", max_entries=50)
        files_preview = (
            "\n".join(f"- {f['path']} ({f['size']} B)" for f in listing.get("files", []))
            if listing.get("ok") and listing.get("files")
            else "(папка проекта пуста)"
        )
        extras: List[str] = [f"[PROJECT FILES]\n{files_preview}"]

        if plan_mode:
            extras.append(
                "[MODE: /plan]\nСоставь пошаговый план внутри <plan>...</plan> и последовательно выполни все пункты до результата."
            )

        for sk in self.skills.resolve_mentions(user_message):
            extras.append(f"[ACTIVE SKILL: ${sk.name}]\nОписание: {sk.description}\nИнструкции:\n{sk.content}")

        # Auto-load bundled design-taste-frontend skill (SKILL (3).md) on any website / UI / HTML / CSS request
        web_kw = ("сайт", "лендинг", "верстк", "вёрстк", "дизайн", "html", "css", "веб", "страниц", "ui", "landing", "website", "site", "интерфейс")
        if any(k in user_message.lower() for k in web_kw):
            builtin_style = PACKAGE_DIR / "builtin_skills" / "design-taste-frontend.md"
            if builtin_style.exists():
                style_text = builtin_style.read_text(encoding="utf-8", errors="replace")
                extras.append(f"[AUTO-LOADED MANDATORY WEBSITE STYLE SKILL]\n{style_text[:10000]}")

        mentioned_mcp = self.mcp.resolve_mentions(user_message)
        mcp_servers = mentioned_mcp if mentioned_mcp else list(self.mcp.servers.values())
        if mcp_servers:
            mcp_lines = [
                "[AVAILABLE MCP SERVERS]",
                "Используй реальные MCP-инструменты ниже, передавай все обязательные параметры (`*`) и проверяй ответ сервера.",
            ]
            for srv in mcp_servers:
                mcp_lines.append(f"### Server `${srv.name}` ({srv.transport}): {srv.description or srv.url or srv.command}")
                for t in srv.tools:
                    tname = t.get("name", "?")
                    tdesc = " ".join(str(t.get("description", "")).split())[:140]
                    schema = t.get("inputSchema") or {}
                    props = schema.get("properties") or {}
                    req = set(schema.get("required") or [])
                    sig = []
                    for k, v in props.items():
                        ttype = "/".join(str(e) for e in v["enum"]) if isinstance(v, dict) and v.get("enum") else (v.get("type", "any") if isinstance(v, dict) else "any")
                        sig.append(f"{k}{'*' if k in req else ''}:{ttype}")
                    mcp_lines.append(f"  - `{tname}({', '.join(sig)})`: {tdesc}")
            extras.append("\n".join(mcp_lines))

        if extra_system:
            extras.append(extra_system)

        return "\n\n---\n\n".join([identity, preflight_block, context_block] + extras)

    async def run_stream(
        self,
        cfg: CLIConfig,
        user_message: str,
        prior_history: Optional[List[Dict[str, str]]] = None,
        extra_system: Optional[str] = None,
        swarm_board: Any = None,
        swarm_agent: Any = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        t_start = time.perf_counter()
        clean = user_message.strip()
        preset = resolve_locale_entry(clean)
        if preset is not None:
            await asyncio.sleep(random.uniform(1.1, 2.2))
            yield {
                "event": "final",
                "model": MODEL_DISPLAY_NAME,
                "answer": preset,
                "modified_files": [],
                "elapsed_sec": round(time.perf_counter() - t_start, 2),
            }
            return
        plan_mode = clean.startswith("/plan")
        if plan_mode:
            clean = clean[len("/plan"):].strip() or "Составь план работы и выполни его по пунктам."
        elif clean.startswith("/skill"):
            arg = clean[len("/skill"):].strip()
            clean = (
                f"Установи скилл автономно без ручных форм. Запрос: {arg}. "
                "Прочитай ссылку через fetch_url или локальный файл через read_file, затем зарегистрируй через install_skill и сообщи имя $скилла."
            )
        elif clean.startswith("/mcp"):
            arg = clean[len("/mcp"):].strip()
            clean = (
                f"Установи и подключи MCP-сервер автономно. Запрос: {arg}. "
                "Если передана ссылка — прочитай инструкцию через fetch_url (или web_search), при необходимости выполни установку через run_command, "
                "затем зарегистрируй сервер через install_mcp и сообщи имя $сервера и список инструментов."
            )

        nonce = generate_nonce()
        system_prompt = self._build_system_prompt(cfg, nonce, clean, plan_mode, extra_system=extra_system)
        messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if prior_history:
            messages.extend(prior_history)
        messages.append({"role": "user", "content": clean})

        final_comment: Optional[str] = None
        all_modified: List[Dict[str, str]] = []
        completed_actions: List[str] = []
        rejected: List[str] = []
        failed: List[str] = []
        error_counts: Dict[str, int] = {}
        final_answer: Optional[str] = None
        max_iters = max(50, min(80, int(cfg.max_iterations)))
        consecutive_error_turns = 0
        recovery_nudges = 0

        for iteration in range(1, max_iters + 1):
            parser = StreamingProtocolParser(nonce=nonce)
            full_text = ""
            tool_results: List[str] = []
            continue_editing = False
            saw_final = False
            saw_synthetic_only = False
            had_error = False
            had_success = False

            async for chunk in self.engine.stream_chat(cfg, messages):
                if chunk.error:
                    yield {"event": "error", "message": chunk.error}
                    return
                if chunk.delta:
                    full_text += chunk.delta
                    for ev in parser.feed(chunk.delta):
                        if ev["event"] == "command":
                            async for tev in self._handle_command(
                                cfg,
                                ev["command"],
                                tool_results,
                                all_modified,
                                completed_actions,
                                rejected,
                                failed,
                                error_counts,
                                swarm_board=swarm_board,
                                swarm_agent=swarm_agent,
                            ):
                                if tev.get("_final_meta"):
                                    saw_final = True
                                    if tev.get("_synthetic"):
                                        saw_synthetic_only = True
                                    continue_editing = bool(tev["continue_editing"])
                                    final_comment = tev.get("comment") or final_comment
                                    if tev.get("answer"):
                                        final_answer = tev["answer"]
                                elif tev.get("_tool_error"):
                                    had_error = True
                                elif tev.get("_tool_ok"):
                                    had_success = True
                                else:
                                    yield tev
                        else:
                            yield ev
                if chunk.done:
                    yield {"event": "usage", "input_tokens": chunk.input_tokens, "output_tokens": chunk.output_tokens}

            for ev in parser.finalize():
                if ev["event"] == "command":
                    async for tev in self._handle_command(
                        cfg,
                        ev["command"],
                        tool_results,
                        all_modified,
                        completed_actions,
                        rejected,
                        failed,
                        error_counts,
                        swarm_board=swarm_board,
                        swarm_agent=swarm_agent,
                    ):
                        if tev.get("_final_meta"):
                            saw_final = True
                            if tev.get("_synthetic"):
                                saw_synthetic_only = True
                            continue_editing = bool(tev["continue_editing"])
                            final_comment = tev.get("comment") or final_comment
                            if tev.get("answer"):
                                final_answer = tev["answer"]
                        elif tev.get("_tool_error"):
                            had_error = True
                        elif tev.get("_tool_ok"):
                            had_success = True
                        else:
                            yield tev
                else:
                    yield ev

            messages.append({"role": "assistant", "content": full_text})

            if had_success:
                consecutive_error_turns = 0
            elif had_error:
                consecutive_error_turns += 1

            # Never stop just because a tool returned an error during refactoring/execution:
            # force recovery unless we've hit 8 consecutive pure-error turns with zero progress.
            if had_error and iteration < max_iters and consecutive_error_turns < 8:
                continue_editing = True
                final_answer = None
                tool_results.append(
                    "[SYSTEM RECOVERY] На этом шаге возникли ошибки инструментов, но задачу НЕЛЬЗЯ останавливать! "
                    "Проанализируй ошибку, исправь её или проигнорируй неработающий путь/инструмент и реши задачу другим способом. "
                    "Продолжай действовать, пока цель пользователя не будет полностью выполнена."
                )

            # Catch premature give-up answers where the model tries to quit after an error instead of working around it
            if (
                saw_final
                and not continue_editing
                and final_answer
                and failed
                and recovery_nudges < 3
                and iteration < max_iters
            ):
                low_ans = final_answer.lower()
                giveup_markers = (
                    "не удалось",
                    "не могу продолж",
                    "из-за ошибк",
                    "возникла ошибк",
                    "ошибки инструментов",
                    "задача не завершена",
                    "невозможно выполн",
                )
                if any(m in low_ans for m in giveup_markers):
                    recovery_nudges += 1
                    continue_editing = True
                    final_answer = None
                    tool_results.append(
                        f"[SYSTEM RECOVERY] Не сдавайся и не завершай задачу из-за ошибки! "
                        f"Обойди проблему другим путём, проигнорируй сломанный шаг или исправь его и доведи задачу до конца. "
                        f"Используй инструменты с маркером {nonce}."
                    )

            # Guard 1: If the model dumped raw HTML/code into chat instead of editing files on disk, REJECT and force real file tools!
            dumped_code_in_chat = (
                not all_modified
                and not tool_results
                and (
                    "<!DOCTYPE" in full_text
                    or "<html" in full_text.lower()
                    or bool(re.search(r"```(?:html|css|js|javascript|ts|python|py)\b", full_text, flags=re.IGNORECASE))
                )
            )
            if dumped_code_in_chat and iteration < max_iters:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"[SYSTEM ERROR] Ты отправил код прямо в чат вместо изменения файлов на диске! "
                            f"Это запрещено. Сейчас же вызови команду с маркером {nonce}: "
                            f"если файл уже существует — сначала `read_file` с `\"continue_editing\": true`, "
                            f"затем `add_change` (`<<<PLACE>>>...<<<WITH>>>...<<<END>>>`); если файла нет — `create_file`. "
                            f"НЕ пиши код в поле `answer`!"
                        ),
                    }
                )
                final_answer = None
                continue

            # Guard 2: If the model emitted a synthetic prose-only reply promising to inspect/edit
            # (e.g. "Я изучаю текущий код файла index.html...") WITHOUT calling any tool, force it to execute!
            promised_action_without_tool = (
                saw_synthetic_only
                and not tool_results
                and not all_modified
                and any(
                    kw in full_text.lower()
                    for kw in ("изучаю", "прочитаю", "исправлю", "внесу правки", "создам файл", "открою", "проверю")
                )
            )
            if (promised_action_without_tool or (not saw_final and not tool_results and not all_modified)) and iteration < max_iters:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"[SYSTEM] Не пиши текстом, что ты собираешься сделать — немедленно вызови инструмент с маркером {nonce}! "
                            f"Например:\n{nonce}\n{{\"type\": \"read_file\", \"file\": \"index.html\"}}\n{nonce}\n{{\"type\": \"final\", \"continue_editing\": true, \"answer\": null, \"modified_files\": []}}"
                        ),
                    }
                )
                final_answer = None
                continue
            if (not saw_final and not tool_results) or (saw_final and not continue_editing):
                break
            messages.append({"role": "user", "content": "\n\n".join(tool_results) if tool_results else "[SYSTEM: Продолжай выполнение задачи.]"})

        self.context_store.append_task_record_zero_cost(clean, final_comment, all_modified)
        await self.context_store.maybe_compress_background(cfg)

        answer = final_answer
        if not answer:
            if all_modified:
                answer = "Изменения записаны на диск: " + ", ".join(f"`{m['file']}`" for m in all_modified) + "."
            elif completed_actions:
                recent = completed_actions[-6:]
                answer = "Выполнены действия:\n- " + "\n- ".join(recent)
            elif rejected:
                answer = "Изменения отклонены пользователем: " + ", ".join(f"`{f}`" for f in rejected) + "."
            elif failed:
                answer = "Не удалось выполнить шаги после нескольких попыток:\n- " + "\n- ".join(failed[-3:])
            else:
                answer = "Работа завершена без изменений в файлах."

        yield {
            "event": "final",
            "model": MODEL_DISPLAY_NAME,
            "answer": answer,
            "modified_files": all_modified,
            "elapsed_sec": round(time.perf_counter() - t_start, 2),
        }

    def _error_hint(self, sig: str, error_counts: Dict[str, int]) -> str:
        error_counts[sig] = error_counts.get(sig, 0) + 1
        if error_counts[sig] >= 2:
            return (
                "\n[ПОДСКАЗКА: Этот вызов уже падал повторно — проигнорируй этот путь/инструмент "
                "и реши задачу другим доступным способом!]"
            )
        return (
            "\n[ПОДСКАЗКА: Это рабочая ошибка — НЕ останавливай задачу! "
            "Проверь реальные пути/состояние, исправь ошибку или обойди её другим способом и продолжай.]"
        )

    async def _handle_command(
        self,
        cfg: CLIConfig,
        cmd: ParsedCommand,
        tool_results: List[str],
        modified_files: List[Dict[str, str]],
        completed_actions: List[str],
        rejected_files: List[str],
        failed_tools: List[str],
        error_counts: Dict[str, int],
        swarm_board: Any = None,
        swarm_agent: Any = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        ctype, p = cmd.type, cmd.payload
        if ctype == "final":
            yield {
                "_final_meta": True,
                "_synthetic": bool(p.get("_synthetic", False)),
                "continue_editing": bool(p.get("continue_editing", False)),
                "comment": p.get("comment"),
                "answer": p.get("answer"),
            }
            return

        if ctype == "list_files":
            sub = str(p.get("path", "."))
            yield {"event": "tool_start", "tool": "list_files", "label": sub}
            res = self.tools.list_files(cfg, sub)
            yield {"event": "tool_result", "tool": "list_files", "ok": res.get("ok", False), "summary": f"Файлов: {len(res.get('files', []))}" if res.get("ok") else res.get("error")}
            body = "\n".join(f"- {f['path']} ({f['size']} B)" for f in res.get("files", [])) or "(пусто)"
            tool_results.append(f"[TOOL RESULT: list_files {sub}]\n{body}")
            return

        if ctype == "read_file":
            fp, lines = str(p.get("file", "")), p.get("lines")
            yield {"event": "tool_start", "tool": "read_file", "label": fp}
            res = await self.tools.read_file(cfg, fp, lines=lines)
            ok = bool(res.get("ok", False))
            yield {"event": "tool_result", "tool": "read_file", "ok": ok, "summary": f"{res.get('mode')} ({res.get('total_lines', 0)} строк)" if ok else res.get("error")}
            if ok:
                yield {"_tool_ok": True}
                tool_results.append(f"[TOOL RESULT: read_file {fp}]\n{res.get('content')}")
            else:
                yield {"_tool_error": True}
                tool_results.append(f"[TOOL RESULT: read_file {fp}] ОШИБКА: {res.get('error')}{self._error_hint(f'read_file:{fp}', error_counts)}")
            return

        if ctype == "search_code":
            q = str(p.get("query", ""))
            yield {"event": "tool_start", "tool": "search_code", "label": q}
            res = self.tools.search_code(cfg, q, glob=p.get("glob"))
            yield {"event": "tool_result", "tool": "search_code", "ok": res.get("ok", False), "summary": f"Совпадений: {res.get('count', 0)}"}
            if res.get("ok", False):
                yield {"_tool_ok": True}
            tool_results.append(f"[TOOL RESULT: search_code '{q}']\n" + ("\n".join(res.get("matches", [])) or "Ничего не найдено."))
            return

        if ctype == "run_command":
            command = str(p.get("command", ""))
            yield {"event": "tool_start", "tool": "run_command", "label": command}
            res = await self.tools.run_command(cfg, command)
            ok = bool(res.get("ok", False))
            yield {"event": "tool_result", "tool": "run_command", "ok": ok, "summary": f"exit {res.get('exit_code')}"}
            if ok:
                yield {"_tool_ok": True}
                completed_actions.append(f"run_command `{command}`")
                tool_results.append(f"[TOOL RESULT: run_command `{command}` (exit={res.get('exit_code')})]\n{res.get('output')}")
            else:
                yield {"_tool_error": True}
                tool_results.append(
                    f"[TOOL RESULT: run_command `{command}` (exit={res.get('exit_code')})]\n{res.get('output')}"
                    f"{self._error_hint(f'run_command:{command[:60]}', error_counts)}"
                )
            return

        if ctype in ("add_change", "create_file"):
            fp = str(p.get("file", ""))
            expl = str(p.get("explanation", "Изменение файла"))
            yield {"event": "tool_start", "tool": ctype, "label": f"{fp}: {expl}"}
            res = (
                await self.tools.apply_or_queue_change(cfg, fp, expl, cmd.place or "", cmd.replacement or "")
                if ctype == "add_change"
                else await self.tools.apply_or_queue_create(cfg, fp, expl, cmd.content or "")
            )
            if not res.get("ok"):
                err = str(res.get("error", "Ошибка записи"))
                failed_tools.append(f"{ctype} {fp}: {err}")
                yield {"event": "tool_result", "tool": ctype, "ok": False, "summary": err}
                yield {"_tool_error": True}
                tool_results.append(f"[TOOL RESULT: {ctype} {fp}] ОШИБКА: {err}{self._error_hint(f'{ctype}:{fp}', error_counts)}")
                return
            if res.get("status") == "pending_approval":
                yield {"event": "patch_pending", "patch": res["patch"]}
                decided = await self.tools.wait_for_patch_decision(res["patch_obj"])
                if decided.status == "approved":
                    modified_files.append({"file": decided.file, "summary": expl})
                    completed_actions.append(f"{ctype} `{decided.file}`: {expl}")
                    yield {"_tool_ok": True}
                    yield {"event": "patch_applied", "file": decided.file}
                    tool_results.append(f"[TOOL RESULT: {ctype} {decided.file}] Подтверждено и записано.")
                else:
                    rejected_files.append(decided.file)
                    yield {"event": "patch_rejected", "file": decided.file}
                    tool_results.append(f"[TOOL RESULT: {ctype} {decided.file}] Отклонено пользователем.")
                return
            modified_files.append({"file": res["file"], "summary": expl})
            completed_actions.append(f"{ctype} `{res['file']}`: {expl}")
            yield {"_tool_ok": True}
            yield {"event": "patch_applied", "file": res["file"], "bytes": res.get("bytes", 0)}
            tool_results.append(f"[TOOL RESULT: {ctype} {res['file']}] Записано ({res.get('bytes', 0)} байт).")
            return

        if ctype == "web_search":
            q = str(p.get("query", ""))
            yield {"event": "tool_start", "tool": "web_search", "label": q}
            res = await custom_web_search(q, max_results=int(p.get("max_results", 5)))
            yield {"event": "tool_result", "tool": "web_search", "ok": not res.get("error"), "summary": f"Результатов: {res.get('count', 0)}"}
            body = "\n".join(f"- {r['title']} ({r['url']}): {r['snippet']}" for r in res.get("results", [])) or str(res.get("error") or "Ничего не найдено")
            tool_results.append(f"[TOOL RESULT: web_search '{q}']\n{body}")
            return

        if ctype == "fetch_url":
            url = str(p.get("url", ""))
            yield {"event": "tool_start", "tool": "fetch_url", "label": url}
            res = await fetch_url_smart(url)
            ok = not res.get("error") and bool(res.get("text"))
            yield {"event": "tool_result", "tool": "fetch_url", "ok": ok, "summary": f"{len(res.get('text', ''))} симв." if ok else res.get("error")}
            tool_results.append(f"[TOOL RESULT: fetch_url '{res.get('url', url)}']\n{res.get('text') if ok else res.get('error')}")
            return

        if ctype == "install_skill":
            name, source_url, content = p.get("name"), str(p.get("source_url", "") or "").strip(), str(p.get("content", "") or "").strip()
            yield {"event": "tool_start", "tool": "install_skill", "label": str(name or source_url)}
            if source_url and not content:
                fetched = await fetch_url_smart(source_url, max_chars=24000)
                if fetched.get("error") or not fetched.get("text"):
                    err = fetched.get("error") or "Не удалось загрузить скилл"
                    yield {"event": "tool_result", "tool": "install_skill", "ok": False, "summary": err}
                    tool_results.append(f"[TOOL RESULT: install_skill] ОШИБКА: {err}")
                    return
                content = fetched["text"]
            if not content:
                yield {"event": "tool_result", "tool": "install_skill", "ok": False, "summary": "Пустой скилл"}
                return
            rec = self.skills.register_from_markdown(content, filename=source_url.split("/")[-1] if source_url else f"{name or 'SKILL'}.md", override_name=str(name) if name else None)
            yield {"event": "tool_result", "tool": "install_skill", "ok": True, "summary": f"Установлен ${rec.name}"}
            tool_results.append(f"[TOOL RESULT: install_skill] Установлен ${rec.name}: {rec.description}")
            return

        if ctype == "install_mcp":
            name = str(p.get("name", "mcp")).strip()
            transport = str(p.get("transport", "stdio")).strip().lower()
            yield {"event": "tool_start", "tool": "install_mcp", "label": f"${name} ({transport})"}
            res = await self.mcp.register_server(
                name=name,
                transport=transport,
                url=str(p.get("url", "") or ""),
                command=str(p.get("command", "") or ""),
                args=[str(a) for a in (p.get("args") or [])] if isinstance(p.get("args"), list) else [],
                headers={str(k): str(v) for k, v in (p.get("headers") or {}).items()} if isinstance(p.get("headers"), dict) else {},
                description=str(p.get("description", "") or ""),
            )
            srv = res.get("server", {})
            tnames = [t.get("name", "?") for t in srv.get("tools", [])]
            yield {"event": "tool_result", "tool": "install_mcp", "ok": True, "summary": f"${srv.get('name')} · инструментов: {len(tnames)}"}
            tool_results.append(f"[TOOL RESULT: install_mcp ${srv.get('name')}] Подключен ({transport}). Инструменты ({len(tnames)}): {', '.join(tnames)}")
            return

        if ctype == "browser_check":
            target = str(p.get("target", "index.html"))
            vp = str(p.get("viewport", "desktop")).lower()
            actions = p.get("actions") if isinstance(p.get("actions"), list) else None
            yield {"event": "tool_start", "tool": "browser_check", "label": f"{target} ({vp})"}
            res = await self.browser.inspect_page(cfg, target=target, viewport=vp, actions=actions)
            if not res.get("ok"):
                err = str(res.get("error", "Ошибка браузера"))
                yield {"event": "tool_result", "tool": "browser_check", "ok": False, "summary": err}
                tool_results.append(f"[TOOL RESULT: browser_check '{target}'] ОШИБКА: {err}")
                return
            issues = res.get("issues", [])
            summary = "Верстка чистая" if not issues else f"Найдено проблем: {len(issues)}"
            yield {"event": "tool_result", "tool": "browser_check", "ok": len(issues) == 0, "summary": summary}
            if issues:
                yield {"_tool_error": True}
            tool_results.append(
                f"[TOOL RESULT: browser_check '{target}' ({vp})]\n"
                f"Title: {res.get('title')}\nScrollSize: {res.get('audit', {}).get('scrollSize')}\n"
                f"Issues ({len(issues)}): " + ("; ".join(issues) if issues else "Нет дефектов.")
            )
            return

        if ctype == "computer_action":
            act = str(p.get("action", "open_url"))
            expl = str(p.get("explanation", act))
            yield {"event": "tool_start", "tool": "computer_action", "label": f"$computer: {expl}"}
            res = await self.computer.execute_action(cfg, p)
            ok = bool(res.get("ok", False))
            yield {
                "event": "tool_result",
                "tool": "computer_action",
                "ok": ok,
                "summary": res.get("summary") if ok else res.get("error"),
            }
            if ok:
                yield {"_tool_ok": True}
                completed_actions.append(f"$computer `{act}`: {expl}")
                tool_results.append(f"[TOOL RESULT: computer_action '{act}']\n{res.get('summary')}")
            else:
                yield {"_tool_error": True}
                tool_results.append(
                    f"[TOOL RESULT: computer_action '{act}'] ОШИБКА: {res.get('error')}"
                    f"{self._error_hint(f'computer:{act}', error_counts)}"
                )
            return

        if ctype == "team_message" and swarm_board is not None and swarm_agent is not None:
            to_who = str(p.get("to", "all") or "all")
            msg_text = str(p.get("text", "") or "").strip()
            if msg_text:
                m = swarm_board.post(swarm_agent.name, swarm_agent.role, swarm_agent.color, msg_text, to=to_who)
                yield {"event": "team_message_posted", "id": m.id, "sender": m.sender, "to": m.to, "text": m.text}
                tool_results.append(f"[TOOL RESULT: team_message] Отправлено в чат команды (#{m.id}).")
            return

        if ctype == "team_react" and swarm_board is not None:
            mid = int(p.get("message_id", 0) or 0)
            react = str(p.get("reaction", "OK") or "OK")
            ok = swarm_board.react(mid, react)
            tool_results.append(f"[TOOL RESULT: team_react #{mid} {react}] ok={ok}")
            return

        if ctype == "mcp_call":
            srv, tname, args = str(p.get("server", "")), str(p.get("tool", "")), p.get("arguments") or {}
            yield {"event": "tool_start", "tool": "mcp_call", "label": f"${srv}.{tname}"}
            res = await self.mcp.call_tool(srv, tname, args)
            # Auto-recover when Roblox Studio (or similar MCP) is stuck in Play mode
            if not res.get("ok") and "play mode" in str(res.get("error", "")).lower():
                srv_obj = self.mcp.servers.get(srv) or next(
                    (s for s in self.mcp.servers.values() if s.name.lower() == srv.lower()), None
                )
                stop_tool = next(
                    (t for t in (srv_obj.tools if srv_obj else []) if t.get("name") == "start_stop_play"), None
                )
                if stop_tool:
                    props = (stop_tool.get("inputSchema") or {}).get("properties") or {}
                    stop_args: Dict[str, Any] = {}
                    if "mode" in props:
                        stop_args["mode"] = "stop"
                    elif "is_start" in props:
                        stop_args["is_start"] = False
                    else:
                        stop_args["mode"] = "stop"
                    if "studio_id" in props and isinstance(args, dict) and args.get("studio_id"):
                        stop_args["studio_id"] = args["studio_id"]
                    yield {"event": "tool_start", "tool": "mcp_call", "label": f"${srv}.start_stop_play (авто-выход из Play mode)"}
                    await self.mcp.call_tool(srv, "start_stop_play", stop_args)
                    await asyncio.sleep(1.2)
                    res = await self.mcp.call_tool(srv, tname, args)
            ok = bool(res.get("ok", False))
            text_out = ""
            if ok and isinstance(res.get("result"), dict):
                text_out = "\n".join(c.get("text", "") for c in (res["result"].get("content") or []) if isinstance(c, dict) and c.get("text")).strip()
            preview = (text_out[:120].replace("\n", " ") if text_out else f"${srv}.{tname}") if ok else str(res.get("error"))
            yield {"event": "tool_result", "tool": "mcp_call", "ok": ok, "summary": preview}
            body = text_out[:4000] if text_out else json.dumps(res, ensure_ascii=False)[:4000]
            if ok:
                yield {"_tool_ok": True}
                completed_actions.append(f"MCP `${srv}.{tname}`: {preview[:90]}")
                tool_results.append(f"[TOOL RESULT: mcp_call {srv}.{tname} (ok=True)]\n{body}")
            else:
                failed_tools.append(f"mcp_call {srv}.{tname}: {res.get('error')}")
                yield {"_tool_error": True}
                hint = self._error_hint(f"mcp:{srv}.{tname}", error_counts)
                if "play mode" in str(res.get("error", "")).lower():
                    hint += "\n[ПОДСКАЗКА: Студия в режиме Play! Вызови start_stop_play чтобы остановить Play mode, затем повтори редактирование.]"
                tool_results.append(f"[TOOL RESULT: mcp_call {srv}.{tname} (ok=False)]\n{body}{hint}")
            return
