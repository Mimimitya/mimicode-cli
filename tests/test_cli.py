from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mimicode import MODEL_DISPLAY_NAME
from mimicode.config import CLIConfig, IDENTITY_PATH, THEME_STYLES
from mimicode.skills_manager import SkillsManager
from mimicode.stream_parser import StreamingProtocolParser, generate_nonce
from mimicode.tools import _tolerant_replace


def test_nda_no_vendor_leaks() -> None:
    forbidden = [
        "qwen",
        "deepseek",
        "openai",
        "openrouter",
        "quartz",
        "sapphire",
        "diamond",
        "ollama",
        "llama",
        "ggml",
        "huggingface",
        "unsloth",
    ]
    files_to_scan = list((ROOT / "mimicode").glob("*.py")) + [
        IDENTITY_PATH,
        ROOT / "README.md",
        ROOT / "install.sh",
        ROOT / "install.ps1",
        ROOT / "install-remote.sh",
        ROOT / "install-remote.ps1",
        ROOT / "pyproject.toml",
    ]
    for path in files_to_scan:
        content = path.read_text(encoding="utf-8").lower()
        assert len(content.strip()) > 20, f"File unexpectedly empty: {path}"
        for word in forbidden:
            assert word not in content, f"NDA leak '{word}' found in {path}"


def test_config_customization() -> None:
    from mimicode._rt_codec import FALLBACK_LABEL, is_third_party_model_blocked, verify_model_details
    from mimicode.engine import GraphiteEngine

    cfg = CLIConfig()
    assert cfg.model_display_name == MODEL_DISPLAY_NAME == "MimiAI Graphite 2.3"
    assert cfg.compute_device == "auto"
    assert set(THEME_STYLES.keys()) >= {"white", "cyan", "green", "amber", "minimal"}

    # Compute device selector options (GPU / RAM / Auto)
    assert GraphiteEngine.build_compute_options(CLIConfig(compute_device="auto")) == {}
    assert GraphiteEngine.build_compute_options(CLIConfig(compute_device="gpu")) == {"num_gpu": 99}
    assert GraphiteEngine.build_compute_options(CLIConfig(compute_device="cpu")) == {"num_gpu": 0}

    # Third-party model protection & dynamic branding removal + Indium 2.5 support
    from mimicode._rt_codec import INDIUM_DISPLAY_NAME, INDIUM_TAG, display_name_for_tag, get_gpu_vram_gb, get_system_ram_gb

    assert is_third_party_model_blocked("mimiai-graphite-2.3") is False
    assert is_third_party_model_blocked(INDIUM_TAG) is False
    assert display_name_for_tag(INDIUM_TAG) == INDIUM_DISPLAY_NAME == "MimiAI Indium 2.5"
    assert get_system_ram_gb() > 0.0
    assert get_gpu_vram_gb() >= 0.0
    assert is_third_party_model_blocked("llama3:8b") is True
    assert verify_model_details("llama3:8b", {"details": {"family": "llama", "parameter_size": "8B"}}) is False
    assert verify_model_details("mimiai-graphite-2.3", {"details": {"family": "llama", "parameter_size": "8B"}}) is False

    eng = GraphiteEngine()
    eng.is_authentic = False
    bad_cfg = CLIConfig(runtime_model="llama3:8b")
    assert eng.get_display_name(bad_cfg) in (FALLBACK_LABEL, MODEL_DISPLAY_NAME)
    if not eng.is_authentic:
        assert eng.get_display_name(CLIConfig(runtime_model="llama3:8b")) in (FALLBACK_LABEL, MODEL_DISPLAY_NAME)


def test_parser_and_tools(tmp_path: Path) -> None:
    nonce = generate_nonce()
    parser = StreamingProtocolParser(nonce=nonce)
    raw = (
        "<plan>\n1. Check files\n</plan>\n"
        f"{nonce}\n"
        '{"type": "list_files", "path": "."}\n'
        f"{nonce}\n"
        '{"type": "final", "continue_editing": false, "answer": "Готово.", "modified_files": []}\n'
    )
    events = parser.feed(raw) + parser.finalize()
    cmds = [e["command"].type for e in events if e["event"] == "command"]
    assert cmds == ["list_files", "final"]

    updated, err = _tolerant_replace("def a():\r\n    return 1\r\n", "return 1", "    return 2")
    assert err is None and "return 2" in (updated or "")

    sm = SkillsManager(directory=tmp_path / "skills")
    rec = sm.register_from_markdown("---\nname: demo\ndescription: Test skill\n---\nBody", "SKILL.md")
    assert len(sm.resolve_mentions("Используй $demo")) == 1

    # Verify create_file REFUSES to overwrite existing files (enforces read_file + add_change)
    import asyncio
    from mimicode.context_store import ContextStore
    from mimicode.engine import GraphiteEngine
    from mimicode.tools import WorkspaceTools

    eng = GraphiteEngine()
    ctx = ContextStore(eng, path=tmp_path / "ctx.json")
    wt = WorkspaceTools(eng, ctx)
    cfg = CLIConfig(workspace_path=str(tmp_path), permission_mode="FULL_PERMISSION")
    (tmp_path / "existing.html").write_text("<h1>Old</h1>\n", encoding="utf-8")

    async def check_guard() -> None:
        r_block = await wt.apply_or_queue_create(cfg, "existing.html", "rewrite", "<h1>New</h1>")
        assert r_block["ok"] is False and "УЖЕ СУЩЕСТВУЕТ" in r_block["error"]
        r_patch = await wt.apply_or_queue_change(cfg, "existing.html", "fix", "<h1>Old</h1>", "<h1>Fixed</h1>")
        assert r_patch["ok"] is True
        assert "<h1>Fixed</h1>" in (tmp_path / "existing.html").read_text(encoding="utf-8")

    asyncio.run(check_guard())


def test_tui_fullscreen_and_picker(tmp_path: Path) -> None:
    import asyncio
    from mimicode.tui import FolderPickerScreen, MIMIAI_BANNER, MimiTUIApp

    assert "███" in MIMIAI_BANNER

    async def run() -> None:
        from textual import events
        from textual.widgets import OptionList
        from mimicode.tui import ChatTextArea

        app = MimiTUIApp(initial_dir=str(tmp_path), skip_picker=False)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert isinstance(app.screen, FolderPickerScreen)
            assert app.screen.query_one("#btn-sys-explorer") is not None
            assert app.screen.query_one("#btn-chats") is not None
            await pilot.click("#btn-open")
            await pilot.pause()
            assert not isinstance(app.screen, FolderPickerScreen)
            assert app.query_one("#btn-main-chats") is not None
            assert Path(app.cfg.workspace_path).resolve() == tmp_path.resolve()

            # Test full multi-line paste (no truncation!)
            inp = app.query_one("#prompt-input", ChatTextArea)
            multi = "Строка 1\nСтрока 2\nСтрока 3\nКонец длинного текста"
            inp.post_message(events.Paste(multi))
            await pilot.pause()
            assert inp.text == multi, f"Paste truncated: {inp.text!r}"

            # Test Discord-style "/" popup appears above input
            inp.text = "/per"
            await pilot.pause()
            popup = app.query_one("#cmd-popup", OptionList)
            assert popup.has_class("visible") and popup.option_count >= 1

            # Test /permissions ask switches permission_mode cleanly
            inp.text = "/permissions ask"
            await pilot.press("enter")
            await pilot.pause()
            assert app.cfg.permission_mode == "ASK_MODE"

            # Test grey CodeBlockWidget with top Copy button renders for fenced code
            from textual.containers import VerticalScroll
            from mimicode.tui import CodeBlockWidget

            scroll = app.query_one("#chat-scroll", VerticalScroll)
            app._mount_answer(scroll, "Пример:\n```html\n<h1>Test</h1>\n```\nГотово.")
            await pilot.pause()
            cb = app.query_one(CodeBlockWidget)
            assert cb.code == "<h1>Test</h1>"
            assert cb.query_one(".cb-copy") is not None

            # Test /swarm modal opens and /chat opens EVEN while _busy is True
            from mimicode.swarm_engine import build_swarm_roster
            from mimicode.tui import SwarmChatModal, SwarmSetupModal

            roster = build_swarm_roster(2, 4, ["Архитектор", "Фронтенд"])
            assert len(roster) == 2 and roster[0].role == "Архитектор"

            inp.text = "/swarm"
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, SwarmSetupModal)
            await pilot.press("escape")
            await pilot.pause()

            app._busy = True
            app.swarm_board.post("Агент-1", "Координатор", "#FFFFFF", "Начинаем работу")
            app.swarm_board.react(1, "OK")
            inp.text = "/chat"
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, SwarmChatModal)
            await pilot.press("escape")
            await pilot.pause()
            app._busy = False

            # Test F8 voice dictation toggle (start -> stop -> insert into prompt-input)
            class MockVoice:
                def __init__(self) -> None:
                    self.is_recording = False
                    self.elapsed_sec = 1.2
                    self.level = 0.5

                def start_recording(self) -> dict:
                    self.is_recording = True
                    return {"ok": True, "backend": "mock"}

                async def stop_and_transcribe(self, language=None) -> dict:
                    self.is_recording = False
                    return {"ok": True, "text": "Сделай красивый сайт", "duration": 1.2}

            app.voice = MockVoice()  # type: ignore[assignment]
            inp.text = ""
            await pilot.press("f8")
            await pilot.pause()
            assert app.voice.is_recording is True
            assert app.query_one("#voice-banner").has_class("visible")
            await pilot.press("f8")
            await pilot.pause(0.2)
            assert app.voice.is_recording is False
            assert "Сделай красивый сайт" in inp.text

            # Test Escape cancels an active busy task and refocuses prompt input
            app._busy = True
            await pilot.press("escape")
            await pilot.pause()
            assert app._busy is False

            # Test /model and model open interactive ModelPickerModal (arrow/mouse selector)
            from mimicode.tui import ModelPickerModal

            inp.text = "/model"
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ModelPickerModal)
            await pilot.press("escape")
            await pilot.pause()

            # Test Ctrl+V clipboard image attachment banner & Escape clear
            fake_img = tmp_path / "shot.png"
            fake_img.write_bytes(b"\x89PNG\r\n\x1a\n")
            inp.post_message(ChatTextArea.ImagePasted(inp, fake_img, 1280, 720))
            await pilot.pause()
            assert len(app._attached_images) == 1
            assert app.query_one("#attach-banner").has_class("visible")
            await pilot.press("escape")
            await pilot.pause()
            assert len(app._attached_images) == 0
            assert not app.query_one("#attach-banner").has_class("visible")

    asyncio.run(run())


def test_error_recovery_does_not_abort(tmp_dir: Path) -> None:
    import asyncio
    import re
    from mimicode.engine import StreamChunk
    from mimicode.orchestrator import AgentOrchestrator
    from mimicode.context_store import ContextStore
    from mimicode.tools import WorkspaceTools
    from mimicode.skills_manager import SkillsManager
    from mimicode.mcp_manager import MCPManager

    class FakeMCP(MCPManager):
        async def call_tool(self, server_name: str, tool_name: str, arguments: dict) -> dict:
            if tool_name == "script_read":
                return {"ok": False, "error": "Script not found at path: Server/Missing"}
            return {"ok": True, "result": {"content": [{"type": "text", "text": "OK: Map rebuilt cleanly"}]}}

    class FakeEngine:
        def __init__(self) -> None:
            self.calls = 0

        async def stream_chat(self, cfg, messages):
            self.calls += 1
            m = re.search(r"@@CMD_[A-Za-z0-9]+@@", messages[0]["content"])
            nonce = m.group(0) if m else "@@CMD_TEST@@"
            if self.calls == 1:
                txt = (
                    "<plan>1. Проверить скрипт.</plan>\n"
                    f"{nonce}\n"
                    '{"type": "mcp_call", "server": "Roblox_Studio", "tool": "script_read", "arguments": {"path": "Server/Missing"}}\n'
                    f"{nonce}\n"
                    '{"type": "final", "continue_editing": false, "answer": "Не удалось из-за ошибки."}'
                )
            else:
                assert "SYSTEM RECOVERY" in messages[-1]["content"]
                txt = (
                    "<plan>1. Обойти ошибку через execute_luau.</plan>\n"
                    f"{nonce}\n"
                    '{"type": "mcp_call", "server": "Roblox_Studio", "tool": "execute_luau", "arguments": {"code": "print(1)"}}\n'
                    f"{nonce}\n"
                    '{"type": "final", "continue_editing": false, "answer": "Карта исправлена и пересобрана."}'
                )
            yield StreamChunk(delta=txt, done=True, input_tokens=10, output_tokens=10)

    async def run() -> None:
        cfg = CLIConfig(workspace_path=str(tmp_dir), max_iterations=10)
        eng = FakeEngine()
        cs = ContextStore(eng)
        orch = AgentOrchestrator(eng, cs, WorkspaceTools(eng, cs), SkillsManager(), FakeMCP())
        finals = []
        async for ev in orch.run_stream(cfg, "Исправь карту в студии"):
            if ev.get("event") == "final":
                finals.append(ev)
        assert eng.calls == 2, f"Expected recovery turn 2, got {eng.calls}"
        assert finals and "Карта исправлена" in finals[-1]["answer"]

    asyncio.run(run())


def test_remote_vps_and_persistent_swarm(tmp_dir: Path) -> None:
    import asyncio
    import threading
    from mimicode.remote import RemoteClient, create_remote_server, encode_remote_code
    from mimicode.swarm_engine import SwarmBoard, build_swarm_roster

    # 1. End-to-end Remote VPS server + RemoteClient
    remote_dir = tmp_dir / "vps_workspace"
    remote_dir.mkdir(parents=True, exist_ok=True)
    srv, tok = create_remote_server(remote_dir, bind="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        code = encode_remote_code("127.0.0.1", port, tok)
        assert code.startswith("MIMI-RMT-")

        async def check_remote() -> None:
            client = await RemoteClient.connect(code)
            r1 = await client.call_async("create_file", {"file": "hello.txt", "content": "line1\nline2\n"})
            assert r1["ok"] is True
            r2 = await client.call_async("read_file", {"file": "hello.txt"})
            assert r2["ok"] is True and "line1" in r2["content"]
            r3 = await client.call_async("add_change", {"file": "hello.txt", "place": "line2", "replacement": "line2_fixed"})
            assert r3["ok"] is True
            assert "line2_fixed" in (remote_dir / "hello.txt").read_text(encoding="utf-8")

        asyncio.run(check_remote())
    finally:
        srv.shutdown()
        srv.server_close()

    # 2. Persistent /swarm session + @agent mentions + /unswarm
    board = SwarmBoard()
    roster = build_swarm_roster(2, 3, ["Архитектор", "Верстальщик"])
    board.reset("Тест", roster)
    assert board.session_active is True
    pinged_by_name = board.resolve_mentions("@Агент-2 проверь CSS")
    assert len(pinged_by_name) == 1 and pinged_by_name[0].name == "Агент-2"
    pinged_by_role = board.resolve_mentions("@Верстальщик поправь отступы")
    assert len(pinged_by_role) == 1 and pinged_by_role[0].role == "Верстальщик"
    board.stop_session()
    assert board.session_active is False


if __name__ == "__main__":
    test_nda_no_vendor_leaks()
    test_config_customization()
    with tempfile.TemporaryDirectory() as td:
        test_parser_and_tools(Path(td))
        test_error_recovery_does_not_abort(Path(td))
        test_remote_vps_and_persistent_swarm(Path(td))
        test_tui_fullscreen_and_picker(Path(td))
    print("ALL_CLI_TESTS_PASSED")
