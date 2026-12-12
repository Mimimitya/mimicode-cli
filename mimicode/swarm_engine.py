from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .config import CLIConfig
from .orchestrator import AgentOrchestrator

DEFAULT_ROLES = [
    "Координатор",
    "Разработчик",
    "Верстальщик",
    "Ревьюер",
    "Тестировщик",
    "Архитектор",
    "Оптимизатор",
    "Интегратор",
]

AGENT_COLORS = [
    "#FFFFFF",
    "#38BDF8",
    "#4ADE80",
    "#FBBF24",
    "#F472B6",
    "#A78BFA",
    "#FB923C",
    "#2DD4BF",
]


@dataclass
class SwarmAgentSpec:
    name: str
    role: str
    color: str
    status: str = "idle"  # idle | working | done | error


@dataclass
class SwarmMessage:
    id: int
    sender: str
    role: str
    color: str
    text: str
    to: str = "all"
    timestamp: float = field(default_factory=time.time)
    reactions: Dict[str, int] = field(default_factory=dict)


class SwarmBoard:
    """Shared Telegram-style message board for /swarm agents and /chat live viewer."""

    def __init__(self) -> None:
        self.agents: List[SwarmAgentSpec] = []
        self.messages: List[SwarmMessage] = []
        self.task: str = ""
        self.active: bool = False          # True while a swarm turn is actively running
        self.session_active: bool = False  # Persistent until /unswarm!
        self._next_id: int = 1
        self._listeners: List[Callable[[str, Any], None]] = []

    def reset(self, task: str, agents: List[SwarmAgentSpec]) -> None:
        self.task = task
        self.agents = agents
        self.messages = []
        self.active = True
        self.session_active = True
        self._next_id = 1
        self._notify("reset", None)

    def stop_session(self) -> None:
        self.active = False
        self.session_active = False
        for ag in self.agents:
            ag.status = "idle"
        self.post("Система", "Swarm", "#71717A", "Команда распущена (/unswarm).")
        self._notify("reset", None)

    def resolve_mentions(self, text: str) -> List[SwarmAgentSpec]:
        """Finds agents explicitly pinged via @Агент-1 or @Роль in the user's message."""
        if not self.agents or "@" not in text:
            return []
        import re

        tokens = [m.lower() for m in re.findall(r"@([\wА-Яа-яЁё-]+)", text)]
        if not tokens:
            return []
        matched: List[SwarmAgentSpec] = []
        for ag in self.agents:
            n_low = ag.name.lower()
            r_low = ag.role.lower()
            if any(t == n_low or t == r_low or n_low.startswith(t) or r_low.startswith(t) for t in tokens):
                if ag not in matched:
                    matched.append(ag)
        return matched

    def subscribe(self, fn: Callable[[str, Any], None]) -> Callable[[], None]:
        self._listeners.append(fn)

        def unsub() -> None:
            if fn in self._listeners:
                self._listeners.remove(fn)

        return unsub

    def _notify(self, event: str, payload: Any) -> None:
        for fn in list(self._listeners):
            try:
                fn(event, payload)
            except Exception:
                pass

    def set_status(self, agent_name: str, status: str) -> None:
        for ag in self.agents:
            if ag.name == agent_name:
                ag.status = status
                break
        self._notify("status", {"agent": agent_name, "status": status})

    def post(self, sender: str, role: str, color: str, text: str, to: str = "all") -> SwarmMessage:
        msg = SwarmMessage(
            id=self._next_id,
            sender=sender,
            role=role,
            color=color,
            text=text.strip(),
            to=to.strip() or "all",
        )
        self._next_id += 1
        self.messages.append(msg)
        self._notify("message", msg)
        return msg

    def react(self, message_id: int, reaction: str) -> bool:
        clean = reaction.strip()[:12] or "OK"
        for msg in self.messages:
            if msg.id == message_id:
                msg.reactions[clean] = msg.reactions.get(clean, 0) + 1
                self._notify("reaction", {"message_id": message_id, "reaction": clean})
                return True
        return False

    def format_recent_for_prompt(self, limit: int = 18) -> str:
        if not self.messages:
            return "(Чат команды пока пуст)"
        lines = []
        for m in self.messages[-limit:]:
            ts = time.strftime("%H:%M:%S", time.localtime(m.timestamp))
            reacts = " ".join(f"[{k}:{v}]" for k, v in m.reactions.items())
            to_tag = f" -> @{m.to}" if m.to and m.to != "all" else ""
            lines.append(f"#{m.id} [{ts}] {m.sender} ({m.role}){to_tag}: {m.text}" + (f"  {reacts}" if reacts else ""))
        return "\n".join(lines)


def build_swarm_roster(min_agents: int, max_agents: int, manual_roles: List[str]) -> List[SwarmAgentSpec]:
    lo = max(1, min(8, int(min_agents)))
    hi = max(lo, min(8, int(max_agents)))
    cleaned_roles = [r.strip() for r in manual_roles if r.strip()]
    # Pick team size between min_agents and max_agents (at least len(manual_roles) if provided)
    count = max(lo, min(hi, max(lo, len(cleaned_roles) or hi)))
    roster: List[SwarmAgentSpec] = []
    for i in range(count):
        role = cleaned_roles[i] if i < len(cleaned_roles) else DEFAULT_ROLES[i % len(DEFAULT_ROLES)]
        roster.append(
            SwarmAgentSpec(
                name=f"Агент-{i + 1}",
                role=role,
                color=AGENT_COLORS[i % len(AGENT_COLORS)],
            )
        )
    return roster


def build_team_prompt_addendum(agent: SwarmAgentSpec, board: SwarmBoard) -> str:
    roster_str = "\n".join(f"- {a.name} — {a.role} [{a.status}]" for a in board.agents)
    return (
        "[TEAMWORK MODE: /swarm]\n"
        f"Ты работаешь в команде из {len(board.agents)} агентов. Твое имя: **{agent.name}**, твоя роль: **{agent.role}**.\n"
        f"Состав команды:\n{roster_str}\n\n"
        "Правила командной работы:\n"
        "1. Выполняй именно свою часть задачи в рамках своей роли, не ломай чужие файлы.\n"
        "2. Отчитывайся о начале работы, результатах и проблемах в общий чат команды через команду `team_message`:\n"
        '   `{"type": "team_message", "to": "all", "text": "Короткий доклад или просьба к коллеге"}`\n'
        "   Можно обращаться лично к конкретному коллеге (`\"to\": \"Агент-2\"`), просить проверить код или сделать часть работы.\n"
        "3. Ставь реакции на полезные сообщения коллег через `team_react`:\n"
        '   `{"type": "team_react", "message_id": 1, "reaction": "OK"}` (допустимо: `OK`, `+1`, `CHECK`, `DONE`, `HELP`).\n'
        "4. Пиши в командный чат живо, конкретно и по делу (1–3 предложения), как коллеги в рабочем чате.\n\n"
        f"[ТЕКУЩИЙ ЧАТ КОМАНДЫ]\n{board.format_recent_for_prompt()}"
    )


class SwarmCoordinator:
    """Runs multiple MimiAI Graphite 2.3 agents concurrently on a shared SwarmBoard."""

    def __init__(self, orchestrator: AgentOrchestrator, board: SwarmBoard) -> None:
        self.orchestrator = orchestrator
        self.board = board

    async def _run_single_agent(
        self,
        cfg: CLIConfig,
        agent: SwarmAgentSpec,
        assignment: str,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        self.board.set_status(agent.name, "working")
        self.board.post(agent.name, agent.role, agent.color, f"Принял задачу. Начинаю работу по роли «{agent.role}».")
        addendum = build_team_prompt_addendum(agent, self.board)
        answer = ""
        modified: List[Dict[str, str]] = []
        posted_manual = False

        try:
            async for ev in self.orchestrator.run_stream(
                cfg,
                assignment,
                extra_system=addendum,
                swarm_board=self.board,
                swarm_agent=agent,
            ):
                etype = ev.get("event")
                if etype == "team_message_posted":
                    posted_manual = True
                elif etype == "final":
                    answer = str(ev.get("answer") or "")
                    modified = list(ev.get("modified_files") or [])
                if on_event:
                    on_event({"agent": agent.name, "role": agent.role, **ev})

            if not posted_manual and answer:
                short = answer.strip().splitlines()[0][:240]
                self.board.post(agent.name, agent.role, agent.color, f"Готово: {short}")
            self.board.set_status(agent.name, "done")
            return {"agent": agent.name, "role": agent.role, "answer": answer, "modified_files": modified}
        except Exception as exc:
            self.board.set_status(agent.name, "error")
            self.board.post(agent.name, agent.role, agent.color, f"Ошибка выполнения: {exc}")
            return {"agent": agent.name, "role": agent.role, "answer": f"Ошибка: {exc}", "modified_files": []}

    async def run_swarm(
        self,
        cfg: CLIConfig,
        task: str,
        min_agents: int = 2,
        max_agents: int = 4,
        manual_roles: Optional[List[str]] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        roster = build_swarm_roster(min_agents, max_agents, manual_roles or [])
        self.board.reset(task, roster)
        self.board.post("Вы", "Постановщик", "#FFFFFF", task)

        lead = roster[0]
        workers = roster[1:]
        all_modified: List[Dict[str, str]] = []

        try:
            if not workers:
                res = await self._run_single_agent(cfg, lead, task, on_event=on_event)
                all_modified.extend(res["modified_files"])
                return {
                    "answer": res["answer"],
                    "modified_files": all_modified,
                    "elapsed_sec": round(time.perf_counter() - t0, 2),
                    "agents": [a.name for a in roster],
                }

            # Phase 1: Lead briefs teammates on the board
            self.board.set_status(lead.name, "working")
            brief_text = (
                f"Команда ({len(roster)} агентов), распределяем задачу: «{task}». "
                + ", ".join(f"@{w.name} отвечает за «{w.role}»" for w in workers)
                + ". Работаем параллельно, отчитывайтесь в чат и ставьте реакции."
            )
            lead_msg = self.board.post(lead.name, lead.role, lead.color, brief_text)

            # Phase 2: All workers execute concurrently!
            async def run_worker(w: SwarmAgentSpec) -> Dict[str, Any]:
                self.board.react(lead_msg.id, "OK")
                w_prompt = (
                    f"Общая задача команды: {task}\n"
                    f"Твоя конкретная зона ответственности ({w.name} — {w.role}): выполни свою часть, "
                    "внеси реальные правки в файлы проекта при необходимости, сообщи коллегам в `team_message` "
                    "о сделанном и при необходимости попроси другого агента проверить результат."
                )
                return await self._run_single_agent(cfg, w, w_prompt, on_event=on_event)

            worker_results = await asyncio.gather(*(run_worker(w) for w in workers))
            for wr in worker_results:
                all_modified.extend(wr["modified_files"])

            # Phase 3: Lead summarizes and verifies the combined work
            summary_prompt = (
                f"Все агенты завершили свои части задачи «{task}».\n"
                f"Отчеты команды:\n{self.board.format_recent_for_prompt(25)}\n\n"
                "Проверь итоговое состояние проекта (при необходимости через list_files / browser_check), "
                "оставь короткий итог в `team_message` и сформируй финальное структурированное заключение для пользователя в `final`."
            )
            lead_res = await self._run_single_agent(cfg, lead, summary_prompt, on_event=on_event)
            all_modified.extend(lead_res["modified_files"])

            # Deduplicate modified files
            seen = set()
            deduped = []
            for mf in all_modified:
                f = mf.get("file")
                if f and f not in seen:
                    seen.add(f)
                    deduped.append(mf)

            return {
                "answer": lead_res["answer"] or "Команда завершила работу.",
                "modified_files": deduped,
                "elapsed_sec": round(time.perf_counter() - t0, 2),
                "agents": [f"{a.name} ({a.role})" for a in roster],
            }
        finally:
            self.board.active = False

    async def run_followup(
        self,
        cfg: CLIConfig,
        message: str,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """Continues working with the existing persistent swarm roster until /unswarm. Supports @agent pings."""
        t0 = time.perf_counter()
        roster = self.board.agents
        if not roster:
            return await self.run_swarm(cfg, task=message, on_event=on_event)

        self.board.active = True
        self.board.task = message
        pinged = self.board.resolve_mentions(message)
        to_tag = ", ".join(a.name for a in pinged) if pinged else "all"
        user_msg = self.board.post("Вы", "Постановщик", "#FFFFFF", message, to=to_tag)
        all_modified: List[Dict[str, str]] = []

        try:
            # Personal @ping mode: directly dispatch to the pinged agent(s)
            if pinged:
                async def run_pinged(ag: SwarmAgentSpec) -> Dict[str, Any]:
                    self.board.react(user_msg.id, "OK")
                    prompt = (
                        f"Пользователь лично обратился к тебе (@{ag.name} — {ag.role}):\n{message}\n\n"
                        "Выполни именно эту личную просьбу, внеси необходимые правки, "
                        "отчитайся в `team_message` и дай понятный итог в `final`."
                    )
                    return await self._run_single_agent(cfg, ag, prompt, on_event=on_event)

                results = await asyncio.gather(*(run_pinged(a) for a in pinged))
                answers = []
                for r in results:
                    all_modified.extend(r["modified_files"])
                    if r.get("answer"):
                        answers.append(f"**{r['agent']} ({r['role']}):**\n{r['answer']}")
                return {
                    "answer": "\n\n".join(answers) or "Агент выполнил поручение.",
                    "modified_files": all_modified,
                    "elapsed_sec": round(time.perf_counter() - t0, 2),
                    "agents": [f"{a.name} ({a.role})" for a in pinged],
                }

            # Otherwise continue collaborating as the full active team!
            lead = roster[0]
            workers = roster[1:]
            if not workers:
                res = await self._run_single_agent(cfg, lead, message, on_event=on_event)
                return {
                    "answer": res["answer"],
                    "modified_files": res["modified_files"],
                    "elapsed_sec": round(time.perf_counter() - t0, 2),
                    "agents": [f"{lead.name} ({lead.role})"],
                }

            self.board.set_status(lead.name, "working")
            brief = self.board.post(
                lead.name,
                lead.role,
                lead.color,
                f"Новый запрос от пользователя: «{message}». Команда, продолжаем совместную работу по ролям!",
            )

            async def run_w(w: SwarmAgentSpec) -> Dict[str, Any]:
                self.board.react(brief.id, "OK")
                w_prompt = (
                    f"Новое задание команде: {message}\n"
                    f"Твоя роль: {w.name} ({w.role}). Выполни свою часть с учётом предыдущих шагов команды, "
                    "внеси правки и отчитайся в `team_message`."
                )
                return await self._run_single_agent(cfg, w, w_prompt, on_event=on_event)

            w_results = await asyncio.gather(*(run_w(w) for w in workers))
            for wr in w_results:
                all_modified.extend(wr["modified_files"])

            summary_prompt = (
                f"Команда выполнила новый запрос «{message}».\n"
                f"Последние отчёты:\n{self.board.format_recent_for_prompt(20)}\n\n"
                "Проверь результат и дай чёткое заключение пользователю в `final`."
            )
            lead_res = await self._run_single_agent(cfg, lead, summary_prompt, on_event=on_event)
            all_modified.extend(lead_res["modified_files"])
            seen = set()
            deduped = [m for m in all_modified if m.get("file") and not (m["file"] in seen or seen.add(m["file"]))]
            return {
                "answer": lead_res["answer"] or "Команда выполнила задачу.",
                "modified_files": deduped,
                "elapsed_sec": round(time.perf_counter() - t0, 2),
                "agents": [f"{a.name} ({a.role})" for a in roster],
            }
        finally:
            self.board.active = False
