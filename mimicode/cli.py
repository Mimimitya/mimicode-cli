from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path
from typing import List, Optional

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

from . import MODEL_DISPLAY_NAME, __version__
from ._rt_codec import stop_all_engine_processes
from .config import CLIConfig, THEME_STYLES, load_config, save_config
from .context_store import ContextStore
from .engine import GraphiteEngine
from .mcp_manager import MCPManager
from .orchestrator import AgentOrchestrator
from .preflight import collect_preflight_snapshot
from .skills_manager import SkillsManager
from .tools import WorkspaceTools

if os.name == "nt":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

console = Console()


class MimiCLI:
    """Cross-platform MimiCode CLI powered exclusively by MimiAI Graphite 2.3."""

    def __init__(self, workspace_dir: Optional[str] = None, permission: Optional[str] = None) -> None:
        self.cfg: CLIConfig = load_config()
        self.cfg.workspace_path = str(Path(workspace_dir or os.getcwd()).expanduser().resolve())
        if permission in ("FULL_PERMISSION", "ASK_MODE"):
            self.cfg.permission_mode = permission

        self.engine = GraphiteEngine()
        self.context_store = ContextStore(self.engine)
        self.tools = WorkspaceTools(self.engine, self.context_store)
        self.skills = SkillsManager()
        self.mcp = MCPManager()
        self.orchestrator = AgentOrchestrator(
            engine=self.engine,
            context_store=self.context_store,
            tools=self.tools,
            skills=self.skills,
            mcp=self.mcp,
        )

    def _p(self) -> dict:
        return self.cfg.get_theme_palette()

    def print_banner(self) -> None:
        pal = self._p()
        mode_label = "Авто" if self.cfg.permission_mode == "FULL_PERMISSION" else "Подтверждать"
        console.print()
        console.print(f"[{pal['accent']}]{MODEL_DISPLAY_NAME}[/{pal['accent']}] [dim]· MimiCode CLI v{__version__}[/dim]")
        console.print(
            f"[dim]Проект:[/dim] {self.cfg.workspace_path}  [dim]|[/dim]  "
            f"[dim]Файлы:[/dim] [{pal['accent']}]{mode_label}[/{pal['accent']}]  [dim]|[/dim]  "
            f"[dim]Тема:[/dim] [{pal['accent']}]{self.cfg.theme}[/{pal['accent']}]"
        )
        console.print("[dim]Команды: /plan, /skill <url>, /mcp <url>, /config, /doctor, /help, /exit[/dim]")
        console.print()

    def _print_config_table(self) -> None:
        pal = self._p()
        table = Table(show_header=True, header_style=pal["accent"], box=None)
        table.add_column("Параметр", style="white")
        table.add_column("Значение", style="dim")
        table.add_column("Описание", style="dim")

        table.add_row("model", MODEL_DISPLAY_NAME, "Локальная модель (фиксирована)")
        table.add_row("theme", self.cfg.theme, "Цветовая тема: white | cyan | green | amber | minimal")
        table.add_row("mode", "auto" if self.cfg.permission_mode == "FULL_PERMISSION" else "ask", "Режим записи файлов: auto | ask")
        table.add_row("prompt", repr(self.cfg.prompt_symbol), "Префикс строки ввода")
        table.add_row("show_plan", "on" if self.cfg.show_plan else "off", "Показывать блок плана <plan>")
        table.add_row("show_timing", "on" if self.cfg.show_timing else "off", "Показывать время размышления")
        table.add_row("show_tool_logs", "on" if self.cfg.show_tool_logs else "off", "Показывать лог инструментов")
        table.add_row("temperature", str(self.cfg.temperature), "Температура генерации (0.0–1.0)")
        table.add_row("max_iterations", str(self.cfg.max_iterations), "Макс. шагов цикла агента (1–25)")
        table.add_row("runtime_url", self.cfg.runtime_url, "Адрес локального рантайма MimiAI Graphite 2.3")
        console.print(table)
        console.print("[dim]Изменить параметр: /config set <параметр> <значение>  |  Мастер настройки: /config edit[/dim]")

    def _apply_config_set(self, key: str, value: str) -> None:
        k = key.strip().lower()
        v = value.strip()
        if k == "theme" and v in THEME_STYLES:
            self.cfg.theme = v  # type: ignore[assignment]
        elif k == "mode" and v.lower() in ("auto", "ask"):
            self.cfg.permission_mode = "FULL_PERMISSION" if v.lower() == "auto" else "ASK_MODE"
        elif k == "prompt" and v:
            self.cfg.prompt_symbol = v if v.endswith(" ") else (v + " ")
        elif k in ("show_plan", "show_timing", "show_tool_logs"):
            setattr(self.cfg, k, v.lower() in ("on", "true", "1", "yes", "да"))
        elif k == "temperature":
            self.cfg.temperature = max(0.0, min(1.0, float(v)))
        elif k == "max_iterations":
            self.cfg.max_iterations = max(1, min(25, int(v)))
        elif k == "runtime_url" and v:
            self.cfg.runtime_url = v
        else:
            console.print(f"[red]Неизвестный параметр или некорректное значение: {k} = {v}[/red]")
            return
        save_config(self.cfg)
        console.print(f"[{self._p()['ok']}]Сохранено:[/{self._p()['ok']}] {k} = {v}")

    def interactive_config(self) -> None:
        pal = self._p()
        console.print(f"[{pal['accent']}]Настройка и кастомизация MimiCode CLI ({MODEL_DISPLAY_NAME})[/{pal['accent']}]")
        theme = input(f"Тема ({'/'.join(THEME_STYLES.keys())}) [{self.cfg.theme}]: ").strip().lower()
        if theme in THEME_STYLES:
            self.cfg.theme = theme  # type: ignore[assignment]
        cur_mode = "auto" if self.cfg.permission_mode == "FULL_PERMISSION" else "ask"
        mode = input(f"Режим записи файлов (auto / ask) [{cur_mode}]: ").strip().lower()
        if mode in ("auto", "ask"):
            self.cfg.permission_mode = "FULL_PERMISSION" if mode == "auto" else "ASK_MODE"
        prompt_sym = input(f"Строка приглашения [{self.cfg.prompt_symbol.strip()}]: ").strip()
        if prompt_sym:
            self.cfg.prompt_symbol = prompt_sym + " "
        sp = input(f"Показывать план (on / off) [{'on' if self.cfg.show_plan else 'off'}]: ").strip().lower()
        if sp in ("on", "off"):
            self.cfg.show_plan = sp == "on"
        st = input(f"Показывать время размышления (on / off) [{'on' if self.cfg.show_timing else 'off'}]: ").strip().lower()
        if st in ("on", "off"):
            self.cfg.show_timing = st == "on"
        temp = input(f"Температура 0.0-1.0 [{self.cfg.temperature}]: ").strip()
        if temp:
            try:
                self.cfg.temperature = max(0.0, min(1.0, float(temp)))
            except ValueError:
                pass
        rurl = input(f"Адрес локального рантайма [{self.cfg.runtime_url}]: ").strip()
        if rurl:
            self.cfg.runtime_url = rurl

        save_config(self.cfg)
        console.print(f"[{self._p()['ok']}]Настройки сохранены.[/{self._p()['ok']}]")

    async def run_doctor(self) -> None:
        pal = self._p()
        snap = collect_preflight_snapshot(self.cfg.workspace_path)
        health = await self.engine.check_health(self.cfg)
        table = Table(show_header=True, header_style=pal["accent"], box=None)
        table.add_column("Компонент", style="white")
        table.add_column("Статус", style="dim")

        table.add_row("Версия CLI", f"MimiCode CLI v{__version__}")
        table.add_row("Модель", MODEL_DISPLAY_NAME)
        table.add_row("Статус модели", "готова (online)" if health["ready"] else f"недоступна ({health['error']})")
        table.add_row("ОС", snap["os"])
        table.add_row("Python", snap["python"])
        table.add_row("Node.js", snap["node"] or "не установлен")
        table.add_row("Ripgrep (rg)", "доступен" if snap["has_ripgrep"] else "встроенный поиск")
        table.add_row("Скиллы ($)", str(len(self.skills.skills)))
        table.add_row("MCP серверы ($)", str(len(self.mcp.servers)))
        console.print(table)

    def _print_help(self) -> None:
        pal = self._p()
        lines = [
            "/plan <задача>              Пошаговый план и выполнение",
            "/skill <url|файл|текст>     Автономная установка скилла (без GUI)",
            "/mcp <url|github|команда>   Автономное подключение MCP-сервера (без GUI)",
            "/skills                     Список установленных $скиллов",
            "/mcps                       Список подключенных $mcp серверов",
            "/skill rm <имя>             Удалить скилл",
            "/mcp rm <имя>               Удалить MCP-сервер",
            "/config                     Показать настройки и кастомизацию",
            "/config set <ключ> <знач>   Быстро изменить настройку (theme, mode, prompt...)",
            "/config edit                Интерактивный мастер настроек",
            "/context                    Состояние памяти context.json",
            "/doctor                     Диагностика MimiAI Graphite 2.3 и окружения",
            "/exit                       Выход",
        ]
        console.print(Panel("\n".join(lines), title=f"MimiCode CLI · {MODEL_DISPLAY_NAME}", border_style=pal["border"]))

    async def _ask_patch_confirmation(self, patch: dict) -> None:
        console.print()
        console.print(f"[{self._p()['accent']}]Подтверждение правки:[/{self._p()['accent']}] {patch.get('file')} — {patch.get('explanation')}")
        console.print(Syntax(patch.get("diff") or "(новый файл)", "diff", theme="monokai", word_wrap=True))
        loop = asyncio.get_running_loop()
        ans = await loop.run_in_executor(None, lambda: input("Применить изменения? [y/N]: ").strip().lower())
        await self.tools.resolve_patch(self.cfg, patch["patch_id"], approve=ans in ("y", "yes", "д", "да"))

    async def execute_prompt(self, prompt: str) -> None:
        pal = self._p()
        t0 = time.perf_counter()
        seen_plans: List[str] = []
        active_tasks: List[asyncio.Task] = []

        async for ev in self.orchestrator.run_stream(self.cfg, prompt):
            etype = ev.get("event")
            if etype == "plan_done" and self.cfg.show_plan:
                pt = (ev.get("plan") or "").strip()
                if pt and pt not in seen_plans:
                    seen_plans.append(pt)
                    console.print(Panel(pt, title="План", border_style=pal["border"]))
            elif etype == "tool_start" and self.cfg.show_tool_logs:
                console.print(f"[dim]>[/dim] [white]{ev.get('tool')}[/white] [dim]{ev.get('label')}[/dim]")
            elif etype == "tool_result" and self.cfg.show_tool_logs:
                st = f"[{pal['ok']}]OK[/{pal['ok']}]" if ev.get("ok") else f"[{pal['err']}]ERR[/{pal['err']}]"
                console.print(f"  {st} [dim]{ev.get('summary', '')}[/dim]")
            elif etype == "patch_pending":
                active_tasks.append(asyncio.create_task(self._ask_patch_confirmation(ev["patch"])))
            elif etype == "patch_applied" and self.cfg.show_tool_logs:
                b = ev.get("bytes")
                console.print(f"  [{pal['ok']}]Записано[/{pal['ok']}] [white]{ev.get('file')}[/white]" + (f" ({b} B)" if b else ""))
            elif etype == "patch_rejected" and self.cfg.show_tool_logs:
                console.print(f"  [{pal['err']}]Отклонено[/{pal['err']}] [dim]{ev.get('file')}[/dim]")
            elif etype == "error":
                console.print(f"[{pal['err']}]Ошибка:[/{pal['err']}] {ev.get('message')}")
            elif etype == "final":
                elapsed = ev.get("elapsed_sec")
                if elapsed is None:
                    elapsed = round(time.perf_counter() - t0, 2)
                console.print()
                console.print(f"[{pal['accent']}]{MODEL_DISPLAY_NAME}[/{pal['accent']}]")
                console.print(Markdown(ev.get("answer") or ""))
                modified = ev.get("modified_files") or []
                if modified:
                    console.print("[dim]Файлы: " + ", ".join(m.get("file", "") for m in modified) + "[/dim]")
                if self.cfg.show_timing:
                    console.print(f"[dim]Думал {elapsed:.1f} сек[/dim]\n")
                else:
                    console.print()

        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)

    async def handle_local_command(self, line: str) -> bool:
        parts = line.strip().split()
        if not parts:
            return True
        cmd = parts[0].lower()

        if cmd in ("/exit", "/quit", "exit", "quit"):
            raise SystemExit(0)
        if cmd == "/help":
            self._print_help()
            return True
        if cmd == "/doctor":
            await self.run_doctor()
            return True
        if cmd == "/context":
            meta = self.context_store.get_state_with_meta()
            console.print(
                f"[white]context.json:[/white] {meta['estimated_tokens']} токенов · "
                f"файлов: {len(meta.get('project_map', {}))} · записей: {len(meta.get('history', []))}"
            )
            return True
        if cmd == "/skills":
            items = self.skills.list_skills()
            if not items:
                console.print("[dim]Скиллы не установлены. Добавьте командой: /skill <ссылка на GitHub или файл>[/dim]")
            for s in items:
                console.print(f"  [white]{s['ping']}[/white] [dim]— {s['description']}[/dim]")
            return True
        if cmd == "/mcps":
            items = self.mcp.list_servers()
            if not items:
                console.print("[dim]MCP-серверы не подключены. Добавьте командой: /mcp <ссылка на документацию или GitHub>[/dim]")
            for m in items:
                console.print(f"  [white]{m['ping']}[/white] [dim]({m['transport']}, инструментов: {len(m.get('tools', []))})[/dim]")
            return True
        if cmd == "/skill" and len(parts) == 3 and parts[1].lower() in ("rm", "remove", "del"):
            ok = self.skills.delete(parts[2])
            console.print(f"[white]Удален скилл ${parts[2]}[/white]" if ok else f"[red]Скилл '{parts[2]}' не найден[/red]")
            return True
        if cmd == "/mcp" and len(parts) == 3 and parts[1].lower() in ("rm", "remove", "del"):
            ok = self.mcp.delete_server(parts[2])
            console.print(f"[white]Отключен MCP ${parts[2]}[/white]" if ok else f"[red]MCP '{parts[2]}' не найден[/red]")
            return True
        if cmd == "/skill" and len(parts) == 1:
            console.print("[dim]Использование: /skill <ссылка на GitHub / путь к SKILL.md / описание>[/dim]")
            return True
        if cmd == "/mcp" and len(parts) == 1:
            console.print("[dim]Использование: /mcp <ссылка на документацию / GitHub / JSON-конфиг / команда>[/dim]")
            return True
        if cmd in ("/permissions", "/perm"):
            arg = parts[1].lower() if len(parts) >= 2 else ""
            if arg in ("auto", "full", "off", "full_permission"):
                self.cfg.permission_mode = "FULL_PERMISSION"
            elif arg in ("ask", "on", "confirm", "ask_mode"):
                self.cfg.permission_mode = "ASK_MODE"
            else:
                self.cfg.permission_mode = "ASK_MODE" if self.cfg.permission_mode == "FULL_PERMISSION" else "FULL_PERMISSION"
            save_config(self.cfg)
            label = "Без запросов (FULL_PERMISSION)" if self.cfg.permission_mode == "FULL_PERMISSION" else "С подтверждением diff (ASK_MODE)"
            console.print(f"[{self._p()['ok']}]Разрешения:[/{self._p()['ok']}] {label}")
            return True
        if cmd == "/config":
            if len(parts) == 1:
                self._print_config_table()
            elif parts[1].lower() == "edit":
                self.interactive_config()
            elif parts[1].lower() == "set" and len(parts) >= 4:
                self._apply_config_set(parts[2], " ".join(parts[3:]))
            else:
                self._print_config_table()
            return True
        return False

    async def repl(self) -> None:
        self.print_banner()
        while True:
            try:
                line = input(self.cfg.prompt_symbol).strip()
            except (EOFError, KeyboardInterrupt):
                console.print("\n[dim]Сессия завершена.[/dim]")
                break
            if not line:
                continue
            try:
                if not await self.handle_local_command(line):
                    await self.execute_prompt(line)
            except SystemExit:
                console.print("[dim]Сессия завершена.[/dim]")
                break
            except KeyboardInterrupt:
                console.print("\n[dim]Запрос прерван.[/dim]")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mimi",
        description=f"MimiCode CLI — локальный ИИ-агент разработки на базе {MODEL_DISPLAY_NAME}",
    )
    parser.add_argument("prompt", nargs="*", help="Запрос или подкоманда (config, doctor, remote, update)")
    parser.add_argument("-d", "--dir", dest="workspace_dir", help="Путь к проекту (по умолчанию текущая папка)")
    parser.add_argument("--port", type=int, default=8765, help="Порт для режима `mimi remote` (по умолчанию 8765)")
    parser.add_argument("--host", dest="public_host", default="", help="Внешний IP/домен для кода `mimi remote`")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--ask", action="store_true", help="Подтверждать изменения файлов вручную")
    mode_group.add_argument("--auto", action="store_true", help="Записывать изменения сразу")
    parser.add_argument("-v", "--version", action="version", version=f"MimiCode CLI {__version__} ({MODEL_DISPLAY_NAME})")
    return parser


def main(argv: Optional[List[str]] = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    perm = "ASK_MODE" if args.ask else ("FULL_PERMISSION" if args.auto else None)
    session = MimiCLI(workspace_dir=args.workspace_dir, permission=perm)
    tokens = args.prompt or []

    if len(tokens) == 1 and tokens[0] == "config":
        session.interactive_config()
        return
    if len(tokens) == 1 and tokens[0] == "doctor":
        try:
            asyncio.run(session.run_doctor())
        finally:
            stop_all_engine_processes()
        return
    if len(tokens) == 1 and tokens[0] == "remote":
        from .remote import run_remote_host

        run_remote_host(
            workspace_dir=args.workspace_dir,
            port=args.port,
            advertise_host=args.public_host or None,
        )
        return
    if len(tokens) == 1 and tokens[0] == "update":
        from .updater import apply_incremental_update

        try:
            res = asyncio.run(apply_incremental_update())
        finally:
            stop_all_engine_processes()
        if res.get("ok"):
            console.print(f"[white]{res.get('message')}[/white]")
            if res.get("added"):
                console.print(f"[green]+ Добавлены:[/green] {', '.join(res['added'][:10])}")
            if res.get("modified"):
                console.print(f"[white]~ Обновлены:[/white] {', '.join(res['modified'][:10])}")
            if res.get("removed"):
                console.print(f"[red]- Удалены:[/red] {', '.join(res['removed'][:10])}")
        else:
            console.print(f"[red]{res.get('error')}[/red]")
        return
    if tokens:
        try:
            asyncio.run(session.execute_prompt(" ".join(tokens)))
        finally:
            stop_all_engine_processes()
        return

    # Default `mimi`: launch fullscreen TUI (hides raw terminal) with Folder Picker screen first
    from .tui import run_tui

    try:
        run_tui(
            workspace_dir=args.workspace_dir,
            skip_picker=bool(args.workspace_dir),
            permission=perm,
        )
    finally:
        stop_all_engine_processes()


if __name__ == "__main__":
    main()
