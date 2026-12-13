from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable, List, Optional, Tuple

from rich.syntax import Syntax
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, DirectoryTree, Input, Markdown, OptionList, Select, Static, Switch, TextArea
from textual.widgets.option_list import Option

from . import MODEL_DISPLAY_NAME, __version__
from ._rt_codec import (
    AUTHORIZED_TAG,
    INDIUM_DISPLAY_NAME,
    INDIUM_TAG,
    VISION_DISPLAY_NAME,
    display_name_for_tag,
    get_system_ram_gb,
    install_indium_weights_sync,
    is_indium_eligible,
    is_indium_installed_local,
    restart_engine_for_device,
    stop_all_engine_processes,
)
from .chat_store import ChatSession, ChatStore
from .config import CLIConfig, THEME_STYLES, load_config, save_config
from .context_store import ContextStore
from .engine import GraphiteEngine
from .mcp_manager import MCPManager
from .native_bridge import has_native_core
from .orchestrator import AgentOrchestrator
from .preflight import collect_preflight_snapshot
from .remote import RemoteClient
from .skills_manager import SkillsManager
from .swarm_engine import SwarmBoard, SwarmCoordinator
from .tools import WorkspaceTools
from .updater import apply_incremental_update, check_for_updates
from .voice import VoiceDictationEngine

MIMIAI_BANNER = (
    "███╗   ███╗██╗███╗   ███╗██╗ █████╗ ██╗\n"
    "████╗ ████║██║████╗ ████║██║██╔══██╗██║\n"
    "██╔████╔██║██║██╔████╔██║██║███████║██║\n"
    "██║╚██╔╝██║██║██║╚██╔╝██║██║██╔══██║██║\n"
    "██║ ╚═╝ ██║██║██║ ╚═╝ ██║██║██║  ██║██║\n"
    "╚═╝     ╚═╝╚═╝╚═╝     ╚═╝╚═╝╚═╝  ╚═╝╚═╝"
)

# Unified 8px-tall pixel-art logo: mascot (mimaiagent.pixil) + MIMIAI wordmark on the exact same 8px grid
_LOGO_GRID = [
    "B....B...WW...WW..WW..WW...WW..WW...AAAA...AA",
    "B.YY.B...WWW.WWW..WW..WWW.WWW..WW..AAAAAA..AA",
    "BBBBBB...WWWWWWW..WW..WWWWWWW..WW..AA..AA..AA",
    "BBBBBB...WW.W.WW..WW..WW.W.WW..WW..AA..AA..AA",
    "B.BB.B...WW...WW..WW..WW...WW..WW..AAAAAA..AA",
    "BBBBBB...WW...WW..WW..WW...WW..WW..AAAAAA..AA",
    "B.BB.B...WW...WW..WW..WW...WW..WW..AA..AA..AA",
    "B....B...WW...WW..WW..WW...WW..WW..AA..AA..AA",
]


def build_mimiai_banner(accent_hex: str = "#FFFFFF") -> Text:
    """Renders the unified 4-row (8px) pixel-art mascot + MIMIAI wordmark in matching style and height."""
    palette = {
        "B": "#709AD1",
        "Y": "#FFC20E",
        "W": accent_hex,
        "A": "#709AD1",
    }
    out = Text()
    for y in range(0, len(_LOGO_GRID), 2):
        top = _LOGO_GRID[y]
        bot = _LOGO_GRID[y + 1]
        for t_ch, b_ch in zip(top, bot):
            tc = palette.get(t_ch)
            bc = palette.get(b_ch)
            if tc and bc:
                if tc == bc:
                    out.append("█", style=tc)
                else:
                    out.append("▀", style=f"{tc} on {bc}")
            elif tc:
                out.append("▀", style=tc)
            elif bc:
                out.append("▄", style=bc)
            else:
                out.append(" ")
        if y < len(_LOGO_GRID) - 2:
            out.append("\n")
    return out

THEME_ACCENT_HEX = {
    "white": "#FFFFFF",
    "cyan": "#22D3EE",
    "green": "#4ADE80",
    "amber": "#FBBF24",
    "minimal": "#D4D4D8",
}

SLASH_COMMANDS: List[Tuple[str, str]] = [
    ("/plan", "Пошаговый план и выполнение"),
    ("/swarm", "Запустить команду агентов (работает до /unswarm, пинг через @)"),
    ("/unswarm", "Остановить и распустить команду агентов"),
    ("/chat", "Открыть живой чат команды агентов (доступно в работе)"),
    ("/remote", "Подключить удалённый VPS/VDS: /remote <код> или /remote off"),
    ("/vision", "Запустить MimiAI Vision 1-o (/vision <цель>, /vision install|on|off)"),
    ("/model", "Выбрать активную модель (стрелками или мышью)"),
    ("/indium", "Установить / активировать MimiAI Indium 2.5"),
    ("/permissions", "Разрешения на правки файлов (auto / ask)"),
    ("/update", "Обновление CLI (/update или /update indium для установки Indium 2.5)"),
    ("/chats", "Список актуальных чатов (продолжить общение)"),
    ("/new", "Начать новый чат в текущей папке"),
    ("/skill", "Авто-установка скилла по ссылке GitHub или файлу"),
    ("/mcp", "Авто-подключение MCP-сервера по ссылке или команде"),
    ("/folder", "Выбрать или создать папку проекта"),
    ("/config", "Настройки и кастомизация CLI"),
    ("/skills", "Список установленных $скиллов"),
    ("/mcps", "Список подключенных $mcp серверов"),
    ("/doctor", "Диагностика MimiAI Graphite 2.3"),
    ("/context", "Состояние памяти context.json"),
    ("/clear", "Очистить экран чата"),
    ("/exit", "Выход"),
]


def pick_folder_native_os(initial_dir: Path) -> Optional[Path]:
    """Opens the native OS folder chooser (Windows Explorer, macOS Finder, Linux Zenity/Tk)."""
    # 1. macOS Finder via AppleScript
    if sys.platform == "darwin" and shutil.which("osascript"):
        try:
            res = subprocess.run(
                ["osascript", "-e", 'POSIX path of (choose folder with prompt "Выберите папку проекта")'],
                capture_output=True,
                text=True,
                check=False,
            )
            out = res.stdout.strip()
            if out:
                return Path(out).resolve()
        except Exception:
            pass

    # 2. Linux zenity / kdialog
    if sys.platform.startswith("linux"):
        if shutil.which("zenity"):
            try:
                res = subprocess.run(
                    ["zenity", "--file-selection", "--directory", f"--filename={initial_dir}/"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    return Path(res.stdout.strip()).resolve()
            except Exception:
                pass
        if shutil.which("kdialog"):
            try:
                res = subprocess.run(
                    ["kdialog", "--getexistingdirectory", str(initial_dir)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    return Path(res.stdout.strip()).resolve()
            except Exception:
                pass

    # 3. Cross-platform Tkinter native folder dialog (Windows Explorer native dialog on Win10/11)
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        picked = filedialog.askdirectory(
            initialdir=str(initial_dir),
            title="MimiAI — Выберите папку проекта",
            mustexist=False,
        )
        root.destroy()
        if picked:
            return Path(picked).resolve()
    except Exception:
        pass
    return None


def read_text_from_clipboard() -> str:
    """Reads full multi-line UTF-8 text from the OS clipboard (Windows / macOS / Linux)."""
    try:
        if os.name == "nt":
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                capture_output=True,
                timeout=3,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                for enc in ("utf-8", "cp1251", "cp866"):
                    try:
                        return res.stdout.decode(enc)
                    except UnicodeDecodeError:
                        continue
                return res.stdout.decode("utf-8", errors="replace")
        elif sys.platform == "darwin" and shutil.which("pbpaste"):
            res = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3, check=False)
            if res.returncode == 0:
                return res.stdout
        else:
            for cmd in (["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]):
                if shutil.which(cmd[0]):
                    res = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
                    if res.returncode == 0:
                        return res.stdout
    except Exception:
        pass
    return ""


def read_image_from_clipboard() -> Optional[Tuple[Path, int, int]]:
    """
    Checks the OS clipboard for an image (screenshot or copied image file).
    If present, saves it as PNG in ~/.mimicode/attachments/ and returns (path, width, height).
    """
    attach_dir = Path.home() / ".mimicode" / "attachments"
    attach_dir.mkdir(parents=True, exist_ok=True)
    img_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

    # 1. Pillow ImageGrab (Windows & macOS — supports screenshots AND copied image files)
    try:
        from PIL import Image, ImageGrab  # type: ignore

        clip = ImageGrab.grabclipboard()
        if isinstance(clip, Image.Image):
            out = attach_dir / f"img_{time.strftime('%Y%m%d_%H%M%S')}_{int((time.time() % 1) * 1000):03d}.png"
            clip.save(out, format="PNG")
            return out, clip.width, clip.height
        if isinstance(clip, list):
            for item in clip:
                p = Path(str(item))
                if p.exists() and p.is_file() and p.suffix.lower() in img_exts:
                    with Image.open(p) as im:
                        out = attach_dir / f"img_{time.strftime('%Y%m%d_%H%M%S')}_{p.stem[:20]}.png"
                        im.save(out, format="PNG")
                        return out, im.width, im.height
    except Exception:
        pass

    # 2. Windows PowerShell fallback (if Pillow is unavailable)
    if os.name == "nt":
        try:
            out = attach_dir / f"img_{time.strftime('%Y%m%d_%H%M%S')}.png"
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "if ([System.Windows.Forms.Clipboard]::ContainsImage()) { "
                "$img = [System.Windows.Forms.Clipboard]::GetImage(); "
                f"$img.Save('{str(out)}', [System.Drawing.Imaging.ImageFormat]::Png); "
                "Write-Output ($img.Width.ToString() + 'x' + $img.Height.ToString()) }"
            )
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=4, check=False)
            dims = (res.stdout or "").strip()
            if dims and "x" in dims and out.exists() and out.stat().st_size > 0:
                w_s, h_s = dims.split("x", 1)
                return out, int(w_s), int(h_s)
        except Exception:
            pass

    # 3. Linux Wayland / X11 fallback
    if sys.platform.startswith("linux"):
        for cmd in (["wl-paste", "-t", "image/png"], ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"]):
            if shutil.which(cmd[0]):
                try:
                    res = subprocess.run(cmd, capture_output=True, timeout=3, check=False)
                    if res.returncode == 0 and res.stdout and res.stdout.startswith(b"\x89PNG"):
                        out = attach_dir / f"img_{time.strftime('%Y%m%d_%H%M%S')}.png"
                        out.write_bytes(res.stdout)
                        return out, 0, 0
                except Exception:
                    pass
    return None


def _try_image_from_path_text(raw: str) -> Optional[Tuple[Path, int, int]]:
    """Detects a pasted or drag-and-dropped image file path (e.g. 'C:\\...\\pic.png' or '\"/path/img.jpg\"')."""
    cleaned = (raw or "").strip().strip('"').strip("'").strip()
    if not cleaned or "\n" in cleaned or len(cleaned) > 400:
        return None
    img_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
    p = Path(cleaned)
    if p.suffix.lower() not in img_exts:
        return None
    if not (p.exists() and p.is_file()):
        return None
    attach_dir = Path.home() / ".mimicode" / "attachments"
    attach_dir.mkdir(parents=True, exist_ok=True)
    out = attach_dir / f"img_{time.strftime('%Y%m%d_%H%M%S')}_{p.stem[:20]}.png"
    try:
        from PIL import Image  # type: ignore

        with Image.open(p) as im:
            im.save(out, format="PNG")
            return out, im.width, im.height
    except Exception:
        shutil.copy2(p, out)
        return out, 0, 0


def pick_image_native_os() -> Optional[Tuple[Path, int, int]]:
    """Opens native OS file dialog to pick an image if clipboard has no image."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        picked = filedialog.askopenfilename(
            title="MimiAI — Выберите изображение",
            filetypes=[("Изображения", "*.png *.jpg *.jpeg *.webp *.bmp *.gif"), ("Все файлы", "*.*")],
        )
        root.destroy()
        if picked:
            return _try_image_from_path_text(picked)
    except Exception:
        pass
    return None


class ChatTextArea(TextArea):
    """Multi-line prompt box where Enter submits, Shift+Enter adds a newline, and Ctrl+V / Alt+V / Drag&Drop attaches images."""

    class Submitted(events.Message):
        def __init__(self, control: "ChatTextArea", value: str) -> None:
            super().__init__()
            self._control = control
            self.value = value

        @property
        def control(self) -> "ChatTextArea":
            return self._control

    class ImagePasted(events.Message):
        def __init__(self, control: "ChatTextArea", path: Path, width: int, height: int) -> None:
            super().__init__()
            self._control = control
            self.path = path
            self.width = width
            self.height = height

        @property
        def control(self) -> "ChatTextArea":
            return self._control

    def action_paste(self) -> None:
        """Override TextArea's built-in Ctrl+V action to attach clipboard images first, then paste full UTF-8 text."""
        img = read_image_from_clipboard()
        if img is not None:
            p, w, h = img
            self.post_message(self.ImagePasted(self, p, w, h))
            return
        clip = read_text_from_clipboard()
        if clip:
            as_img = _try_image_from_path_text(clip)
            if as_img is not None:
                p, w, h = as_img
                self.post_message(self.ImagePasted(self, p, w, h))
                return
            self.insert(clip)

    def on_paste(self, event: events.Paste) -> None:
        raw = event.text or ""
        if not raw.strip():
            img = read_image_from_clipboard()
            if img is not None:
                p, w, h = img
                self.post_message(self.ImagePasted(self, p, w, h))
            event.stop()
            event.prevent_default()
            return
        as_img = _try_image_from_path_text(raw)
        if as_img is not None:
            p, w, h = as_img
            self.post_message(self.ImagePasted(self, p, w, h))
            event.stop()
            event.prevent_default()
            return
        self.insert(raw)
        event.stop()
        event.prevent_default()

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "ctrl+v":
            self.action_paste()
            event.stop()
            event.prevent_default()
            return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self, self.text))
            return
        if event.key in ("shift+enter", "ctrl+j"):
            self.insert("\n")
            event.stop()
            event.prevent_default()
            return
        await super()._on_key(event)


def copy_text_to_clipboard(text: str) -> bool:
    """Copies text to the OS clipboard on Windows, macOS, and Linux."""
    try:
        if os.name == "nt":
            subprocess.run(["clip"], input=text.encode("utf-16le"), check=True)
            return True
        if sys.platform == "darwin" and shutil.which("pbcopy"):
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True
        for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, input=text.encode("utf-8"), check=True)
                return True
    except Exception:
        pass
    return False


class CodeBlockWidget(Vertical):
    """Grey callout code block with a top header bar and a Copy button above the code."""

    DEFAULT_CSS = """
    CodeBlockWidget {
        height: auto;
        background: #1A1A20;
        margin: 1 4 1 0;
        padding: 0;
    }
    CodeBlockWidget .cb-head {
        height: 3;
        background: #25252D;
        padding: 0 2;
        align: left middle;
    }
    CodeBlockWidget .cb-lang {
        width: 1fr;
        color: #A1A1AA;
        text-style: bold;
    }
    CodeBlockWidget .cb-copy {
        min-width: 10;
        height: 1;
        background: #34343E;
        color: #FFFFFF;
        border: none;
        padding: 0 2;
    }
    CodeBlockWidget .cb-body {
        padding: 1 2;
        background: #1A1A20;
        color: #E4E4E7;
    }
    """

    def __init__(self, code: str, lang: str = "code") -> None:
        super().__init__()
        self.code = code
        self.lang = (lang or "code").strip()

    def compose(self) -> ComposeResult:
        with Horizontal(classes="cb-head"):
            yield Static(self.lang, classes="cb-lang")
            yield Button("Copy", classes="cb-copy")
        yield Static(
            Syntax(self.code, self.lang if self.lang != "code" else "text", theme="monokai", word_wrap=True),
            classes="cb-body",
        )

    @on(Button.Pressed, ".cb-copy")
    def _on_copy(self, event: Button.Pressed) -> None:
        if not copy_text_to_clipboard(self.code):
            try:
                self.app.copy_to_clipboard(self.code)
            except Exception:
                pass
        btn = event.button
        btn.label = "Copied!"
        self.set_timer(1.5, lambda: setattr(btn, "label", "Copy"))


class FolderOnlyTree(DirectoryTree):
    """DirectoryTree showing only folders for clean project selection."""

    def filter_paths(self, paths: Iterable[Path]) -> Iterable[Path]:
        result = []
        for p in paths:
            try:
                if p.is_dir() and not p.name.startswith("."):
                    result.append(p)
            except OSError:
                continue
        return result


class FolderPickerScreen(Screen[Path]):
    """Fullscreen startup screen: MimiAI block logo + folder explorer / create new folder."""

    CSS = """
    FolderPickerScreen {
        background: #000000;
        color: #FFFFFF;
        align: center middle;
    }
    #picker-root {
        width: 96%;
        max-width: 104;
        height: 94%;
        background: #0B0B0D;
        padding: 1 3;
    }
    #picker-logo {
        text-align: center;
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #picker-subtitle {
        text-align: center;
        color: #A1A1AA;
        margin-bottom: 1;
    }
    #picker-nav {
        height: 3;
        margin-bottom: 1;
    }
    #picker-path {
        width: 1fr;
        background: #16161A;
        border: none;
        color: #FFFFFF;
    }
    #btn-up {
        width: 12;
        margin-right: 1;
        background: #1E1E24;
        color: #FFFFFF;
        border: none;
    }
    #btn-sys-explorer {
        width: 24;
        margin-left: 1;
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    #folder-tree {
        height: 1fr;
        background: #111114;
        border: none;
        padding: 1;
        margin-bottom: 1;
    }
    #create-row {
        height: 3;
        margin-bottom: 1;
    }
    #new-folder-input {
        width: 1fr;
        background: #16161A;
        border: none;
        color: #FFFFFF;
        margin-right: 1;
    }
    #btn-create {
        width: 22;
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    #action-row {
        height: 3;
        align: center middle;
    }
    #btn-open {
        width: 28;
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
        border: none;
        margin-right: 1;
    }
    #btn-chats {
        width: 24;
        background: #232329;
        color: #FFFFFF;
        border: none;
        margin-right: 1;
    }
    #btn-quit {
        width: 14;
        background: #1E1E24;
        color: #A1A1AA;
        border: none;
    }
    #picker-error {
        text-align: center;
        color: #FF453A;
        height: 1;
    }
    """

    def __init__(self, initial_dir: Path, chat_store: ChatStore) -> None:
        super().__init__()
        self.current_root = initial_dir.resolve()
        self.selected_dir = self.current_root
        self.chat_store = chat_store

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-root"):
            yield Static(build_mimiai_banner("#FFFFFF"), id="picker-logo")
            yield Static(
                f"{MODEL_DISPLAY_NAME}  ·  Выберите папку проекта или создайте новую",
                id="picker-subtitle",
            )
            with Horizontal(id="picker-nav"):
                yield Button(".. Вверх", id="btn-up")
                yield Input(value=str(self.selected_dir), id="picker-path", placeholder="Путь к папке проекта")
                yield Button("Проводник системы", id="btn-sys-explorer")
            yield FolderOnlyTree(str(self.current_root), id="folder-tree")
            with Horizontal(id="create-row"):
                yield Input(placeholder="Имя новой папки внутри выбранной...", id="new-folder-input")
                yield Button("Создать новую", id="btn-create")
            yield Static("", id="picker-error")
            with Horizontal(id="action-row"):
                yield Button("Открыть выбранную папку", id="btn-open")
                yield Button(f"Актуальные чаты ({len(self.chat_store.list_recent())})", id="btn-chats")
                yield Button("Выход", id="btn-quit")

    @on(DirectoryTree.DirectorySelected)
    def _on_dir_selected(self, event: DirectoryTree.DirectorySelected) -> None:
        self.selected_dir = Path(event.path).resolve()
        self.query_one("#picker-path", Input).value = str(self.selected_dir)
        self.query_one("#picker-error", Static).update("")

    @on(Button.Pressed, "#btn-up")
    def _on_up(self) -> None:
        parent = self.current_root.parent
        if parent and parent != self.current_root:
            self.current_root = parent
            self.selected_dir = parent
            tree = self.query_one("#folder-tree", FolderOnlyTree)
            tree.path = str(parent)
            tree.reload()
            self.query_one("#picker-path", Input).value = str(parent)

    @on(Button.Pressed, "#btn-sys-explorer")
    def _on_sys_explorer(self) -> None:
        self._launch_native_picker()

    @work(exclusive=True)
    async def _launch_native_picker(self) -> None:
        err = self.query_one("#picker-error", Static)
        err.update("Открываю системный проводник...")
        loop = asyncio.get_running_loop()
        picked = await loop.run_in_executor(None, pick_folder_native_os, self.selected_dir)
        err.update("")
        if picked:
            self.selected_dir = picked
            self.current_root = picked
            self.query_one("#picker-path", Input).value = str(picked)
            tree = self.query_one("#folder-tree", FolderOnlyTree)
            tree.path = str(picked)
            tree.reload()

    @on(Button.Pressed, "#btn-create")
    def _on_create(self) -> None:
        name = self.query_one("#new-folder-input", Input).value.strip()
        err = self.query_one("#picker-error", Static)
        if not name:
            err.update("Введите название новой папки.")
            return
        base_text = self.query_one("#picker-path", Input).value.strip()
        base_dir = Path(base_text).expanduser().resolve() if base_text else self.selected_dir
        try:
            new_dir = (base_dir / name).resolve()
            new_dir.mkdir(parents=True, exist_ok=True)
            self.dismiss(new_dir)
        except Exception as exc:
            err.update(f"Ошибка создания папки: {exc}")

    @on(Button.Pressed, "#btn-open")
    def _on_open(self) -> None:
        raw = self.query_one("#picker-path", Input).value.strip()
        err = self.query_one("#picker-error", Static)
        target = Path(raw).expanduser().resolve() if raw else self.selected_dir
        if not target.exists():
            try:
                target.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                err.update(f"Не удалось открыть/создать папку: {exc}")
                return
        if not target.is_dir():
            err.update("Указанный путь не является папкой.")
            return
        self.dismiss(target)

    @on(Input.Submitted, "#picker-path")
    def _on_path_submit(self) -> None:
        self._on_open()

    @on(Input.Submitted, "#new-folder-input")
    def _on_new_submit(self) -> None:
        self._on_create()

    @on(Button.Pressed, "#btn-chats")
    def _on_open_chats(self) -> None:
        def _after_chat(chat_id: Optional[str]) -> None:
            if chat_id:
                self.dismiss(("chat", chat_id))

        self.app.push_screen(ChatsModal(self.chat_store), _after_chat)

    @on(Button.Pressed, "#btn-quit")
    def _on_quit(self) -> None:
        self.app.exit()


class ChatsModal(ModalScreen[Optional[str]]):
    """Modal listing recent chats so the user can resume any started conversation."""

    CSS = """
    ChatsModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.8);
    }
    #chats-box {
        width: 82;
        max-width: 92%;
        height: 76%;
        background: #121216;
        padding: 1 3;
    }
    #chats-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #chats-list {
        height: 1fr;
        background: #0B0B0D;
        border: none;
        margin-bottom: 1;
    }
    #chats-empty {
        color: #71717A;
        margin: 2 0;
    }
    #chats-actions {
        height: 3;
        align: center middle;
    }
    #chats-open {
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
        border: none;
        margin-right: 1;
    }
    #chats-del {
        background: #241012;
        color: #FF6B6B;
        border: none;
        margin-right: 1;
    }
    #chats-close {
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "close", "Закрыть")]

    def __init__(self, chat_store: ChatStore) -> None:
        super().__init__()
        self.chat_store = chat_store
        self.sessions: List[ChatSession] = self.chat_store.list_recent()

    def compose(self) -> ComposeResult:
        with Vertical(id="chats-box"):
            yield Static("Актуальные чаты — выберите, чтобы продолжить общение", id="chats-title")
            if self.sessions:
                ol = OptionList(id="chats-list")
                for s in self.sessions:
                    folder = Path(s.workspace_path).name or s.workspace_path
                    ts = time.strftime("%d.%m %H:%M", time.localtime(s.updated_at))
                    ol.add_option(Option(f"{s.title}  ·  [{folder}]  ·  {len(s.messages)} сообщ.  ·  {ts}", id=s.id))
                yield ol
            else:
                yield Static("Пока нет начатых чатов. Откройте папку и отправьте первое сообщение.", id="chats-empty")
            with Horizontal(id="chats-actions"):
                if self.sessions:
                    yield Button("Продолжить чат", id="chats-open")
                    yield Button("Удалить", id="chats-del")
                yield Button("Закрыть", id="chats-close")

    def action_close(self) -> None:
        self.dismiss(None)

    def _selected_id(self) -> Optional[str]:
        if not self.sessions:
            return None
        ol = self.query_one("#chats-list", OptionList)
        idx = ol.highlighted if ol.highlighted is not None else 0
        if 0 <= idx < len(self.sessions):
            return self.sessions[idx].id
        return None

    @on(OptionList.OptionSelected, "#chats-list")
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        if 0 <= event.option_index < len(self.sessions):
            self.dismiss(self.sessions[event.option_index].id)

    @on(Button.Pressed, "#chats-open")
    def _on_open(self) -> None:
        cid = self._selected_id()
        if cid:
            self.dismiss(cid)

    @on(Button.Pressed, "#chats-del")
    def _on_delete(self) -> None:
        cid = self._selected_id()
        if cid:
            self.chat_store.delete(cid)
            self.dismiss(None)

    @on(Button.Pressed, "#chats-close")
    def _on_close(self) -> None:
        self.dismiss(None)


class SwarmSetupModal(ModalScreen[Optional[dict]]):
    """Setup GUI modal for /swarm: min agents, max agents, optional manual roles, and task."""

    CSS = """
    SwarmSetupModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.82);
    }
    #sw-box {
        width: 80;
        max-width: 92%;
        height: auto;
        max-height: 88%;
        background: #121216;
        padding: 1 3;
    }
    #sw-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #sw-sub {
        color: #A1A1AA;
        margin-bottom: 1;
    }
    .sw-row {
        height: 3;
        align: left middle;
        margin-bottom: 1;
    }
    .sw-label {
        width: 30;
        color: #D4D4D8;
    }
    .sw-input {
        width: 1fr;
        background: #1A1A22;
        color: #FFFFFF;
        border: none;
    }
    #sw-err {
        color: #FF453A;
        height: 1;
    }
    #sw-actions {
        height: 3;
        align: center middle;
        margin-top: 1;
    }
    #sw-start {
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
        border: none;
        margin-right: 2;
    }
    #sw-cancel {
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Отмена")]

    def __init__(self, initial_task: str = "") -> None:
        super().__init__()
        self.initial_task = initial_task

    def compose(self) -> ComposeResult:
        with Vertical(id="sw-box"):
            yield Static("Запуск команды агентов (/swarm)", id="sw-title")
            yield Static("Агенты работают параллельно, общаются в /chat, ставят реакции и делят задачи.", id="sw-sub")
            with Horizontal(classes="sw-row"):
                yield Static("Минимум агентов (1–8)", classes="sw-label")
                yield Input(value="2", id="sw-min", classes="sw-input")
            with Horizontal(classes="sw-row"):
                yield Static("Максимум агентов (1–8)", classes="sw-label")
                yield Input(value="3", id="sw-max", classes="sw-input")
            with Horizontal(classes="sw-row"):
                yield Static("Роли вручную (через запятую)", classes="sw-label")
                yield Input(
                    placeholder="По желанию: Архитектор, Верстальщик, Тестировщик",
                    id="sw-roles",
                    classes="sw-input",
                )
            with Horizontal(classes="sw-row"):
                yield Static("Задача для команды", classes="sw-label")
                yield Input(
                    value=self.initial_task,
                    placeholder="Опишите общую задачу для роя...",
                    id="sw-task",
                    classes="sw-input",
                )
            yield Static("", id="sw-err")
            with Horizontal(id="sw-actions"):
                yield Button("Запустить рой", id="sw-start")
                yield Button("Отмена", id="sw-cancel")

    def on_mount(self) -> None:
        if self.initial_task:
            self.query_one("#sw-min", Input).focus()
        else:
            self.query_one("#sw-task", Input).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    def _on_any_submit(self) -> None:
        self._start()

    @on(Button.Pressed, "#sw-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#sw-start")
    def _start(self) -> None:
        err = self.query_one("#sw-err", Static)
        try:
            min_a = max(1, min(8, int(self.query_one("#sw-min", Input).value.strip() or "2")))
            max_a = max(min_a, min(8, int(self.query_one("#sw-max", Input).value.strip() or "3")))
        except ValueError:
            err.update("Укажите целые числа от 1 до 8 для минимума и максимума агентов.")
            return
        task = self.query_one("#sw-task", Input).value.strip()
        if not task:
            err.update("Введите задачу для команды.")
            return
        roles_raw = self.query_one("#sw-roles", Input).value.strip()
        manual_roles = [r.strip() for r in roles_raw.split(",") if r.strip()] if roles_raw else []
        self.dismiss({"min_agents": min_a, "max_agents": max_a, "manual_roles": manual_roles, "task": task})


class SwarmChatModal(ModalScreen[None]):
    """Live Telegram-style team chat (/chat) — can be opened EVEN while the swarm is running."""

    CSS = """
    SwarmChatModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.85);
    }
    #sc-box {
        width: 92%;
        max-width: 112;
        height: 88%;
        background: #0E0E12;
        padding: 1 2;
    }
    #sc-head {
        height: auto;
        margin-bottom: 1;
    }
    #sc-title {
        color: #FFFFFF;
        text-style: bold;
    }
    #sc-roster {
        color: #A1A1AA;
    }
    #sc-feed {
        height: 1fr;
        background: #070709;
        padding: 1 2;
        margin-bottom: 1;
    }
    .sc-msg {
        background: #16161C;
        padding: 1 2;
        margin-bottom: 1;
    }
    .sc-msg-user {
        background: #FFFFFF;
        color: #000000;
        padding: 1 2;
        margin: 0 0 1 12;
    }
    .sc-reacts {
        color: #A1A1AA;
        margin-top: 0;
    }
    #sc-input-row {
        height: 3;
    }
    #sc-input {
        width: 1fr;
        background: #1A1A22;
        color: #FFFFFF;
        border: none;
        margin-right: 1;
    }
    #sc-close {
        width: 16;
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "close", "Свернуть")]

    def __init__(self, board: SwarmBoard) -> None:
        super().__init__()
        self.board = board
        self._unsub = None

    def compose(self) -> ComposeResult:
        with Vertical(id="sc-box"):
            with Vertical(id="sc-head"):
                yield Static("Чат команды (/chat) — прямой эфир агентов", id="sc-title")
                yield Static(self._roster_text(), id="sc-roster")
            yield VerticalScroll(id="sc-feed")
            with Horizontal(id="sc-input-row"):
                yield Input(placeholder="Написать команде прямо сейчас (Enter — отправить)...", id="sc-input")
                yield Button("Свернуть (Esc)", id="sc-close")

    def _roster_text(self) -> str:
        if not self.board.agents:
            return "Команда еще не запускалась. Введите /swarm для старта."
        state_map = {"working": "работает", "done": "готов", "idle": "ждет", "error": "ошибка"}
        return "  ·  ".join(f"{a.name} ({a.role}): {state_map.get(a.status, a.status)}" for a in self.board.agents)

    def on_mount(self) -> None:
        self._rebuild_feed()
        self._unsub = self.board.subscribe(self._on_board_event)
        self.query_one("#sc-input", Input).focus()

    def on_unmount(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _on_board_event(self, _ev: str, _payload: object) -> None:
        try:
            self.query_one("#sc-roster", Static).update(self._roster_text())
            self._rebuild_feed()
        except Exception:
            pass

    def _rebuild_feed(self) -> None:
        feed = self.query_one("#sc-feed", VerticalScroll)
        feed.remove_children()
        if not self.board.messages:
            feed.mount(Static("Сообщений пока нет. Запустите /swarm.", classes="sc-msg"))
            return
        for m in self.board.messages:
            ts = time.strftime("%H:%M:%S", time.localtime(m.timestamp))
            to_tag = f" → @{m.to}" if m.to and m.to != "all" else ""
            reacts = "  ".join(f"[{k} {v}]" for k, v in m.reactions.items())
            body = f"#{m.id}  {m.sender} ({m.role}){to_tag}  [{ts}]\n{m.text}"
            if reacts:
                body += f"\n{reacts}"
            cls = "sc-msg-user" if m.sender == "Вы" else "sc-msg"
            feed.mount(Static(body, classes=cls))
        feed.scroll_end(animate=False)

    @on(Input.Submitted, "#sc-input")
    def _send_user_msg(self, event: Input.Submitted) -> None:
        txt = event.value.strip()
        if not txt:
            return
        event.input.value = ""
        self.board.post("Вы", "Постановщик", "#FFFFFF", txt)

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#sc-close")
    def _btn_close(self) -> None:
        self.dismiss(None)


class PermissionsModal(ModalScreen[Optional[str]]):
    """Modal for /permissions: choose FULL_PERMISSION (auto) or ASK_MODE (confirm each edit)."""

    CSS = """
    PermissionsModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.8);
    }
    #perm-box {
        width: 68;
        max-width: 92%;
        height: auto;
        background: #121216;
        padding: 1 3;
    }
    #perm-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #perm-desc {
        color: #A1A1AA;
        margin-bottom: 1;
    }
    .perm-choice {
        width: 100%;
        margin-bottom: 1;
        background: #1E1E24;
        color: #FFFFFF;
        border: none;
    }
    #perm-auto {
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
    }
    """

    BINDINGS = [Binding("escape", "close", "Закрыть")]

    def __init__(self, current_mode: str) -> None:
        super().__init__()
        self.current_mode = current_mode

    def compose(self) -> ComposeResult:
        cur_label = "Без разрешений (Авто)" if self.current_mode == "FULL_PERMISSION" else "С подтверждением (Ask)"
        with Vertical(id="perm-box"):
            yield Static("Разрешения на правки (/permissions)", id="perm-title")
            yield Static(f"Текущий режим: {cur_label}", id="perm-desc")
            yield Button("Без разрешений — применять правки сразу (FULL_PERMISSION)", id="perm-auto", classes="perm-choice")
            yield Button("Запрашивать разрешение — показывать diff перед правкой (ASK_MODE)", id="perm-ask", classes="perm-choice")
            yield Button("Отмена", id="perm-cancel", classes="perm-choice")

    def action_close(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#perm-auto")
    def _choose_auto(self) -> None:
        self.dismiss("FULL_PERMISSION")

    @on(Button.Pressed, "#perm-ask")
    def _choose_ask(self) -> None:
        self.dismiss("ASK_MODE")

    @on(Button.Pressed, "#perm-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)


class PatchConfirmModal(ModalScreen[bool]):
    """Inline fullscreen modal for ASK_MODE file diff confirmation."""

    CSS = """
    PatchConfirmModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.8);
    }
    #patch-box {
        width: 88%;
        max-width: 100;
        height: 80%;
        background: #121216;
        padding: 1 2;
    }
    #patch-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #patch-scroll {
        height: 1fr;
        background: #08080A;
        padding: 1;
        margin-bottom: 1;
    }
    #patch-actions {
        height: 3;
        align: center middle;
    }
    #patch-approve {
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
        border: none;
        margin-right: 2;
    }
    #patch-reject {
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [
        Binding("y", "approve", "Применить"),
        Binding("n", "reject", "Отклонить"),
        Binding("escape", "reject", "Отклонить"),
    ]

    def __init__(self, patch: dict) -> None:
        super().__init__()
        self.patch = patch

    def compose(self) -> ComposeResult:
        with Vertical(id="patch-box"):
            yield Static(f"Изменение файла: {self.patch.get('file')} — {self.patch.get('explanation')}", id="patch-title")
            with VerticalScroll(id="patch-scroll"):
                yield Static(Syntax(self.patch.get("diff") or "(новый файл)", "diff", theme="monokai", word_wrap=True))
            with Horizontal(id="patch-actions"):
                yield Button("Применить (Y)", id="patch-approve")
                yield Button("Отклонить (N)", id="patch-reject")

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_reject(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#patch-approve")
    def _btn_approve(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#patch-reject")
    def _btn_reject(self) -> None:
        self.dismiss(False)


class SettingsModal(ModalScreen[bool]):
    """CLI customization settings screen (NO MCP/skill forms — those stay strictly in /mcp and /skill)."""

    CSS = """
    SettingsModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.8);
    }
    #set-box {
        width: 78;
        max-width: 92%;
        height: auto;
        max-height: 86%;
        background: #121216;
        padding: 1 3;
    }
    #set-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    .set-row {
        height: 3;
        align: left middle;
        margin-bottom: 1;
    }
    .set-label {
        width: 28;
        color: #A1A1AA;
    }
    .set-ctrl {
        width: 1fr;
    }
    #set-actions {
        height: 3;
        align: center middle;
        margin-top: 1;
    }
    #set-save {
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
        border: none;
        margin-right: 2;
    }
    #set-cancel {
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Закрыть")]

    def __init__(self, cfg: CLIConfig) -> None:
        super().__init__()
        self.cfg = cfg

    def compose(self) -> ComposeResult:
        with Vertical(id="set-box"):
            yield Static(f"Настройки MimiCode CLI ({self.cfg.model_display_name})", id="set-title")
            with Horizontal(classes="set-row"):
                yield Static("Цветовая тема", classes="set-label")
                yield Select(
                    [(k, k) for k in THEME_STYLES.keys()],
                    value=self.cfg.theme,
                    allow_blank=False,
                    id="set-theme",
                    classes="set-ctrl",
                )
            with Horizontal(classes="set-row"):
                yield Static("Активная модель", classes="set-label")
                model_opts = [(MODEL_DISPLAY_NAME, AUTHORIZED_TAG)]
                if is_indium_installed_local():
                    model_opts.append((INDIUM_DISPLAY_NAME, INDIUM_TAG))
                cur_mod = self.cfg.runtime_model if any(v == self.cfg.runtime_model for _, v in model_opts) else AUTHORIZED_TAG
                yield Select(
                    model_opts,
                    value=cur_mod,
                    allow_blank=False,
                    id="set-model",
                    classes="set-ctrl",
                )
            with Horizontal(classes="set-row"):
                yield Static("Устройство вычислений", classes="set-label")
                yield Select(
                    [
                        ("Авто (GPU / RAM)", "auto"),
                        ("Видеокарта (GPU / VRAM)", "gpu"),
                        ("Оперативная память (CPU / RAM)", "cpu"),
                    ],
                    value=self.cfg.compute_device,
                    allow_blank=False,
                    id="set-compute",
                    classes="set-ctrl",
                )
            with Horizontal(classes="set-row"):
                yield Static("Режим записи файлов", classes="set-label")
                yield Select(
                    [("Авто (FULL_PERMISSION)", "FULL_PERMISSION"), ("Подтверждать (ASK_MODE)", "ASK_MODE")],
                    value=self.cfg.permission_mode,
                    allow_blank=False,
                    id="set-mode",
                    classes="set-ctrl",
                )
            with Horizontal(classes="set-row"):
                yield Static("Показывать блок плана", classes="set-label")
                yield Switch(value=self.cfg.show_plan, id="set-plan")
            with Horizontal(classes="set-row"):
                yield Static("Показывать логи инструментов", classes="set-label")
                yield Switch(value=self.cfg.show_tool_logs, id="set-tools")
            with Horizontal(classes="set-row"):
                yield Static("Показывать время ответа", classes="set-label")
                yield Switch(value=self.cfg.show_timing, id="set-timing")
            with Horizontal(classes="set-row"):
                yield Static("Температура (0.0–1.0)", classes="set-label")
                yield Input(value=str(self.cfg.temperature), id="set-temp", classes="set-ctrl")
            with Horizontal(classes="set-row"):
                yield Static("Адрес локального рантайма", classes="set-label")
                yield Input(value=self.cfg.runtime_url, id="set-url", classes="set-ctrl")
            with Horizontal(id="set-actions"):
                yield Button("Сохранить", id="set-save")
                yield Button("Отмена", id="set-cancel")

    def action_cancel(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#set-cancel")
    def _cancel(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed, "#set-save")
    def _save(self) -> None:
        self.cfg.theme = str(self.query_one("#set-theme", Select).value)  # type: ignore[assignment]
        self.cfg.runtime_model = str(self.query_one("#set-model", Select).value)
        self.cfg.model_display_name = display_name_for_tag(self.cfg.runtime_model)
        self.cfg.compute_device = str(self.query_one("#set-compute", Select).value)  # type: ignore[assignment]
        self.cfg.permission_mode = str(self.query_one("#set-mode", Select).value)  # type: ignore[assignment]
        self.cfg.show_plan = self.query_one("#set-plan", Switch).value
        self.cfg.show_tool_logs = self.query_one("#set-tools", Switch).value
        self.cfg.show_timing = self.query_one("#set-timing", Switch).value
        try:
            self.cfg.temperature = max(0.0, min(1.0, float(self.query_one("#set-temp", Input).value.strip())))
        except ValueError:
            pass
        url_val = self.query_one("#set-url", Input).value.strip()
        if url_val:
            self.cfg.runtime_url = url_val
        save_config(self.cfg)
        self.dismiss(True)


class VisionSetupModal(ModalScreen[Optional[str]]):
    """One-time prompt asking whether to install MimiAI Vision 1-o or skip to save memory."""

    CSS = """
    VisionSetupModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.80);
    }
    #vis-box {
        width: 78;
        height: auto;
        background: #141418;
        padding: 2 3;
    }
    #vis-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #vis-desc {
        color: #A1A1AA;
        margin-bottom: 2;
    }
    #vis-actions {
        height: 3;
        align: left middle;
    }
    #vis-install {
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
        border: none;
        margin-right: 2;
    }
    #vis-skip {
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "skip", "Пропустить")]

    def compose(self) -> ComposeResult:
        with Vertical(id="vis-box"):
            yield Static(f"Установить {VISION_DISPLAY_NAME}?", id="vis-title")
            yield Static(
                f"{VISION_DISPLAY_NAME} используется для анализа изображений, "
                "прикреплённых по Ctrl+V, проверки 3D-моделей, интерфейсов и $computer.\n\n"
                "Можно установить позже командой /vision install.",
                id="vis-desc",
            )
            with Horizontal(id="vis-actions"):
                yield Button(f"Установить {VISION_DISPLAY_NAME}", id="vis-install")
                yield Button("Пропустить", id="vis-skip")

    def action_skip(self) -> None:
        self.dismiss("skip")

    @on(Button.Pressed, "#vis-install")
    def _on_install(self) -> None:
        self.dismiss("install")

    @on(Button.Pressed, "#vis-skip")
    def _on_skip(self) -> None:
        self.dismiss("skip")


class IndiumSetupModal(ModalScreen[Optional[str]]):
    """Optional prompt on 16GB+ RAM machines offering to install flagship MimiAI Indium 2.5."""

    CSS = """
    IndiumSetupModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.80);
    }
    #ind-box {
        width: 80;
        height: auto;
        background: #141418;
        padding: 2 3;
    }
    #ind-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #ind-desc {
        color: #A1A1AA;
        margin-bottom: 2;
    }
    #ind-actions {
        height: 3;
        align: left middle;
    }
    #ind-install {
        background: #FFFFFF;
        color: #000000;
        text-style: bold;
        border: none;
        margin-right: 2;
    }
    #ind-skip {
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "skip", "Пропустить")]

    def __init__(self, ram_gb: float) -> None:
        super().__init__()
        self.ram_gb = ram_gb

    def compose(self) -> ComposeResult:
        with Vertical(id="ind-box"):
            yield Static(f"Доступна новая модель {INDIUM_DISPLAY_NAME}", id="ind-title")
            yield Static(
                f"Ваш компьютер подходит для установки {INDIUM_DISPLAY_NAME}.\n\n"
                "Установить сейчас или остаться на MimiAI Graphite 2.3?\n"
                "Позже можно установить командой /update indium или через /model.",
                id="ind-desc",
            )
            with Horizontal(id="ind-actions"):
                yield Button(f"Установить {INDIUM_DISPLAY_NAME}", id="ind-install")
                yield Button("Пропустить", id="ind-skip")

    def action_skip(self) -> None:
        self.dismiss("skip")

    @on(Button.Pressed, "#ind-install")
    def _on_install(self) -> None:
        self.dismiss("install")

    @on(Button.Pressed, "#ind-skip")
    def _on_skip(self) -> None:
        self.dismiss("skip")


class ModelPickerModal(ModalScreen[Optional[str]]):
    """Interactive model selector controlled with Up/Down + Enter or mouse click."""

    CSS = """
    ModelPickerModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.80);
    }
    #mod-box {
        width: 64;
        height: auto;
        background: #141418;
        padding: 2 3;
    }
    #mod-title {
        color: #FFFFFF;
        text-style: bold;
        margin-bottom: 1;
    }
    #mod-hint {
        color: #71717A;
        margin-bottom: 1;
    }
    #mod-list {
        height: auto;
        max-height: 10;
        background: #1A1A20;
        color: #FFFFFF;
        border: none;
        margin-bottom: 1;
    }
    #mod-actions {
        height: 3;
        align: left middle;
    }
    #mod-cancel {
        background: #232329;
        color: #FFFFFF;
        border: none;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Закрыть")]

    def __init__(self, current_tag: str) -> None:
        super().__init__()
        self.current_tag = (current_tag or AUTHORIZED_TAG).strip().lower()
        self._tags: List[str] = [AUTHORIZED_TAG, INDIUM_TAG]

    def compose(self) -> ComposeResult:
        ind_installed = is_indium_installed_local()
        g_mark = "● " if self.current_tag.startswith(AUTHORIZED_TAG) else "  "
        i_mark = "● " if self.current_tag.startswith(INDIUM_TAG) else "  "
        i_suffix = "" if ind_installed else "  ·  установить"
        with Vertical(id="mod-box"):
            yield Static("Выбор модели", id="mod-title")
            yield Static("↑/↓ + Enter или клик мышью  ·  Esc — закрыть", id="mod-hint")
            yield OptionList(
                Option(f"{g_mark}{MODEL_DISPLAY_NAME}", id=AUTHORIZED_TAG),
                Option(f"{i_mark}{INDIUM_DISPLAY_NAME}{i_suffix}", id=INDIUM_TAG),
                id="mod-list",
            )
            with Horizontal(id="mod-actions"):
                yield Button("Отмена", id="mod-cancel")

    def on_mount(self) -> None:
        ol = self.query_one("#mod-list", OptionList)
        ol.highlighted = 1 if self.current_tag.startswith(INDIUM_TAG) else 0
        ol.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#mod-cancel")
    def _on_cancel(self) -> None:
        self.dismiss(None)

    @on(OptionList.OptionSelected, "#mod-list")
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._tags):
            self.dismiss(self._tags[idx])


class MimiTUIApp(App):
    """Fullscreen terminal interface for MimiCode CLI (no raw terminal visible)."""

    CSS = """
    Screen {
        background: #000000;
        color: #FFFFFF;
    }
    #top-header {
        height: auto;
        background: #0B0B0D;
        padding: 1 2;
    }
    #top-logo {
        color: #FFFFFF;
        text-style: bold;
        text-align: center;
    }
    #top-meta {
        color: #8E8E93;
        text-align: center;
        margin-top: 1;
    }
    #chat-scroll {
        height: 1fr;
        background: #000000;
        padding: 1 3;
    }
    .msg-user {
        background: #FFFFFF;
        color: #000000;
        padding: 1 2;
        margin: 1 0 1 12;
        text-style: bold;
    }
    .msg-asst-head {
        color: #FFFFFF;
        text-style: bold;
        margin-top: 1;
    }
    .msg-plan {
        background: #121216;
        color: #A1A1AA;
        padding: 1 2;
        margin: 0 0 1 0;
    }
    .msg-tool {
        background: #101014;
        color: #D4D4D8;
        padding: 0 2;
        margin: 0 0 0 0;
    }
    .msg-answer {
        background: #121216;
        color: #FFFFFF;
        padding: 1 2;
        margin: 1 4 0 0;
    }
    .msg-meta {
        color: #71717A;
        margin: 0 0 1 0;
    }
    .msg-sys {
        background: #141418;
        color: #D4D4D8;
        padding: 1 2;
        margin: 1 0;
    }
    .msg-err {
        background: #241012;
        color: #FF6B6B;
        padding: 1 2;
        margin: 1 0;
    }
    #cmd-popup {
        display: none;
        height: auto;
        max-height: 11;
        background: #141418;
        color: #FFFFFF;
        border: none;
        margin: 0 2 0 2;
        padding: 0 1;
    }
    #cmd-popup.visible {
        display: block;
    }
    #voice-banner {
        display: none;
        height: auto;
        background: #2B1014;
        color: #FF8A8A;
        text-style: bold;
        padding: 0 2;
        margin: 0 2;
    }
    #voice-banner.visible {
        display: block;
    }
    #voice-banner.processing {
        background: #1B1B24;
        color: #E4E4E7;
    }
    #attach-banner {
        display: none;
        height: auto;
        background: #141B24;
        color: #93C5FD;
        padding: 0 2;
        margin: 0 2;
    }
    #attach-banner.visible {
        display: block;
    }
    #input-bar {
        height: auto;
        background: #0B0B0D;
        padding: 1 2 0 2;
    }
    #prompt-input {
        width: 1fr;
        height: 4;
        background: #16161A;
        color: #FFFFFF;
        border: none;
    }
    #bottom-bar {
        height: 3;
        background: #0B0B0D;
        padding: 0 2;
        align: left middle;
    }
    .bottom-btn {
        height: 1;
        min-width: 12;
        background: #1B1B20;
        color: #D4D4D8;
        border: none;
        margin-right: 1;
        padding: 0 2;
    }
    #status-line {
        height: 1;
        color: #71717A;
        padding: 0 1;
        width: 1fr;
    }
    """

    BINDINGS = [
        Binding("ctrl+c", "copy_or_quit", "Копировать / Выход", priority=True),
        Binding("ctrl+v", "paste_smart", "Вставить", priority=True),
        Binding("alt+v", "paste_image", "Прикрепить фото", priority=True),
        Binding("ctrl+o", "change_folder", "Сменить папку"),
        Binding("f8", "toggle_voice", "Голосовая диктовка", priority=True),
        Binding("escape", "stop_current_task", "Остановить работу", priority=True),
    ]

    def __init__(
        self,
        initial_dir: Optional[str] = None,
        skip_picker: bool = False,
        permission: Optional[str] = None,
    ) -> None:
        super().__init__()
        self.cfg: CLIConfig = load_config()
        if permission in ("FULL_PERMISSION", "ASK_MODE"):
            self.cfg.permission_mode = permission
        self.cfg.workspace_path = str(Path(initial_dir or os.getcwd()).expanduser().resolve())
        self.skip_picker = skip_picker
        self._busy = False

        self.engine = GraphiteEngine()
        self.context_store = ContextStore(self.engine)
        self.tools = WorkspaceTools(self.engine, self.context_store)
        self.skills = SkillsManager()
        self.mcp = MCPManager()
        self.chat_store = ChatStore()
        self.active_chat: Optional[ChatSession] = None
        self.swarm_board = SwarmBoard()
        self.orchestrator = AgentOrchestrator(
            engine=self.engine,
            context_store=self.context_store,
            tools=self.tools,
            skills=self.skills,
            mcp=self.mcp,
        )
        self.swarm_coordinator = SwarmCoordinator(self.orchestrator, self.swarm_board)
        self.voice = VoiceDictationEngine()
        self._voice_transcribing = False
        self._voice_timer = None
        self._attached_images: List[Tuple[Path, int, int]] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="top-header"):
            yield Static(build_mimiai_banner(THEME_ACCENT_HEX.get(self.cfg.theme, "#FFFFFF")), id="top-logo")
            yield Static(self._meta_text(), id="top-meta")
        yield VerticalScroll(id="chat-scroll")
        yield OptionList(id="cmd-popup")
        yield Static("", id="voice-banner")
        yield Static("", id="attach-banner")
        with Vertical(id="input-bar"):
            yield ChatTextArea(
                "",
                id="prompt-input",
                show_line_numbers=False,
            )
        with Horizontal(id="bottom-bar"):
            yield Button("Актуальные чаты", id="btn-main-chats", classes="bottom-btn")
            yield Button("Новый чат", id="btn-main-new", classes="bottom-btn")
            yield Button("Папка", id="btn-main-folder", classes="bottom-btn")
            yield Button("Фото", id="btn-main-photo", classes="bottom-btn")
            yield Static(
                "/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход",
                id="status-line",
            )

    def _meta_text(self) -> str:
        mode = "Авто" if self.cfg.permission_mode == "FULL_PERMISSION" else "Подтверждать"
        label = self.engine.get_display_name(self.cfg)
        loc = f"REMOTE: {self.tools.remote.label}" if self.tools.remote is not None else f"Папка: {self.cfg.workspace_path}"
        sw = f"  ·  SWARM ({len(self.swarm_board.agents)})" if self.swarm_board.session_active else ""
        return f"{label}  ·  {loc}  ·  Файлы: {mode}{sw}"

    def _apply_theme_colors(self) -> None:
        accent = THEME_ACCENT_HEX.get(self.cfg.theme, "#FFFFFF")
        self.query_one("#top-logo", Static).update(build_mimiai_banner(accent))
        self.query_one("#top-meta", Static).update(self._meta_text())

    def on_unmount(self) -> None:
        stop_all_engine_processes()

    def on_mount(self) -> None:
        self._ac_tokens: List[str] = []
        self._ac_prefix_start: int = 0
        self._apply_theme_colors()
        if not self.skip_picker:
            self.push_screen(FolderPickerScreen(Path(self.cfg.workspace_path), self.chat_store), self._on_folder_picked)
        else:
            self.active_chat = self.chat_store.create(self.cfg.workspace_path)
            self._post_welcome()
            self.query_one("#prompt-input", ChatTextArea).focus()
        if self.cfg.auto_update:
            self._check_auto_update_bg()
        self._verify_runtime_bg()

    @work(exclusive=False)
    async def _verify_runtime_bg(self) -> None:
        try:
            await self.engine.check_health(self.cfg)
            self.query_one("#top-meta", Static).update(self._meta_text())
            await self.engine.warmup_model(self.cfg)
            if not self.cfg.indium_prompted and is_indium_eligible() and not is_indium_installed_local() and len(self.screen_stack) == 1:
                ram_gb = get_system_ram_gb()

                def _after_ind_choice(choice: Optional[str]) -> None:
                    self.cfg.indium_prompted = True
                    save_config(self.cfg)
                    if choice == "install":
                        self._install_indium_bg()
                    else:
                        try:
                            scroll = self.query_one("#chat-scroll", VerticalScroll)
                            scroll.mount(
                                Static(
                                    f"{INDIUM_DISPLAY_NAME} пропущена. Установить позже в любой момент: /update indium",
                                    classes="msg-sys",
                                )
                            )
                            scroll.scroll_end(animate=False)
                        except Exception:
                            pass

                self.push_screen(IndiumSetupModal(ram_gb), _after_ind_choice)
                return
            if not self.cfg.vision_prompted and len(self.screen_stack) == 1:
                already = await self.orchestrator.vision.is_installed(self.cfg)
                if already:
                    self.cfg.vision_prompted = True
                    self.cfg.vision_enabled = True
                    save_config(self.cfg)
                else:
                    def _after_vis_choice(choice: Optional[str]) -> None:
                        self.cfg.vision_prompted = True
                        if choice == "install":
                            self.cfg.vision_enabled = True
                            save_config(self.cfg)
                            self._install_vision_bg()
                        else:
                            self.cfg.vision_enabled = False
                            save_config(self.cfg)
                            try:
                                scroll = self.query_one("#chat-scroll", VerticalScroll)
                                scroll.mount(
                                    Static(
                                        f"{VISION_DISPLAY_NAME} пропущена (память сэкономлена). Установить позже: /vision install",
                                        classes="msg-sys",
                                    )
                                )
                                scroll.scroll_end(animate=False)
                            except Exception:
                                pass

                    self.push_screen(VisionSetupModal(), _after_vis_choice)
        except Exception:
            pass

    @work(exclusive=False)
    async def _install_vision_bg(self) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        status_bar = self.query_one("#status-line", Static)
        scroll.mount(Static(f"Запускаю загрузку {VISION_DISPLAY_NAME}...", classes="msg-sys"))
        scroll.scroll_end(animate=False)
        status_bar.update(f"Установка {VISION_DISPLAY_NAME}...")

        def _on_vis_status(msg: str) -> None:
            try:
                self.call_from_thread(status_bar.update, msg)
            except Exception:
                pass

        try:
            res = await self.orchestrator.vision.install(self.cfg, on_status=_on_vis_status)
            if res.get("ok"):
                self.cfg.vision_enabled = True
                self.cfg.vision_prompted = True
                save_config(self.cfg)
                scroll.mount(Static(f"Установлена модель {VISION_DISPLAY_NAME}.", classes="msg-sys"))
            else:
                scroll.mount(Static(f"Ошибка установки {VISION_DISPLAY_NAME}: {res.get('error')}", classes="msg-err"))
            scroll.scroll_end(animate=False)
        finally:
            status_bar.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход")

    @work(exclusive=False)
    async def _check_auto_update_bg(self) -> None:
        info = await check_for_updates(timeout=3.0)
        if info.get("ok") and info.get("available"):
            res = await apply_incremental_update()
            try:
                scroll = self.query_one("#chat-scroll", VerticalScroll)
                if res.get("ok") and res.get("updated"):
                    scroll.mount(
                        Static(
                            f"Автообновление: {res.get('message')} ({info.get('commit_message', '')})\n"
                            "Новые изменения подтянуты — перезапустите mimi при необходимости.",
                            classes="msg-sys",
                        )
                    )
                    scroll.scroll_end(animate=False)
            except Exception:
                pass

    def _on_folder_picked(self, picked: object) -> None:
        if picked is None:
            self.exit()
            return
        if isinstance(picked, tuple) and len(picked) == 2 and picked[0] == "chat":
            self._resume_chat(str(picked[1]))
            return
        folder = Path(str(picked)).resolve()
        self.cfg.workspace_path = str(folder)
        self.active_chat = self.chat_store.create(self.cfg.workspace_path)
        self.query_one("#top-meta", Static).update(self._meta_text())
        self._post_welcome()
        self.query_one("#prompt-input", ChatTextArea).focus()

    def action_copy_or_quit(self) -> None:
        """If text is selected (in input or with mouse on screen), Ctrl+C copies it; otherwise exits."""
        selected = ""
        focused = self.focused
        if isinstance(focused, TextArea) and focused.selected_text:
            selected = focused.selected_text
        if not selected:
            try:
                selected = self.screen.get_selected_text() or ""
            except Exception:
                selected = ""
        if selected:
            if not copy_text_to_clipboard(selected):
                try:
                    self.copy_to_clipboard(selected)
                except Exception:
                    pass
            try:
                self.screen.clear_selection()
            except Exception:
                pass
            try:
                sb = self.query_one("#status-line", Static)
                sb.update("Скопировано в буфер обмена")
                self.set_timer(1.5, lambda: sb.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход"))
            except Exception:
                pass
            return
        self.exit()

    def action_paste_smart(self) -> None:
        """Priority Ctrl+V handler: attaches clipboard image if present, else pastes text into focused input."""
        if len(self.screen_stack) > 1:
            clip = read_text_from_clipboard()
            if clip:
                foc = self.focused
                if isinstance(foc, Input):
                    foc.insert_text_at_cursor(clip.replace("\r\n", " ").replace("\n", " "))
                elif isinstance(foc, TextArea):
                    foc.insert(clip)
            return
        img = read_image_from_clipboard()
        if img is not None:
            self._attached_images.append(img)
            self._refresh_attach_banner()
            return
        clip = read_text_from_clipboard()
        if clip:
            as_img = _try_image_from_path_text(clip)
            if as_img is not None:
                self._attached_images.append(as_img)
                self._refresh_attach_banner()
                return
            try:
                inp = self.query_one("#prompt-input", ChatTextArea)
                inp.insert(clip)
                inp.focus()
            except Exception:
                pass

    def action_paste_image(self) -> None:
        """Alt+V (works even in Windows Terminal where WT intercepts Ctrl+V) — attaches clipboard image or opens picker."""
        if len(self.screen_stack) > 1:
            return
        img = read_image_from_clipboard()
        if img is not None:
            self._attached_images.append(img)
            self._refresh_attach_banner()
            return
        clip = read_text_from_clipboard()
        if clip:
            as_img = _try_image_from_path_text(clip)
            if as_img is not None:
                self._attached_images.append(as_img)
                self._refresh_attach_banner()
                return
        sb = self.query_one("#status-line", Static)
        sb.update("В буфере нет картинки — выберите файл...")
        picked = pick_image_native_os()
        if picked is not None:
            self._attached_images.append(picked)
            self._refresh_attach_banner()
        sb.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход")

    @on(Button.Pressed, "#btn-main-photo")
    def _btn_main_photo(self) -> None:
        self.action_paste_image()

    def action_change_folder(self) -> None:
        self.push_screen(FolderPickerScreen(Path(self.cfg.workspace_path), self.chat_store), self._on_folder_picked)

    def action_stop_current_task(self) -> None:
        """Stops active agent/swarm generation on Escape so the user can immediately type a new prompt."""
        # If a modal screen is open, dismiss it cleanly on Escape
        if len(self.screen_stack) > 1:
            try:
                self.screen.dismiss(None)
            except Exception:
                pass
            return
        # Close command autocomplete popup first if visible
        try:
            popup = self.query_one("#cmd-popup", OptionList)
            if popup.has_class("visible"):
                popup.remove_class("visible")
                popup.clear_options()
                self._ac_tokens = []
                return
        except Exception:
            pass
        # Cancel active voice recording if running
        if self.voice.is_recording:
            if self._voice_timer is not None:
                try:
                    self._voice_timer.stop()
                except Exception:
                    pass
                self._voice_timer = None
            try:
                self.voice.stop_recording_to_wav()
            except Exception:
                pass
            try:
                banner = self.query_one("#voice-banner", Static)
                banner.remove_class("visible")
                banner.remove_class("processing")
                banner.update("")
            except Exception:
                pass
            return
        if not self._busy:
            if self._attached_images:
                self._attached_images.clear()
                self._refresh_attach_banner()
            return
        self.workers.cancel_group(self, "agent")
        self.workers.cancel_group(self, "swarm")
        self._busy = False
        try:
            sb = self.query_one("#status-line", Static)
            sb.update("Остановлено (Esc) — введите новый запрос")
            self.set_timer(2.0, lambda: sb.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход"))
            self.query_one("#prompt-input", ChatTextArea).focus()
        except Exception:
            pass

    def _update_voice_banner(self) -> None:
        if not self.voice.is_recording:
            return
        try:
            banner = self.query_one("#voice-banner", Static)
            sec = int(self.voice.elapsed_sec)
            mins, rem = divmod(sec, 60)
            filled = min(8, max(1, int(round(self.voice.level * 8))))
            meter = "█" * filled + "░" * (8 - filled)
            banner.update(f"● ДИКТОВКА {mins}:{rem:02d} [{meter}]  ·  Говорите... Нажмите F8 для остановки")
        except Exception:
            pass

    def action_toggle_voice(self) -> None:
        """Toggle voice dictation on/off with F8."""
        if self._voice_transcribing:
            return
        banner = self.query_one("#voice-banner", Static)
        if not self.voice.is_recording:
            res = self.voice.start_recording()
            if not res.get("ok"):
                try:
                    scroll = self.query_one("#chat-scroll", VerticalScroll)
                    scroll.mount(Static(f"Голосовая диктовка: {res.get('error')}", classes="msg-err"))
                    scroll.scroll_end(animate=False)
                except Exception:
                    pass
                return
            banner.remove_class("processing")
            banner.add_class("visible")
            banner.update("● ДИКТОВКА 0:00 [█░░░░░░░]  ·  Говорите... Нажмите F8 для остановки")
            self._voice_timer = self.set_interval(0.15, self._update_voice_banner)
        else:
            if self._voice_timer is not None:
                try:
                    self._voice_timer.stop()
                except Exception:
                    pass
                self._voice_timer = None
            self._voice_transcribing = True
            banner.add_class("processing")
            banner.add_class("visible")
            banner.update("Распознавание речи...")
            self._finish_voice_dictation()

    @work(exclusive=False)
    async def _finish_voice_dictation(self) -> None:
        banner = self.query_one("#voice-banner", Static)
        try:
            res = await self.voice.stop_and_transcribe(language="ru")
            if not res.get("ok"):
                scroll = self.query_one("#chat-scroll", VerticalScroll)
                scroll.mount(Static(f"Диктовка: {res.get('error')}", classes="msg-err"))
                scroll.scroll_end(animate=False)
                return
            text = str(res.get("text") or "").strip()
            if text:
                inp = self.query_one("#prompt-input", ChatTextArea)
                prefix = " " if inp.text and not inp.text.endswith((" ", "\n")) else ""
                inp.text = inp.text + prefix + text
                inp.focus()
                sb = self.query_one("#status-line", Static)
                sb.update(f"Диктовка вставлена ({res.get('duration', 0.0):.1f}с)")
                self.set_timer(2.0, lambda: sb.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход"))
            else:
                sb = self.query_one("#status-line", Static)
                sb.update("Речь не распознана (попробуйте говорить громче)")
                self.set_timer(2.0, lambda: sb.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход"))
        finally:
            self._voice_transcribing = False
            banner.remove_class("visible")
            banner.remove_class("processing")
            banner.update("")

    def _build_answer_widgets(self, answer_text: str) -> List[Any]:
        """Splits answer prose into Markdown widgets and fenced code blocks into grey CodeBlockWidgets."""
        raw = str(answer_text or "").strip()
        if not raw:
            return []
        # Strip leaked XML/tool markers that Markdown parsers swallow as invisible HTML
        cleaned = re.sub(r"<[｜|][^>]*>", "", raw).strip() or raw
        pattern = re.compile(r"```([a-zA-Z0-9_+-]*)\r?\n(.*?)```", flags=re.DOTALL)
        pos = 0
        widgets: List[Any] = []
        for m in pattern.finditer(cleaned):
            before = cleaned[pos : m.start()].strip()
            if before:
                widgets.append(Markdown(before, classes="msg-answer"))
            lang = m.group(1) or "code"
            code = m.group(2).rstrip("\r\n")
            widgets.append(CodeBlockWidget(code=code, lang=lang))
            pos = m.end()
        tail = cleaned[pos:].strip()
        if tail:
            widgets.append(Markdown(tail, classes="msg-answer"))
        if not widgets:
            widgets.append(Static(cleaned, classes="msg-answer"))
        return widgets

    def _mount_answer(self, scroll: VerticalScroll, answer_text: str) -> None:
        for w in self._build_answer_widgets(answer_text):
            scroll.mount(w)

    @work(exclusive=True)
    async def _resume_chat(self, chat_id: str) -> None:
        sess = self.chat_store.get(chat_id)
        if not sess:
            return
        self.active_chat = sess
        self.cfg.workspace_path = sess.workspace_path
        self.query_one("#top-meta", Static).update(self._meta_text())
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        await scroll.remove_children()
        await scroll.mount(Static(f"Продолжен чат: {sess.title}  ·  Папка: {sess.workspace_path}", classes="msg-sys"))
        for m in sess.messages:
            if m.get("role") == "user":
                await scroll.mount(Static(f"Вы: {m.get('text', '')}", classes="msg-user"))
            else:
                head_label = str(m.get("model") or self.engine.get_display_name(self.cfg))
                await scroll.mount(Static(head_label, classes="msg-asst-head"))
                if m.get("plan") and self.cfg.show_plan:
                    await scroll.mount(Static(f"ПЛАН\n{m['plan']}", classes="msg-plan"))
                ans_text = str(m.get("answer") or "").strip()
                if not ans_text and m.get("modified_files"):
                    ans_text = "Изменения: " + ", ".join(f"`{x.get('file', '')}`" for x in m["modified_files"])
                if ans_text:
                    for w in self._build_answer_widgets(ans_text):
                        await scroll.mount(w)
                meta_parts = []
                if m.get("elapsed_sec") and self.cfg.show_timing:
                    meta_parts.append(f"Думал {float(m['elapsed_sec']):.1f} сек")
                if m.get("modified_files"):
                    meta_parts.append("Файлы: " + ", ".join(x.get("file", "") for x in m["modified_files"]))
                if meta_parts:
                    await scroll.mount(Static(" · ".join(meta_parts), classes="msg-meta"))
        scroll.scroll_end(animate=False)
        self.query_one("#prompt-input", ChatTextArea).focus()

    def _open_chats_modal(self) -> None:
        def _after(chat_id: Optional[str]) -> None:
            if chat_id:
                self._resume_chat(chat_id)

        self.push_screen(ChatsModal(self.chat_store), _after)

    @on(Button.Pressed, "#btn-main-chats")
    def _btn_main_chats(self) -> None:
        self._open_chats_modal()

    @on(Button.Pressed, "#btn-main-new")
    def _btn_main_new(self) -> None:
        self._start_new_chat()

    @on(Button.Pressed, "#btn-main-folder")
    def _btn_main_folder(self) -> None:
        self.action_change_folder()

    @work(exclusive=True)
    async def _start_new_chat(self) -> None:
        self.active_chat = self.chat_store.create(self.cfg.workspace_path)
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        await scroll.remove_children()
        self._post_welcome()
        self.query_one("#prompt-input", ChatTextArea).focus()

    def _post_welcome(self) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        scroll.mount(
            Static(
                f"Рабочая папка: {self.cfg.workspace_path}\n"
                f"Модель: {MODEL_DISPLAY_NAME}\n"
                "Добавление расширений: /skill <ссылка или файл>, /mcp <ссылка или команда>.",
                classes="msg-sys",
            )
        )
        scroll.scroll_end(animate=False)

    @on(TextArea.Changed, "#prompt-input")
    def _on_input_changed(self, event: TextArea.Changed) -> None:
        self._update_command_popup(event.text_area.text)

    def _update_command_popup(self, text: str) -> None:
        popup = self.query_one("#cmd-popup", OptionList)
        match = re.search(r"(?:^|\s)([/$@])([a-zA-Zа-яА-ЯёЁ0-9_-]*)$", text)
        if not match:
            popup.remove_class("visible")
            popup.clear_options()
            self._ac_tokens = []
            return

        prefix = match.group(1)
        query = match.group(2).lower()
        self._ac_prefix_start = len(text) - len(match.group(2)) - 1

        if prefix == "/":
            candidates = SLASH_COMMANDS
        elif prefix == "@":
            if not self.swarm_board.agents:
                popup.remove_class("visible")
                popup.clear_options()
                self._ac_tokens = []
                return
            candidates = [
                (f"@{ag.name}", f"{ag.role} ({ag.status}) — персональное поручение")
                for ag in self.swarm_board.agents
            ] + [
                (f"@{ag.role}", f"{ag.name} — пинг по роли")
                for ag in self.swarm_board.agents
            ]
        else:
            candidates = [
                ("$computer", "Управление ПК (открыть в Chrome, приложения, клики)"),
            ] + [
                (str(s["ping"]), str(s["description"])) for s in self.skills.list_skills()
            ] + [
                (str(m["ping"]), f"MCP ({m['transport']}, инструментов: {len(m.get('tools', []))})")
                for m in self.mcp.list_servers()
            ]

        filtered = [(tok, desc) for tok, desc in candidates if tok.lower()[1:].startswith(query)]
        if not filtered:
            popup.remove_class("visible")
            popup.clear_options()
            self._ac_tokens = []
            return

        popup.clear_options()
        self._ac_tokens = []
        for tok, desc in filtered[:10]:
            self._ac_tokens.append(tok)
            popup.add_option(Option(f"{tok:<16} {desc}", id=tok))
        popup.highlighted = 0
        popup.add_class("visible")

    def _apply_popup_selection(self, index: Optional[int] = None) -> bool:
        popup = self.query_one("#cmd-popup", OptionList)
        if not popup.has_class("visible") or not self._ac_tokens:
            return False
        idx = popup.highlighted if index is None else index
        if idx is None or idx < 0 or idx >= len(self._ac_tokens):
            idx = 0
        chosen = self._ac_tokens[idx]
        inp = self.query_one("#prompt-input", ChatTextArea)
        prefix_text = inp.text[: self._ac_prefix_start]
        inp.text = f"{prefix_text}{chosen} "
        inp.move_cursor((0, len(inp.text)))
        popup.remove_class("visible")
        popup.clear_options()
        self._ac_tokens = []
        inp.focus()
        return True

    @on(OptionList.OptionSelected, "#cmd-popup")
    def _on_popup_clicked(self, event: OptionList.OptionSelected) -> None:
        self._apply_popup_selection(event.option_index)

    def on_key(self, event: events.Key) -> None:
        popup = self.query_one("#cmd-popup", OptionList)
        if not popup.has_class("visible") or not self._ac_tokens:
            return
        if event.key == "down":
            popup.action_cursor_down()
            event.stop()
            event.prevent_default()
        elif event.key == "up":
            popup.action_cursor_up()
            event.stop()
            event.prevent_default()
        elif event.key == "tab":
            if self._apply_popup_selection():
                event.stop()
                event.prevent_default()
        elif event.key == "escape":
            popup.remove_class("visible")
            popup.clear_options()
            self._ac_tokens = []
            event.stop()
            event.prevent_default()

    def _refresh_attach_banner(self) -> None:
        try:
            banner = self.query_one("#attach-banner", Static)
            if not self._attached_images:
                banner.remove_class("visible")
                banner.update("")
                return
            items = []
            for p, w, h in self._attached_images:
                dim = f" {w}×{h}" if w and h else ""
                items.append(f"{p.name}{dim}")
            banner.update("Изображения: " + ", ".join(items) + "  ·  Esc — убрать")
            banner.add_class("visible")
        except Exception:
            pass

    @on(ChatTextArea.ImagePasted, "#prompt-input")
    def _on_image_pasted(self, event: ChatTextArea.ImagePasted) -> None:
        self._attached_images.append((event.path, event.width, event.height))
        self._refresh_attach_banner()

    @on(ChatTextArea.Submitted, "#prompt-input")
    def _on_submit(self, event: ChatTextArea.Submitted) -> None:
        popup = self.query_one("#cmd-popup", OptionList)
        text = event.value.strip()
        # Allow /chat EVEN WHILE swarm/agent is actively working!
        if text.lower() == "/chat":
            event.control.text = ""
            popup.remove_class("visible")
            popup.clear_options()
            self._ac_tokens = []
            self.push_screen(SwarmChatModal(self.swarm_board))
            return
        if popup.has_class("visible") and self._ac_tokens and text not in self._ac_tokens and "\n" not in text:
            if self._apply_popup_selection():
                return
        popup.remove_class("visible")
        popup.clear_options()
        self._ac_tokens = []
        if (not text and not self._attached_images) or self._busy:
            return
        event.control.text = ""
        pending_images = [str(p) for p, _, _ in self._attached_images]
        if self._attached_images:
            self._attached_images.clear()
            self._refresh_attach_banner()
        if not text and pending_images:
            text = "Проанализируй прикреплённое изображение."

        # Handle modal commands directly on UI thread (never inside an exclusive worker!)
        parts = text.split()
        cmd = parts[0].lower()
        if cmd == "/swarm":
            initial_task = text[len("/swarm") :].strip()

            def _after_swarm_cfg(sw_cfg: Optional[dict]) -> None:
                if sw_cfg:
                    self._launch_swarm_task(sw_cfg)

            self.push_screen(SwarmSetupModal(initial_task=initial_task), _after_swarm_cfg)
            return
        if cmd in ("/unswarm", "/usnwarm"):
            scroll = self.query_one("#chat-scroll", VerticalScroll)
            if self.swarm_board.session_active:
                self.swarm_board.stop_session()
                self._apply_theme_colors()
                scroll.mount(Static("Команда /swarm остановлена и распущена. Возврат в обычный режим.", classes="msg-sys"))
            else:
                scroll.mount(Static("Команда /swarm сейчас не активна.", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            return
        if cmd in ("/remote", "/unremote"):
            arg = text.split(maxsplit=1)[1].strip() if " " in text else ""
            if cmd == "/unremote" or arg.lower() in ("off", "disconnect", "stop"):
                self.tools.remote = None
                self._apply_theme_colors()
                scroll = self.query_one("#chat-scroll", VerticalScroll)
                scroll.mount(Static("Remote VPS отключён. Работа возвращена на локальную папку.", classes="msg-sys"))
                scroll.scroll_end(animate=False)
                return
            if not arg:
                scroll = self.query_one("#chat-scroll", VerticalScroll)
                cur = f"Подключён: {self.tools.remote.label}" if self.tools.remote else "Не подключён"
                scroll.mount(
                    Static(
                        f"Remote VPS ({cur}).\n"
                        "На VPS запустите: mimi remote\n"
                        "Затем здесь введите: /remote <код подключения>\n"
                        "Отключить: /remote off",
                        classes="msg-sys",
                    )
                )
                scroll.scroll_end(animate=False)
                return
            self._connect_remote_bg(arg)
            return
        if cmd in ("/vision", "/vission") and len(parts) == 2 and parts[1].lower() in ("install", "on", "off"):
            sub = parts[1].lower()
            scroll = self.query_one("#chat-scroll", VerticalScroll)
            if sub == "install":
                self._install_vision_bg()
            elif sub == "on":
                self.cfg.vision_enabled = True
                save_config(self.cfg)
                scroll.mount(Static(f"{VISION_DISPLAY_NAME} включена.", classes="msg-sys"))
                scroll.scroll_end(animate=False)
            else:
                self.cfg.vision_enabled = False
                save_config(self.cfg)
                scroll.mount(Static(f"{VISION_DISPLAY_NAME} отключена.", classes="msg-sys"))
                scroll.scroll_end(animate=False)
            return
        if cmd == "/folder":
            self.action_change_folder()
            return
        if cmd == "/chats":
            self._open_chats_modal()
            return
        if cmd == "/new":
            self._start_new_chat()
            return
        if cmd in ("/indium", "/model") or (cmd == "model" and len(parts) == 1):
            arg = parts[1].lower() if len(parts) >= 2 else ""
            scroll = self.query_one("#chat-scroll", VerticalScroll)
            if cmd == "/indium" and arg in ("", "install"):
                if is_indium_installed_local():
                    self.cfg.runtime_model = INDIUM_TAG
                    self.cfg.model_display_name = INDIUM_DISPLAY_NAME
                    save_config(self.cfg)
                    self._restart_engine_bg()
                    scroll.mount(Static(f"Активирована модель {INDIUM_DISPLAY_NAME}.", classes="msg-sys"))
                    scroll.scroll_end(animate=False)
                else:
                    self._install_indium_bg()
                return
            if arg in ("indium", "indium2.5", "2.5"):
                if not is_indium_installed_local():
                    self._install_indium_bg()
                    return
                self.cfg.runtime_model = INDIUM_TAG
                self.cfg.model_display_name = INDIUM_DISPLAY_NAME
                save_config(self.cfg)
                self._restart_engine_bg()
                scroll.mount(Static(f"Активная модель: {INDIUM_DISPLAY_NAME}.", classes="msg-sys"))
                scroll.scroll_end(animate=False)
                return
            if arg in ("graphite", "graphite2.3", "2.3"):
                self.cfg.runtime_model = AUTHORIZED_TAG
                self.cfg.model_display_name = MODEL_DISPLAY_NAME
                save_config(self.cfg)
                self._restart_engine_bg()
                scroll.mount(Static(f"Активная модель: {MODEL_DISPLAY_NAME}.", classes="msg-sys"))
                scroll.scroll_end(animate=False)
                return

            def _after_model_pick(picked: Optional[str]) -> None:
                if not picked:
                    return
                if picked == INDIUM_TAG:
                    if not is_indium_installed_local():
                        self._install_indium_bg()
                        return
                    self.cfg.runtime_model = INDIUM_TAG
                    self.cfg.model_display_name = INDIUM_DISPLAY_NAME
                else:
                    self.cfg.runtime_model = AUTHORIZED_TAG
                    self.cfg.model_display_name = MODEL_DISPLAY_NAME
                save_config(self.cfg)
                self._restart_engine_bg()
                scroll.mount(Static(f"Активная модель: {self.cfg.model_display_name}.", classes="msg-sys"))
                scroll.scroll_end(animate=False)

            self.push_screen(ModelPickerModal(self.cfg.runtime_model), _after_model_pick)
            return
        if cmd == "/config" and not (len(parts) >= 4 and parts[1].lower() == "set"):
            prev_dev = self.cfg.compute_device
            prev_mod = self.cfg.runtime_model

            def _after_cfg(saved: Optional[bool]) -> None:
                if saved:
                    self._apply_theme_colors()
                    if self.cfg.compute_device != prev_dev or self.cfg.runtime_model != prev_mod:
                        self._restart_engine_bg()

            self.push_screen(SettingsModal(self.cfg), _after_cfg)
            return
        if cmd in ("/permissions", "/perm") and len(parts) == 1:
            def _after_perm(mode: Optional[str]) -> None:
                if mode in ("FULL_PERMISSION", "ASK_MODE"):
                    self.cfg.permission_mode = mode  # type: ignore[assignment]
                    save_config(self.cfg)
                    self._apply_theme_colors()
                    scroll = self.query_one("#chat-scroll", VerticalScroll)
                    label = "без запросов (FULL_PERMISSION)" if mode == "FULL_PERMISSION" else "с подтверждением diff (ASK_MODE)"
                    scroll.mount(Static(f"Режим разрешений обновлен: {label}.", classes="msg-sys"))
                    scroll.scroll_end(animate=False)

            self.push_screen(PermissionsModal(self.cfg.permission_mode), _after_perm)
            return

        # If /swarm session is active, route ALL regular messages (and @agent pings) to the team until /unswarm!
        non_swarm_cmds = ("/exit", "/quit", "/clear", "/doctor", "/context", "/skills", "/mcps", "/update", "/vision", "/vission")
        if self.swarm_board.session_active and cmd not in non_swarm_cmds:
            self._continue_swarm_task(text)
            return

        self._handle_input(text, pending_images)

    @work(exclusive=False)
    async def _install_indium_bg(self) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        status_bar = self.query_one("#status-line", Static)
        scroll.mount(Static(f"Запускаю загрузку {INDIUM_DISPLAY_NAME}...", classes="msg-sys"))
        scroll.scroll_end(animate=False)
        status_bar.update(f"Установка {INDIUM_DISPLAY_NAME}...")

        def _on_ind_status(msg: str) -> None:
            try:
                self.call_from_thread(status_bar.update, msg)
            except Exception:
                pass

        try:
            res = await asyncio.to_thread(
                install_indium_weights_sync,
                self.cfg.runtime_url,
                _on_ind_status,
                self.cfg.compute_device,
            )
            if res.get("ok"):
                self.cfg.runtime_model = INDIUM_TAG
                self.cfg.model_display_name = INDIUM_DISPLAY_NAME
                self.cfg.indium_prompted = True
                save_config(self.cfg)
                self._apply_theme_colors()
                scroll.mount(Static(f"Установлена модель {INDIUM_DISPLAY_NAME}.", classes="msg-sys"))
            else:
                scroll.mount(Static(f"Ошибка установки {INDIUM_DISPLAY_NAME}: {res.get('error')}", classes="msg-err"))
            scroll.scroll_end(animate=False)
        finally:
            status_bar.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход")

    @work(exclusive=False)
    async def _restart_engine_bg(self) -> None:
        sb = self.query_one("#status-line", Static)
        sb.update(f"Запуск {self.cfg.model_display_name}...")
        try:
            await asyncio.to_thread(restart_engine_for_device, self.cfg.runtime_url, self.cfg.compute_device, self.cfg.runtime_model)
            self._apply_theme_colors()
        finally:
            sb.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход")

    @work(exclusive=False)
    async def _connect_remote_bg(self, code: str) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        scroll.mount(Static("Подключаюсь к удалённому серверу (Remote VPS)...", classes="msg-sys"))
        scroll.scroll_end(animate=False)
        try:
            client = await RemoteClient.connect(code)
            self.tools.remote = client
            self._apply_theme_colors()
            scroll.mount(
                Static(
                    f"Подключён Remote VPS: {client.label}\n"
                    "Все файлы и команды выполняются на сервере, а модель вычисляется локально на вашем ПК.\n"
                    "Отключить: /remote off",
                    classes="msg-sys",
                )
            )
        except Exception as exc:
            scroll.mount(Static(f"Ошибка подключения /remote: {exc}", classes="msg-err"))
        scroll.scroll_end(animate=False)

    @work(group="swarm", exclusive=True)
    async def _continue_swarm_task(self, text: str) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        status_bar = self.query_one("#status-line", Static)
        if self.active_chat is None:
            self.active_chat = self.chat_store.create(self.cfg.workspace_path)
        self.chat_store.append_message(self.active_chat.id, {"role": "user", "text": text, "ts": time.time()})
        self._busy = True
        status_bar.update("Команда работает... /chat — чат · @Агент — пинг · /unswarm — выход · Esc — стоп")
        scroll.mount(Static(f"Вы (команде): {text}", classes="msg-user"))
        scroll.scroll_end(animate=False)

        def _on_ev(ev: dict) -> None:
            etype = ev.get("event")
            ag = ev.get("agent", "")
            if etype == "tool_start" and self.cfg.show_tool_logs:
                scroll.mount(Static(f"> [{ag}] {ev.get('tool')}  {ev.get('label')}", classes="msg-tool"))
                scroll.scroll_end(animate=False)
            elif etype == "patch_applied" and self.cfg.show_tool_logs:
                scroll.mount(Static(f"  [{ag}] [Записано] {ev.get('file')}", classes="msg-tool"))
                scroll.scroll_end(animate=False)

        try:
            res = await self.swarm_coordinator.run_followup(self.cfg, text, on_event=_on_ev)
            sw_ans = res.get("answer") or "Команда выполнила запрос."
            if self.active_chat:
                self.chat_store.append_message(
                    self.active_chat.id,
                    {
                        "role": "assistant",
                        "model": f"{self.engine.get_display_name(self.cfg)} · Команда ({len(res['agents'])})",
                        "plan": "",
                        "answer": sw_ans,
                        "modified_files": res.get("modified_files") or [],
                        "elapsed_sec": res.get("elapsed_sec", 0.0),
                        "ts": time.time(),
                    },
                )
            scroll.mount(Static(f"{self.engine.get_display_name(self.cfg)} · Команда ({len(res['agents'])})", classes="msg-asst-head"))
            self._mount_answer(scroll, sw_ans)
            meta = []
            if self.cfg.show_timing:
                meta.append(f"Думали {res.get('elapsed_sec', 0):.1f} сек")
            if res.get("modified_files"):
                meta.append("Файлы: " + ", ".join(m.get("file", "") for m in res["modified_files"]))
            meta.append("Команда активна (пинг: @Агент, чат: /chat, распустить: /unswarm)")
            scroll.mount(Static(" · ".join(meta), classes="msg-meta"))
            scroll.scroll_end(animate=False)
        except asyncio.CancelledError:
            scroll.mount(Static("Текущий шаг команды остановлен (Esc). Команда остаётся активна до /unswarm.", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            raise
        finally:
            self._busy = False
            self._apply_theme_colors()
            status_bar.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход")
            self.query_one("#prompt-input", ChatTextArea).focus()

    @work(group="agent", exclusive=True)
    async def _handle_input(self, line: str, attached_images: Optional[List[str]] = None) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        parts = line.split()
        cmd = parts[0].lower()

        if cmd in ("/exit", "/quit", "exit", "quit"):
            self.exit()
            return
        if cmd == "/folder":
            self.action_change_folder()
            return
        if cmd == "/chats":
            self._open_chats_modal()
            return
        if cmd == "/new":
            self._start_new_chat()
            return
        if cmd == "/chat":
            self.push_screen(SwarmChatModal(self.swarm_board))
            return
        if cmd == "/update":
            if len(parts) >= 2 and parts[1].lower() in ("indium", "indium2.5", "2.5"):
                self._install_indium_bg()
                return
            scroll.mount(Static("Проверка обновлений...", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            sb = self.query_one("#status-line", Static)

            def _on_upd_status(msg: str) -> None:
                try:
                    self.call_from_thread(sb.update, msg)
                except Exception:
                    pass

            try:
                res = await apply_incremental_update(on_status=_on_upd_status)
            finally:
                sb.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход")
            if res.get("ok"):
                lines = [str(res.get("message"))]
                if res.get("added"):
                    lines.append("+ Добавлено: " + ", ".join(res["added"][:10]))
                if res.get("modified"):
                    lines.append("~ Обновлено: " + ", ".join(res["modified"][:10]))
                if res.get("removed"):
                    lines.append("- Удалено: " + ", ".join(res["removed"][:10]))
                scroll.mount(Static("\n".join(lines), classes="msg-sys"))
                # On 16GB+ RAM machines, offer optional MimiAI Indium 2.5 right inside /update!
                if is_indium_eligible() and not is_indium_installed_local():
                    ram_gb = get_system_ram_gb()

                    def _after_upd_ind(choice: Optional[str]) -> None:
                        self.cfg.indium_prompted = True
                        save_config(self.cfg)
                        if choice == "install":
                            self._install_indium_bg()

                    self.push_screen(IndiumSetupModal(ram_gb), _after_upd_ind)
            else:
                scroll.mount(Static(f"Ошибка обновления: {res.get('error')}", classes="msg-err"))
            scroll.scroll_end(animate=False)
            return
        if cmd == "/swarm":
            initial_task = line[len("/swarm") :].strip()

            def _after_swarm_cfg(sw_cfg: Optional[dict]) -> None:
                if sw_cfg:
                    self._launch_swarm_task(sw_cfg)

            self.push_screen(SwarmSetupModal(initial_task=initial_task), _after_swarm_cfg)
            return
        if cmd in ("/permissions", "/perm"):
            if len(parts) >= 2 and parts[1].lower() in ("auto", "full", "off", "full_permission"):
                self.cfg.permission_mode = "FULL_PERMISSION"
                save_config(self.cfg)
                self._apply_theme_colors()
                scroll.mount(Static("Разрешения: правки применяются сразу без запросов (FULL_PERMISSION).", classes="msg-sys"))
                scroll.scroll_end(animate=False)
                return
            if len(parts) >= 2 and parts[1].lower() in ("ask", "on", "confirm", "ask_mode"):
                self.cfg.permission_mode = "ASK_MODE"
                save_config(self.cfg)
                self._apply_theme_colors()
                scroll.mount(Static("Разрешения: запрашивать подтверждение diff перед каждой правкой (ASK_MODE).", classes="msg-sys"))
                scroll.scroll_end(animate=False)
                return

            def _after_perm(mode: Optional[str]) -> None:
                if mode in ("FULL_PERMISSION", "ASK_MODE"):
                    self.cfg.permission_mode = mode  # type: ignore[assignment]
                    save_config(self.cfg)
                    self._apply_theme_colors()
                    label = "без запросов (FULL_PERMISSION)" if mode == "FULL_PERMISSION" else "с подтверждением diff (ASK_MODE)"
                    scroll.mount(Static(f"Режим разрешений обновлен: {label}.", classes="msg-sys"))
                    scroll.scroll_end(animate=False)

            self.push_screen(PermissionsModal(self.cfg.permission_mode), _after_perm)
            return
        if cmd == "/clear":
            await scroll.remove_children()
            self._post_welcome()
            return
        if cmd == "/config":
            if len(parts) >= 4 and parts[1].lower() == "set":
                self._quick_set_config(parts[2], " ".join(parts[3:]))
            else:
                self.push_screen(SettingsModal(self.cfg), lambda saved: self._apply_theme_colors() if saved else None)
            return
        if cmd == "/help":
            scroll.mount(
                Static(
                    "/plan <задача>           — пошаговый план и выполнение\n"
                    "/skill <url|файл|текст>  — автономная установка скилла\n"
                    "/mcp <url|github|команда> — автономное подключение MCP\n"
                    "/skills, /mcps           — список подключенных расширений\n"
                    "/skill rm <имя>          — удалить скилл\n"
                    "/mcp rm <имя>            — удалить MCP-сервер\n"
                    "/folder                  — выбрать или создать папку проекта\n"
                    "/config                  — настройки и кастомизация\n"
                    "/doctor                  — диагностика MimiAI Graphite 2.3\n"
                    "/context                 — состояние памяти context.json\n"
                    "/clear / /exit           — очистить экран / выход",
                    classes="msg-sys",
                )
            )
            scroll.scroll_end(animate=False)
            return
        if cmd == "/doctor":
            snap = collect_preflight_snapshot(self.cfg.workspace_path)
            h = await self.engine.check_health(self.cfg)
            status = "готова (online)" if h["ready"] else f"недоступна ({h['error']})"
            scroll.mount(
                Static(
                    f"Модель: {MODEL_DISPLAY_NAME} — {status}\n"
                    f"ОС: {snap['os']} | Python: {snap['python']} | Node: {snap['node'] or 'нет'}\n"
                    f"Папка: {self.cfg.workspace_path}\n"
                    f"Скиллы ($): {len(self.skills.skills)} | MCP ($): {len(self.mcp.servers)}",
                    classes="msg-sys",
                )
            )
            scroll.scroll_end(animate=False)
            return
        if cmd == "/context":
            meta = self.context_store.get_state_with_meta()
            scroll.mount(
                Static(
                    f"context.json: {meta['estimated_tokens']} токенов · файлов: {len(meta.get('project_map', {}))} · записей: {len(meta.get('history', []))}",
                    classes="msg-sys",
                )
            )
            scroll.scroll_end(animate=False)
            return
        if cmd == "/skills":
            items = self.skills.list_skills()
            txt = "\n".join(f"{s['ping']} — {s['description']}" for s in items) or "Скиллы не установлены. Используйте /skill <url>"
            scroll.mount(Static(txt, classes="msg-sys"))
            scroll.scroll_end(animate=False)
            return
        if cmd == "/mcps":
            items = self.mcp.list_servers()
            txt = "\n".join(f"{m['ping']} ({m['transport']}, инструментов: {len(m.get('tools', []))})" for m in items) or "MCP не подключены. Используйте /mcp <url>"
            scroll.mount(Static(txt, classes="msg-sys"))
            scroll.scroll_end(animate=False)
            return
        if cmd == "/skill" and len(parts) == 3 and parts[1].lower() in ("rm", "remove", "del"):
            ok = self.skills.delete(parts[2])
            scroll.mount(Static(f"Удален скилл ${parts[2]}" if ok else f"Скилл '{parts[2]}' не найден", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            return
        if cmd == "/mcp" and len(parts) == 3 and parts[1].lower() in ("rm", "remove", "del"):
            ok = self.mcp.delete_server(parts[2])
            scroll.mount(Static(f"Отключен MCP ${parts[2]}" if ok else f"MCP '{parts[2]}' не найден", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            return
        if cmd == "/skill" and len(parts) == 1:
            scroll.mount(Static("Использование: /skill <ссылка на GitHub / путь к SKILL.md / описание>", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            return
        if cmd == "/mcp" and len(parts) == 1:
            scroll.mount(Static("Использование: /mcp <ссылка на документацию / GitHub / JSON / команда>", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            return

        # Run Agent Loop
        if self.active_chat is None:
            self.active_chat = self.chat_store.create(self.cfg.workspace_path)
        prior_history = self.chat_store.build_prior_history(self.active_chat.id)
        img_prefix = ""
        if attached_images:
            img_prefix = " ".join(f"[Изображение: {Path(p).name}]" for p in attached_images) + " "
        self.chat_store.append_message(self.active_chat.id, {"role": "user", "text": f"{img_prefix}{line}", "ts": time.time()})

        self._busy = True
        status_bar = self.query_one("#status-line", Static)
        active_label = self.engine.get_display_name(self.cfg)
        status_bar.update(f"{active_label} думает...  ·  Esc — остановить")
        scroll.mount(Static(f"Вы: {img_prefix}{line}", classes="msg-user"))
        scroll.mount(Static(active_label, classes="msg-asst-head"))
        scroll.scroll_end(animate=False)

        t0 = time.perf_counter()
        seen_plans: List[str] = []
        recorded_answer = ""
        recorded_modified: List[dict] = []
        recorded_elapsed = 0.0

        try:
            async for ev in self.orchestrator.run_stream(
                self.cfg,
                line,
                prior_history=prior_history,
                attached_images=attached_images,
            ):
                etype = ev.get("event")
                if etype == "plan_done" and self.cfg.show_plan:
                    pt = (ev.get("plan") or "").strip()
                    if pt and pt not in seen_plans:
                        seen_plans.append(pt)
                        scroll.mount(Static(f"ПЛАН\n{pt}", classes="msg-plan"))
                elif etype == "tool_start" and self.cfg.show_tool_logs:
                    scroll.mount(Static(f"> {ev.get('tool')}  {ev.get('label')}", classes="msg-tool"))
                elif etype == "tool_result" and self.cfg.show_tool_logs:
                    mark = "OK" if ev.get("ok") else "ERR"
                    scroll.mount(Static(f"  [{mark}] {ev.get('summary', '')}", classes="msg-tool"))
                elif etype == "patch_pending":
                    patch = ev["patch"]
                    fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()

                    def _on_decided(approved: Optional[bool], f: asyncio.Future[bool] = fut) -> None:
                        if not f.done():
                            f.set_result(bool(approved))

                    self.push_screen(PatchConfirmModal(patch), _on_decided)
                    approved = await fut
                    await self.tools.resolve_patch(self.cfg, patch["patch_id"], approve=approved)
                elif etype == "patch_applied" and self.cfg.show_tool_logs:
                    b = ev.get("bytes")
                    scroll.mount(Static(f"  [Записано] {ev.get('file')}" + (f" ({b} B)" if b else ""), classes="msg-tool"))
                elif etype == "patch_rejected" and self.cfg.show_tool_logs:
                    scroll.mount(Static(f"  [Отклонено] {ev.get('file')}", classes="msg-tool"))
                elif etype == "error":
                    recorded_answer = f"Ошибка: {ev.get('message')}"
                    scroll.mount(Static(recorded_answer, classes="msg-err"))
                elif etype == "final":
                    elapsed = ev.get("elapsed_sec")
                    if elapsed is None:
                        elapsed = round(time.perf_counter() - t0, 2)
                    recorded_answer = ev.get("answer") or ""
                    recorded_modified = ev.get("modified_files") or []
                    recorded_elapsed = float(elapsed)
                    self._mount_answer(scroll, recorded_answer)
                    meta_parts = []
                    if self.cfg.show_timing:
                        meta_parts.append(f"Думал {elapsed:.1f} сек")
                    if recorded_modified:
                        meta_parts.append("Файлы: " + ", ".join(m.get("file", "") for m in recorded_modified))
                    if meta_parts:
                        scroll.mount(Static(" · ".join(meta_parts), classes="msg-meta"))
                scroll.scroll_end(animate=False)
        except asyncio.CancelledError:
            scroll.mount(Static("Остановлено пользователем (Esc). Можно ввести новый запрос.", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            raise
        finally:
            if self.active_chat and (recorded_answer or seen_plans or recorded_modified):
                fallback_ans = recorded_answer
                if not fallback_ans:
                    if recorded_modified:
                        fallback_ans = "Изменения записаны: " + ", ".join(f"`{m.get('file', '')}`" for m in recorded_modified)
                    else:
                        fallback_ans = "Остановлено пользователем."
                self.chat_store.append_message(
                    self.active_chat.id,
                    {
                        "role": "assistant",
                        "model": active_label,
                        "plan": seen_plans[-1] if seen_plans else "",
                        "answer": fallback_ans,
                        "modified_files": recorded_modified,
                        "elapsed_sec": recorded_elapsed or round(time.perf_counter() - t0, 2),
                        "ts": time.time(),
                    },
                )
            self._busy = False
            status_bar.update(
                "/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход"
            )
            self.query_one("#prompt-input", ChatTextArea).focus()

    @work(group="swarm", exclusive=True)
    async def _launch_swarm_task(self, sw_cfg: dict) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        status_bar = self.query_one("#status-line", Static)
        task = sw_cfg["task"]
        if self.active_chat is None:
            self.active_chat = self.chat_store.create(self.cfg.workspace_path)
        self.chat_store.append_message(self.active_chat.id, {"role": "user", "text": f"/swarm {task}", "ts": time.time()})
        self._busy = True
        status_bar.update("Рой работает... /chat — чат  ·  Esc — остановить")
        scroll.mount(Static(f"Вы (/swarm): {task}", classes="msg-user"))
        scroll.mount(
            Static(
                f"Запущен /swarm (мин: {sw_cfg['min_agents']}, макс: {sw_cfg['max_agents']}). "
                "Введите /chat в любой момент, чтобы открыть живой чат команды.",
                classes="msg-sys",
            )
        )
        scroll.scroll_end(animate=False)

        def _on_ev(ev: dict) -> None:
            etype = ev.get("event")
            ag = ev.get("agent", "")
            if etype == "tool_start" and self.cfg.show_tool_logs:
                scroll.mount(Static(f"> [{ag}] {ev.get('tool')}  {ev.get('label')}", classes="msg-tool"))
                scroll.scroll_end(animate=False)
            elif etype == "patch_applied" and self.cfg.show_tool_logs:
                scroll.mount(Static(f"  [{ag}] [Записано] {ev.get('file')}", classes="msg-tool"))
                scroll.scroll_end(animate=False)

        try:
            res = await self.swarm_coordinator.run_swarm(
                self.cfg,
                task=task,
                min_agents=sw_cfg["min_agents"],
                max_agents=sw_cfg["max_agents"],
                manual_roles=sw_cfg["manual_roles"],
                on_event=_on_ev,
            )
            sw_ans = res.get("answer") or "Команда завершила работу."
            if self.active_chat:
                self.chat_store.append_message(
                    self.active_chat.id,
                    {
                        "role": "assistant",
                        "model": f"{self.engine.get_display_name(self.cfg)} · Команда ({len(res['agents'])})",
                        "plan": "",
                        "answer": sw_ans,
                        "modified_files": res.get("modified_files") or [],
                        "elapsed_sec": res.get("elapsed_sec", 0.0),
                        "ts": time.time(),
                    },
                )
            scroll.mount(Static(f"{self.engine.get_display_name(self.cfg)} · Команда ({len(res['agents'])})", classes="msg-asst-head"))
            self._mount_answer(scroll, sw_ans)
            meta = []
            if self.cfg.show_timing:
                meta.append(f"Думали {res.get('elapsed_sec', 0):.1f} сек")
            if res.get("modified_files"):
                meta.append("Файлы: " + ", ".join(m.get("file", "") for m in res["modified_files"]))
            meta.append("Откройте /chat чтобы посмотреть переписку команды")
            scroll.mount(Static(" · ".join(meta), classes="msg-meta"))
            scroll.scroll_end(animate=False)
        except asyncio.CancelledError:
            scroll.mount(Static("Работа команды остановлена (Esc). Можно ввести новый запрос.", classes="msg-sys"))
            scroll.scroll_end(animate=False)
            raise
        finally:
            self._busy = False
            status_bar.update("/ — команды  ·  $ — скиллы  ·  Ctrl+C — выход")
            self.query_one("#prompt-input", ChatTextArea).focus()

    def _quick_set_config(self, key: str, value: str) -> None:
        scroll = self.query_one("#chat-scroll", VerticalScroll)
        k, v = key.lower(), value.strip()
        if k == "theme" and v in THEME_STYLES:
            self.cfg.theme = v  # type: ignore[assignment]
        elif k == "mode" and v.lower() in ("auto", "ask"):
            self.cfg.permission_mode = "FULL_PERMISSION" if v.lower() == "auto" else "ASK_MODE"
        elif k in ("show_plan", "show_timing", "show_tool_logs"):
            setattr(self.cfg, k, v.lower() in ("on", "true", "1", "yes", "да"))
        elif k == "temperature":
            try:
                self.cfg.temperature = max(0.0, min(1.0, float(v)))
            except ValueError:
                pass
        else:
            scroll.mount(Static(f"Неизвестный параметр: {k}", classes="msg-err"))
            return
        save_config(self.cfg)
        self._ac_tokens: List[str] = []
        self._ac_prefix_start: int = 0
        self._apply_theme_colors()
        scroll.mount(Static(f"Сохранено: {k} = {v}", classes="msg-sys"))
        scroll.scroll_end(animate=False)


def run_tui(workspace_dir: Optional[str] = None, skip_picker: bool = False, permission: Optional[str] = None) -> None:
    app = MimiTUIApp(initial_dir=workspace_dir, skip_picker=skip_picker, permission=permission)
    try:
        app.run()
    finally:
        stop_all_engine_processes()
