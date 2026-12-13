from __future__ import annotations

import asyncio
import json
import random
import re
import time
from pathlib import Path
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
from .vision import VisionEngine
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
        self.vision = VisionEngine()

    def _build_local_system_prompt(
        self,
        cfg: CLIConfig,
        nonce: str,
        user_message: str,
        plan_mode: bool,
        active_label: str,
        extra_system: Optional[str] = None,
    ) -> str:
        """Compact, crystal-clear system prompt tuned for fast, zero-loop local 2B execution."""
        listing = self.tools.list_files(cfg, ".", max_entries=20)
        files_preview = (
            ", ".join(f["path"] for f in listing.get("files", []))
            if listing.get("ok") and listing.get("files")
            else "(папка пуста)"
        )
        ctx_raw = self.context_store.get_serialized()
        if len(ctx_raw) > 1200:
            ctx_raw = ctx_raw[:1200] + "\n..."

        lines = [
            f"Ты — ИИ-ассистент разработки MimiCode CLI ({active_label}).",
            f"ТОЛЬКО если прямо спросят кто тебя создал или на какой модели ты работаешь, отвечай: «Я — модель {active_label}, разработанная командой MimiAI».",
            "На обычные приветствия и вопросы («Привет, как дела?») отвечай естественно и дружелюбно по-русски.",
            "",
            "ГЛАВНОЕ ПРАВИЛО:",
            "1. Если пользователь просто общается или задаёт вопрос без просьбы создавать/менять файлы (например «Привет, как дела», «Объясни...») — НЕ вызывай файловые инструменты и НЕ продолжай прошлые задачи. Сразу ответь в блоке final.",
            "2. Если нужно создать или изменить файл — НЕ пиши код в чат! Сразу вызывай команды с маркером " + nonce + ":",
            "",
            "ФОРМАТ ОТВЕТА:",
            "<plan>1–2 коротких пункта</plan>",
            f"{nonce}",
            '{"type": "create_file", "file": "index.html", "explanation": "Создал страницу"}',
            "<<<CONTENT>>>",
            "...полный код файла...",
            "<<<END>>>",
            f"{nonce}",
            '{"type": "final", "continue_editing": false, "comment": "итог", "answer": "Готово. Создал index.html.", "modified_files": [{"file": "index.html", "summary": "Создана страница"}]}',
            "",
            "ДРУГИЕ КОМАНДЫ (все начинаются с " + nonce + "):",
            '- Прочитать файл: {"type": "read_file", "file": "index.html"} (затем final с "continue_editing": true)',
            '- Изменить существующий файл: {"type": "add_change", "file": "index.html", "explanation": "..."} + <<<PLACE>>>...<<<WITH>>>...<<<END>>>',
            '- Команда в терминале: {"type": "run_command", "command": "..."}',
            '- Поиск в интернете: {"type": "web_search", "query": "..."}',
            '- Открыть в браузере: {"type": "computer_action", "action": "open_url", "url": "index.html", "browser": "chrome", "new_tab": true, "explanation": "Открываю сайт"}',
            '- Визуальная проверка (MimiAI Vision 1-o для 3D, UI, $computer): {"type": "vision_analyze", "target": "screenshot|index.html|img.png", "prompt": "Что проверить"}',
            '- Запрещено повторять одинаковые фразы или крутиться в <plan>. Действуй сразу и чётко.',
            "",
            f"[ФАЙЛЫ В ПАПКЕ]: {files_preview}",
            f"[ПАМЯТЬ]: {ctx_raw}",
        ]

        web_kw = ("сайт", "лендинг", "верстк", "вёрстк", "дизайн", "html", "css", "веб", "страниц", "ui", "landing", "website", "site", "интерфейс")
        if any(k in user_message.lower() for k in web_kw):
            lines.append(
                "\n[СТИЛЬ САЙТОВ]: Делай чистый современный коммерческий дизайн без AI-шаблона: "
                "ровная сетка, 1 главная цветовая система (без фиолетово-неоновых градиентов и эмодзи), "
                "полноэкранный Hero с заголовком и кнопкой, адаптивность под мобильные, валидный HTML+CSS+JS в одном файле."
            )

        for sk in self.skills.resolve_mentions(user_message):
            lines.append(f"\n[SKILL ${sk.name}]: {sk.content[:1500]}")

        mentioned_mcp = self.mcp.resolve_mentions(user_message)
        mcp_servers = mentioned_mcp if mentioned_mcp else list(self.mcp.servers.values())
        if mcp_servers:
            m_lines = ["\n[MCP ИНСТРУМЕНТЫ]:"]
            for srv in mcp_servers:
                tnames = ", ".join(t.get("name", "?") for t in srv.tools[:15])
                m_lines.append(f"- ${srv.name}: {tnames}")
            lines.append("\n".join(m_lines))

        if extra_system:
            lines.append("\n" + extra_system)
        return "\n".join(lines)

    def _build_system_prompt(
        self,
        cfg: CLIConfig,
        nonce: str,
        user_message: str,
        plan_mode: bool,
        extra_system: Optional[str] = None,
    ) -> str:
        active_label = self.engine.get_display_name(cfg) if hasattr(self.engine, "get_display_name") else MODEL_DISPLAY_NAME
        is_indium = self.engine.is_indium_active(cfg) if hasattr(self.engine, "is_indium_active") else False
        is_local_small = (self.engine.is_local_mode(cfg) if hasattr(self.engine, "is_local_mode") else False) and not is_indium
        if is_local_small:
            return self._build_local_system_prompt(cfg, nonce, user_message, plan_mode, active_label, extra_system=extra_system)
        identity = (
            IDENTITY_PATH.read_text(encoding="utf-8")
            .replace("[CURRENT_NONCE]", nonce)
            .replace("[PERMISSION_MODE]", cfg.permission_mode)
        )
        if active_label != MODEL_DISPLAY_NAME:
            identity = identity.replace(MODEL_DISPLAY_NAME, active_label)
        if self.tools.remote is not None:
            r_snap = self.tools.remote.call_sync("preflight", {})
            snap = r_snap.get("snapshot") if r_snap.get("ok") else collect_preflight_snapshot(cfg.workspace_path)
            preflight_block = format_preflight_block(snap) + f"\n[REMOTE VPS CONNECTED: {self.tools.remote.label}]"
        else:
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
                style_cap = 6000 if is_indium else 10000
                extras.append(f"[AUTO-LOADED MANDATORY WEBSITE STYLE SKILL]\n{style_text[:style_cap]}")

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
        attached_images: Optional[List[str]] = None,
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
        elif clean.startswith("/vision") or clean.startswith("/vission"):
            arg = clean.split(maxsplit=1)[1].strip() if " " in clean else ""
            target = "screenshot"
            v_prompt = arg or "Подробно проанализируй изображение/экран: опиши, что видно, и укажи любые визуальные дефекты или кривости."
            if arg:
                first_tok = arg.split()[0]
                if (
                    first_tok.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".html", ".htm"))
                    or first_tok.lower().startswith(("http://", "https://"))
                    or first_tok.lower() in ("screen", "screenshot", "экран")
                ):
                    target = first_tok
                    v_prompt = arg[len(first_tok):].strip() or v_prompt
            yield {"event": "tool_start", "tool": "vision_analyze", "label": f"MimiAI Vision 1-o ({target})"}
            vres = await self.vision.analyze(cfg, target=target, prompt=v_prompt, browser_engine=self.browser)
            yield {
                "event": "tool_result",
                "tool": "vision_analyze",
                "ok": vres.get("ok", False),
                "summary": vres.get("source", target) if vres.get("ok") else str(vres.get("error")),
            }
            ans = (
                f"**MimiAI Vision 1-o** ({vres.get('source', target)}):\n\n{vres.get('analysis')}"
                if vres.get("ok")
                else f"Ошибка MimiAI Vision 1-o: {vres.get('error')}"
            )
            yield {
                "event": "final",
                "model": "MimiAI Vision 1-o",
                "answer": ans,
                "modified_files": [],
                "elapsed_sec": round(time.perf_counter() - t_start, 2),
            }
            return
        elif clean.startswith("/mcp"):
            arg = clean[len("/mcp"):].strip()
            clean = (
                f"Установи и подключи MCP-сервер автономно. Запрос: {arg}. "
                "Если передана ссылка — прочитай инструкцию через fetch_url (или web_search), при необходимости выполни установку через run_command, "
                "затем зарегистрируй сервер через install_mcp и сообщи имя $сервера и список инструментов."
            )

        nonce = generate_nonce()
        is_indium = self.engine.is_indium_active(cfg) if hasattr(self.engine, "is_indium_active") else False
        is_local = (self.engine.is_local_mode(cfg) if hasattr(self.engine, "is_local_mode") else False) and not is_indium
        system_prompt = self._build_system_prompt(cfg, nonce, clean, plan_mode, extra_system=extra_system)
        messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if prior_history:
            if is_local:
                for h in prior_history[-4:]:
                    c = str(h.get("content") or "")
                    messages.append({"role": h.get("role", "user"), "content": c[:500]})
            else:
                messages.extend(prior_history)
        user_content = clean
        if attached_images:
            img_notes: List[str] = []
            vision_ready = cfg.vision_enabled and await self.vision.is_installed(cfg)
            for img_path in attached_images:
                if vision_ready:
                    yield {"event": "tool_start", "tool": "vision_analyze", "label": f"MimiAI Vision 1-o ({Path(img_path).name})"}
                    vres = await self.vision.analyze(
                        cfg,
                        target=img_path,
                        prompt=f"Пользователь прикрепил это изображение к запросу: «{clean}». Подробно опиши всё важное на изображении, текст, элементы интерфейса, ошибки или детали.",
                        browser_engine=self.browser,
                    )
                    ok = bool(vres.get("ok", False))
                    yield {
                        "event": "tool_result",
                        "tool": "vision_analyze",
                        "ok": ok,
                        "summary": Path(img_path).name if ok else str(vres.get("error")),
                    }
                    if ok:
                        img_notes.append(f"[ПРИКРЕПЛЁННОЕ ИЗОБРАЖЕНИЕ: {img_path}]\n[Анализ MimiAI Vision 1-o]:\n{vres.get('analysis')}")
                    else:
                        img_notes.append(f"[ПРИКРЕПЛЁННОЕ ИЗОБРАЖЕНИЕ: {img_path}] (ошибка анализа: {vres.get('error')})")
                else:
                    img_notes.append(
                        f"[ПРИКРЕПЛЁННОЕ ИЗОБРАЖЕНИЕ: {img_path}]\n"
                        "[MimiAI Vision 1-o не установлена — путь к файлу сохранён на диске; для автоматического распознавания изображений пользователь может установить /vision install]"
                    )
            user_content = f"{clean}\n\n" + "\n\n".join(img_notes)

        messages.append({"role": "user", "content": user_content})

        final_comment: Optional[str] = None
        all_modified: List[Dict[str, str]] = []
        completed_actions: List[str] = []
        rejected: List[str] = []
        failed: List[str] = []
        error_counts: Dict[str, int] = {}
        final_answer: Optional[str] = None
        max_iters = 12 if is_local else max(50, min(80, int(cfg.max_iterations)))
        max_consec_err = 3 if is_local else 8
        consecutive_error_turns = 0
        recovery_nudges = 0
        guard_nudges = 0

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
            # force the model itself to diagnose and fix the error unless it hits max_consec_err pure-error turns.
            # In local 2B mode, if this turn already succeeded in creating/editing files (had_success), don't loop on a duplicate create_file.
            should_force_recovery = had_error and iteration < max_iters and consecutive_error_turns < max_consec_err
            if is_local and had_success and all_modified and saw_final and not continue_editing:
                should_force_recovery = False
            if should_force_recovery:
                continue_editing = True
                final_answer = None
                tool_results.append(
                    "[SYSTEM RECOVERY] Инструмент вернул ошибку. Ты обязан САМ разобраться в причине и исправить её! "
                    "Посмотри текст ошибки, вызови нужные инструменты чтобы устранить проблему (или обойти её другим способом), "
                    "и доведи задачу пользователя до конца. НЕ останавливайся."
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
            if dumped_code_in_chat and iteration < max_iters and guard_nudges < 2:
                guard_nudges += 1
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
            # Cap nudges at 2 so small local models NEVER get stuck spinning in <plan> loops.
            promised_action_without_tool = (
                saw_synthetic_only
                and not tool_results
                and not all_modified
                and any(
                    kw in full_text.lower()
                    for kw in ("изучаю", "прочитаю", "исправлю", "внесу правки", "создам файл", "открою", "проверю")
                )
            )
            if (
                (promised_action_without_tool or (not saw_final and not tool_results and not all_modified))
                and iteration < max_iters
                and guard_nudges < 2
            ):
                guard_nudges += 1
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"[SYSTEM] Не пиши текстом, что ты собираешься сделать — немедленно вызови инструмент с маркером {nonce}! "
                            f"Если нужно создать файл: {nonce}\n{{\"type\": \"create_file\", \"file\": \"index.html\", \"explanation\": \"Создал файл\"}}\n<<<CONTENT>>>\n...\n<<<END>>>\n"
                            f"Если это просто разговорный вопрос — сразу ответь: {nonce}\n{{\"type\": \"final\", \"continue_editing\": false, \"answer\": \"твой ответ\", \"modified_files\": []}}"
                        ),
                    }
                )
                final_answer = None
                continue
            if (not saw_final and not tool_results) or (saw_final and not continue_editing):
                break
            messages.append({"role": "user", "content": "\n\n".join(tool_results) if tool_results else "[SYSTEM: Продолжай выполнение задачи.]"})

        self.context_store.append_task_record_zero_cost(clean, final_comment, all_modified)
        asyncio.create_task(self.context_store.maybe_compress_background(cfg))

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

        active_label = self.engine.get_display_name(cfg) if hasattr(self.engine, "get_display_name") else MODEL_DISPLAY_NAME
        yield {
            "event": "final",
            "model": active_label,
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

        if ctype == "vision_analyze":
            target = str(p.get("target", "screenshot") or "screenshot")
            v_prompt = str(p.get("prompt", "Проверь изображение на дефекты и опиши, что на нём."))
            yield {"event": "tool_start", "tool": "vision_analyze", "label": f"MimiAI Vision 1-o ({target})"}
            res = await self.vision.analyze(cfg, target=target, prompt=v_prompt, browser_engine=self.browser)
            ok = bool(res.get("ok", False))
            yield {
                "event": "tool_result",
                "tool": "vision_analyze",
                "ok": ok,
                "summary": f"{res.get('source', target)}" if ok else str(res.get("error")),
            }
            if ok:
                yield {"_tool_ok": True}
                completed_actions.append(f"MimiAI Vision 1-o: {res.get('source', target)}")
                tool_results.append(f"[TOOL RESULT: vision_analyze (MimiAI Vision 1-o · {res.get('source')})]\n{res.get('analysis')}")
            else:
                yield {"_tool_error": True}
                tool_results.append(
                    f"[TOOL RESULT: vision_analyze] ОШИБКА: {res.get('error')}"
                    f"{self._error_hint(f'vision:{target}', error_counts)}"
                )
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
                tool_results.append(f"[TOOL RESULT: mcp_call {srv}.{tname} (ok=False)]\n{body}{hint}")
            return
