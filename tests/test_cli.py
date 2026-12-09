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
    forbidden = ["qwen", "deepseek", "openai", "openrouter", "quartz", "sapphire", "diamond"]
    files_to_scan = list((ROOT / "mimicode").glob("*.py")) + [
        IDENTITY_PATH,
        ROOT / "README.md",
        ROOT / "install.sh",
        ROOT / "install.ps1",
        ROOT / "pyproject.toml",
    ]
    for path in files_to_scan:
        content = path.read_text(encoding="utf-8").lower()
        for word in forbidden:
            assert word not in content, f"NDA leak '{word}' found in {path}"


def test_config_customization() -> None:
    cfg = CLIConfig()
    assert cfg.model_display_name == MODEL_DISPLAY_NAME == "MimiAI Graphite 2.3"
    assert set(THEME_STYLES.keys()) >= {"white", "cyan", "green", "amber", "minimal"}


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


if __name__ == "__main__":
    test_nda_no_vendor_leaks()
    test_config_customization()
    with tempfile.TemporaryDirectory() as td:
        test_parser_and_tools(Path(td))
    print("ALL_CLI_TESTS_PASSED")
