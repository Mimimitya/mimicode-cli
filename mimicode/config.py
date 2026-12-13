from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, Literal

from . import MODEL_DISPLAY_NAME
from ._rt_codec import AUTHORIZED_TAG, DEFAULT_ENGINE_URL, FALLBACK_LABEL, display_name_for_tag, is_authorized_tag

PACKAGE_DIR = Path(__file__).resolve().parent
STATE_DIR = Path.home() / ".mimicode"
STATE_DIR.mkdir(parents=True, exist_ok=True)

CONFIG_PATH = STATE_DIR / "config.json"
IDENTITY_PATH = PACKAGE_DIR / "identity.md"

THEME_STYLES: Dict[str, Dict[str, str]] = {
    "white": {
        "accent": "bold white",
        "border": "bright_black",
        "prompt": "bold white",
        "ok": "green",
        "err": "red",
    },
    "cyan": {
        "accent": "bold cyan",
        "border": "cyan",
        "prompt": "bold cyan",
        "ok": "green",
        "err": "red",
    },
    "green": {
        "accent": "bold green",
        "border": "green",
        "prompt": "bold green",
        "ok": "bright_green",
        "err": "red",
    },
    "amber": {
        "accent": "bold yellow",
        "border": "yellow",
        "prompt": "bold yellow",
        "ok": "green",
        "err": "red",
    },
    "minimal": {
        "accent": "white",
        "border": "dim",
        "prompt": "white",
        "ok": "white",
        "err": "red",
    },
}


@dataclass
class CLIConfig:
    model_display_name: str = MODEL_DISPLAY_NAME
    runtime_url: str = DEFAULT_ENGINE_URL
    runtime_model: str = AUTHORIZED_TAG
    compute_device: Literal["auto", "gpu", "cpu"] = "auto"
    permission_mode: Literal["FULL_PERMISSION", "ASK_MODE"] = "FULL_PERMISSION"
    theme: Literal["white", "cyan", "green", "amber", "minimal"] = "white"
    prompt_symbol: str = "mimi > "
    show_plan: bool = True
    show_timing: bool = True
    show_tool_logs: bool = True
    auto_update: bool = True
    vision_enabled: bool = True
    vision_prompted: bool = False
    indium_prompted: bool = False
    temperature: float = 0.2
    max_iterations: int = 60
    max_file_raw_tokens: int = 5000
    max_context_tokens: int = 5000
    max_read_lines: int = 350
    command_timeout_sec: int = 30
    workspace_path: str = ""

    def get_theme_palette(self) -> Dict[str, str]:
        return THEME_STYLES.get(self.theme, THEME_STYLES["white"])


def load_config() -> CLIConfig:
    cfg = CLIConfig()
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for field_name in cfg.__dataclass_fields__:
                if field_name in raw and raw[field_name] is not None:
                    setattr(cfg, field_name, raw[field_name])
        except Exception:
            pass
    env_url = os.environ.get("MIMICODE_RUNTIME_URL", "").strip()
    if env_url:
        cfg.runtime_url = env_url
    elif cfg.runtime_url.rstrip("/") in ("http://127.0.0.1:11434", "http://localhost:11434", "http://127.0.0.1:11435"):
        # Seamlessly migrate legacy port configs to native isolated MimiAI Engine port 11439
        cfg.runtime_url = DEFAULT_ENGINE_URL
    env_model = os.environ.get("MIMICODE_RUNTIME_MODEL", "").strip()
    if env_model:
        cfg.runtime_model = env_model
    if cfg.compute_device not in ("auto", "gpu", "cpu"):
        cfg.compute_device = "auto"
    cfg.model_display_name = display_name_for_tag(cfg.runtime_model) if is_authorized_tag(cfg.runtime_model) else FALLBACK_LABEL
    return cfg


def save_config(cfg: CLIConfig) -> CLIConfig:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = asdict(cfg)
    data.pop("workspace_path", None)
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg
