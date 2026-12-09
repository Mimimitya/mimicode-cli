import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { MODEL_DISPLAY_NAME, THEMES, VERSION, saveConfig } from "./config.js";
import { hasNativeCore, nativePreflight } from "./nativeBridge.js";

const RST = "\x1b[0m";
const BOLD = "\x1b[1m";
const ALT_ON = "\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h";
const ALT_OFF = "\x1b[?1006l\x1b[?1000l\x1b[?25h\x1b[?1049l";
const SYNC_START = "\x1b[?2026h";
const SYNC_END = "\x1b[?2026l";

const fg = (r, g, b) => `\x1b[38;2;${r};${g};${b}m`;
const bg = (r, g, b) => `\x1b[48;2;${r};${g};${b}m`;

const C = {
  bg0: bg(0, 0, 0),
  bg1: bg(11, 11, 13),     // #0B0B0D header/card
  bg2: bg(18, 18, 22),     // #121216 answer/modal
  bg3: bg(24, 24, 30),     // #18181E input/button
  bg4: bg(36, 36, 44),     // #24242C hover/selected
  bgWhite: bg(255, 255, 255),
  bgErr: bg(40, 16, 18),
  white: fg(255, 255, 255),
  black: fg(0, 0, 0),
  sub: fg(161, 161, 170),  // #A1A1AA
  muted: fg(113, 113, 122),// #71717A
  ok: fg(48, 209, 88),     // #30D158
  err: fg(255, 69, 58),    // #FF453A
};

const THEME_ACCENT_RGB = {
  white: [255, 255, 255],
  cyan: [34, 211, 238],
  green: [74, 222, 128],
  amber: [251, 191, 36],
  minimal: [212, 212, 216],
};

export const MIMIAI_BANNER = [
  "███╗   ███╗██╗███╗   ███╗██╗ █████╗ ██╗",
  "████╗ ████║██║████╗ ████║██║██╔══██╗██║",
  "██╔████╔██║██║██╔████╔██║██║███████║██║",
  "██║╚██╔╝██║██║██║╚██╔╝██║██║██╔══██║██║",
  "██║ ╚═╝ ██║██║██║ ╚═╝ ██║██║██║  ██║██║",
  "╚═╝     ╚═╝╚═╝╚═╝     ╚═╝╚═╝╚═╝  ╚═╝╚═╝",
];

export const SLASH_COMMANDS = [
  ["/plan", "Пошаговый план и выполнение"],
  ["/permissions", "Разрешения на правки файлов (auto / ask)"],
  ["/skill", "Авто-установка скилла по ссылке GitHub или файлу"],
  ["/mcp", "Авто-подключение MCP-сервера по ссылке или команде"],
  ["/folder", "Выбрать или создать папку проекта"],
  ["/config", "Настройки и кастомизация CLI"],
  ["/skills", "Список установленных $скиллов"],
  ["/mcps", "Список подключенных $mcp серверов"],
  ["/doctor", "Диагностика MimiAI Graphite 2.3"],
  ["/context", "Состояние памяти context.json"],
  ["/clear", "Очистить экран чата"],
  ["/exit", "Выход"],
];

export function pickFolderNativeOS(initialDir) {
  if (process.platform === "win32") {
    const ps = [
      "Add-Type -AssemblyName System.Windows.Forms;",
      "$f = New-Object System.Windows.Forms.FolderBrowserDialog;",
      "$f.Description = 'MimiAI — Выберите папку проекта';",
      `$f.SelectedPath = '${String(initialDir).replace(/'/g, "''")}';`,
      "$f.ShowNewFolderButton = $true;",
      "if ($f.ShowDialog() -eq 'OK') { Write-Output $f.SelectedPath }",
    ].join(" ");
    const r = spawnSync("powershell", ["-NoProfile", "-STA", "-Command", ps], { encoding: "utf-8" });
    const out = (r.stdout || "").trim();
    return out ? path.resolve(out) : null;
  }
  if (process.platform === "darwin") {
    const r = spawnSync("osascript", ["-e", 'POSIX path of (choose folder with prompt "MimiAI — Выберите папку проекта")'], {
      encoding: "utf-8",
    });
    const out = (r.stdout || "").trim();
    return out ? path.resolve(out) : null;
  }
  for (const [bin, args] of [
    ["zenity", ["--file-selection", "--directory", `--filename=${initialDir}/`]],
    ["kdialog", ["--getexistingdirectory", initialDir]],
  ]) {
    const r = spawnSync(bin, args, { encoding: "utf-8" });
    if (r.status === 0 && r.stdout.trim()) return path.resolve(r.stdout.trim());
  }
  return null;
}

function stripAnsi(s) {
  return String(s).replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "");
}

function visLen(s) {
  return stripAnsi(s).length;
}

function clipPlain(s, max) {
  if (max <= 0) return "";
  return s.length <= max ? s : s.slice(0, Math.max(0, max - 1)) + "…";
}

function padRight(ansiStr, width, fillBg = C.bg0) {
  const len = visLen(ansiStr);
  if (len >= width) return ansiStr;
  return ansiStr + fillBg + " ".repeat(width - len) + RST;
}

function centerRow(ansiStr, width, fillBg = C.bg0) {
  const len = visLen(ansiStr);
  if (len >= width) return ansiStr;
  const left = Math.floor((width - len) / 2);
  const right = width - len - left;
  return fillBg + " ".repeat(left) + ansiStr + fillBg + " ".repeat(right) + RST;
}

function wrapPlain(text, maxWidth) {
  const w = Math.max(16, maxWidth);
  const out = [];
  for (const rawLine of String(text || "").replace(/\r\n/g, "\n").split("\n")) {
    if (rawLine.length <= w) {
      out.push(rawLine);
    } else {
      let rest = rawLine;
      while (rest.length > w) {
        let cut = rest.lastIndexOf(" ", w);
        if (cut < Math.floor(w * 0.4)) cut = w;
        out.push(rest.slice(0, cut));
        rest = rest.slice(cut).trimStart();
      }
      if (rest) out.push(rest);
    }
  }
  return out;
}

function renderMarkdownRows(md, width, accent) {
  const rows = [];
  const innerW = Math.max(20, width - 8);
  let inCode = false;
  for (const raw of String(md || "").replace(/\r\n/g, "\n").split("\n")) {
    if (raw.trim().startsWith("```")) {
      inCode = !inCode;
      rows.push({ kind: "answer", text: `${C.muted}${"─".repeat(Math.min(44, innerW))}${RST}` });
      continue;
    }
    if (inCode) {
      for (const ln of wrapPlain(raw, innerW - 2)) {
        rows.push({ kind: "code", text: `  ${C.sub}${ln}${RST}` });
      }
      continue;
    }
    if (/^#{1,4}\s+/.test(raw)) {
      const h = raw.replace(/^#{1,4}\s+/, "");
      for (const ln of wrapPlain(h, innerW)) {
        rows.push({ kind: "answer", text: `${BOLD}${accent}${ln}${RST}` });
      }
      continue;
    }
    for (const ln of wrapPlain(raw, innerW)) {
      let styled = ln
        .replace(/\*\*([^*\n]+)\*\*/g, `${BOLD}${C.white}$1${RST}${C.bg2}${C.white}`)
        .replace(/`([^`\n]+)`/g, `${C.bg4}${C.white} $1 ${RST}${C.bg2}${C.white}`);
      rows.push({ kind: "answer", text: `${C.white}${styled}${RST}` });
    }
  }
  return rows;
}

export class MimiTUI {
  constructor({ cfg, engine, contextStore, tools, skills, mcp, orchestrator }) {
    this.cfg = cfg;
    this.engine = engine;
    this.contextStore = contextStore;
    this.tools = tools;
    this.skills = skills;
    this.mcp = mcp;
    this.orchestrator = orchestrator;

    this.mode = "picker"; // "picker" | "new_folder" | "chat" | "permissions" | "config" | "patch"
    this.pickerDir = path.resolve(cfg.workspacePath);
    this.pickerEntries = [];
    this.pickerIdx = 0;
    this.newFolderName = "";
    this.statusMsg = "";

    this.feed = []; // { kind: "user"|"asstHead"|"plan"|"tool"|"answer"|"code"|"meta"|"sys"|"err", text: string }
    this.scrollOffset = 0;
    this.inputText = "";
    this.acItems = [];
    this.acIdx = 0;
    this.acStart = 0;
    this.busy = false;
    this.pendingPatch = null;

    this.permIdx = 0;
    this.cfgIdx = 0;
    this.hitZones = []; // { row, x1, x2, action }
  }

  _accent() {
    const [r, g, b] = THEME_ACCENT_RGB[this.cfg.theme] || THEME_ACCENT_RGB.white;
    return fg(r, g, b);
  }

  _size() {
    return {
      cols: Math.max(60, process.stdout.columns || 110),
      rows: Math.max(20, process.stdout.rows || 34),
    };
  }

  _refreshPickerEntries() {
    const entries = [{ name: ".. (вверх)", full: path.dirname(this.pickerDir), isParent: true }];
    try {
      const dirents = fs.readdirSync(this.pickerDir, { withFileTypes: true });
      dirents
        .filter((d) => d.isDirectory() && !d.name.startsWith("."))
        .sort((a, b) => a.name.localeCompare(b.name))
        .forEach((d) => entries.push({ name: d.name, full: path.join(this.pickerDir, d.name), isParent: false }));
    } catch {}
    this.pickerEntries = entries;
    this.pickerIdx = Math.min(this.pickerIdx, Math.max(0, entries.length - 1));
  }

  _updateAutocomplete() {
    const m = this.inputText.match(/(?:^|\s)([/$])([a-zA-Z0-9_-]*)$/);
    if (!m) {
      this.acItems = [];
      this.acIdx = 0;
      return;
    }
    const prefix = m[1];
    const q = m[2].toLowerCase();
    this.acStart = this.inputText.length - m[2].length - 1;
    const cands =
      prefix === "/"
        ? SLASH_COMMANDS
        : [
            ...this.skills.listSkills().map((s) => [s.ping, s.description]),
            ...this.mcp.listServers().map((s) => [s.ping, `MCP (${s.transport}, инструментов: ${(s.tools || []).length})`]),
          ];
    this.acItems = cands.filter(([tok]) => tok.toLowerCase().slice(1).startsWith(q)).slice(0, 8);
    this.acIdx = Math.min(this.acIdx, Math.max(0, this.acItems.length - 1));
  }

  _pushFeed(items) {
    const arr = Array.isArray(items) ? items : [items];
    this.feed.push(...arr);
    this.scrollOffset = 0;
    this.render();
  }

  _addHit(row, x1, x2, action) {
    this.hitZones.push({ row, x1, x2, action });
  }

  _buildPickerScreen(cols, rows) {
    const accent = this._accent();
    const lines = [];
    const cardW = Math.min(100, cols - 4);
    const padL = Math.floor((cols - cardW) / 2);
    const leftPad = C.bg0 + " ".repeat(padL);
    const rightPad = C.bg0 + " ".repeat(cols - padL - cardW) + RST;

    const cardRow = (content, fill = C.bg1) => leftPad + padRight(fill + content, cardW, fill) + rightPad;
    const cardCenter = (content, fill = C.bg1) => leftPad + centerRow(content, cardW, fill) + rightPad;

    lines.push(C.bg0 + " ".repeat(cols) + RST);
    lines.push(cardRow(""));
    for (const b of MIMIAI_BANNER) {
      lines.push(cardCenter(`${BOLD}${accent}${b}${RST}`, C.bg1));
    }
    lines.push(cardRow(""));
    lines.push(cardCenter(`${C.sub}${MODEL_DISPLAY_NAME}  ·  Выберите папку проекта или создайте новую${RST}`, C.bg1));
    lines.push(cardRow(""));

    // Navigation bar: [ .. Вверх ] [ path ] [ Проводник системы ]
    const navRowIdx = lines.length + 1;
    const btnUp = ` .. Вверх `;
    const btnExp = ` Проводник системы `;
    const pathW = Math.max(12, cardW - 6 - btnUp.length - btnExp.length - 4);
    const pathStr = ` ${clipPlain(this.pickerDir, pathW - 2)} `.padEnd(pathW);

    const xUp = padL + 3;
    this._addHit(navRowIdx, xUp, xUp + btnUp.length, () => this._pickerGoUp());
    const xExp = xUp + btnUp.length + 2 + pathW + 2;
    this._addHit(navRowIdx, xExp, xExp + btnExp.length, () => this._pickerOpenNativeExplorer());

    lines.push(
      cardRow(
        `  ${C.bg3}${C.white}${btnUp}${C.bg1}  ${C.bg2}${C.white}${pathStr}${C.bg1}  ${C.bg3}${C.white}${btnExp}${C.bg1}`
      )
    );
    lines.push(cardRow(""));

    // Directory list inside #121216 inner box
    const listH = Math.max(5, rows - lines.length - 8);
    const start = Math.max(0, this.pickerIdx - Math.floor(listH / 2));
    for (let i = 0; i < listH; i++) {
      const idx = start + i;
      const ent = this.pickerEntries[idx];
      const rowNum = lines.length + 1;
      if (ent) {
        const isSel = idx === this.pickerIdx;
        const innerFill = isSel ? C.bg4 : C.bg2;
        const label = clipPlain(` ${isSel ? "▸" : " "} ${ent.name}`, cardW - 6);
        this._addHit(rowNum, padL + 2, padL + cardW - 2, () => {
          if (this.pickerIdx === idx) {
            this.pickerDir = ent.full;
            this._refreshPickerEntries();
          } else {
            this.pickerIdx = idx;
          }
          this.render();
        });
        lines.push(cardRow(`  ${padRight(`${innerFill}${C.white}${label}`, cardW - 4, innerFill)}${C.bg1}  `));
      } else {
        lines.push(cardRow(`  ${C.bg2}${" ".repeat(cardW - 4)}${C.bg1}  `));
      }
    }

    lines.push(cardRow(""));

    // Create new folder row
    const createRowIdx = lines.length + 1;
    const btnCreate = ` Создать новую [N] `;
    const newInputW = Math.max(12, cardW - 6 - btnCreate.length - 2);
    const newVal =
      this.mode === "new_folder"
        ? ` ${this.newFolderName}▌`
        : ` Имя новой папки (нажмите N)...`;
    const newColor = this.mode === "new_folder" ? C.white : C.muted;
    const xCreate = padL + 3 + newInputW + 2;
    this._addHit(createRowIdx, xCreate, xCreate + btnCreate.length, () => {
      if (this.mode === "new_folder") this._createNewFolderConfirm();
      else {
        this.mode = "new_folder";
        this.newFolderName = "";
        this.render();
      }
    });
    lines.push(
      cardRow(
        `  ${C.bg2}${newColor}${clipPlain(newVal, newInputW).padEnd(newInputW)}${C.bg1}  ${C.bg3}${C.white}${btnCreate}${C.bg1}`
      )
    );
    lines.push(cardRow(this.statusMsg ? `  ${C.err}${clipPlain(this.statusMsg, cardW - 4)}` : ""));

    // Primary action buttons
    const actRowIdx = lines.length + 1;
    const btnOpen = `  Открыть выбранную папку [O]  `;
    const btnQuit = `  Выход [Q]  `;
    const totalBtns = btnOpen.length + 3 + btnQuit.length;
    const btnPad = Math.max(0, Math.floor((cardW - totalBtns) / 2));
    const xOpen = padL + 1 + btnPad;
    this._addHit(actRowIdx, xOpen, xOpen + btnOpen.length, () => this._enterChat(this.pickerDir));
    const xQuit = xOpen + btnOpen.length + 3;
    this._addHit(actRowIdx, xQuit, xQuit + btnQuit.length, () => this.exit());

    lines.push(
      cardRow(
        `${" ".repeat(btnPad)}${C.bgWhite}${BOLD}${C.black}${btnOpen}${RST}${C.bg1}   ${C.bg3}${C.sub}${btnQuit}${C.bg1}`
      )
    );
    lines.push(cardRow(""));
    lines.push(
      cardCenter(`${C.muted}[↑/↓] папки · [Enter] войти · [O] открыть · [E] проводник · [N] создать · клик мышью${RST}`, C.bg1)
    );

    while (lines.length < rows) lines.push(C.bg0 + " ".repeat(cols) + RST);
    return lines.slice(0, rows);
  }

  _buildChatScreen(cols, rows) {
    const accent = this._accent();
    const lines = [];

    // Top Header Card (#0B0B0D)
    for (const b of MIMIAI_BANNER) {
      lines.push(centerRow(`${BOLD}${accent}${b}${RST}`, cols, C.bg1));
    }
    const modeLabel = this.cfg.permissionMode === "FULL_PERMISSION" ? "Авто" : "Подтверждать";
    const coreLabel = hasNativeCore() ? "Rust+C++17" : "Node.js";
    lines.push(
      centerRow(
        `${C.sub}${MODEL_DISPLAY_NAME}  ·  ${coreLabel}  ·  Папка: ${clipPlain(this.cfg.workspacePath, 44)}  ·  Файлы: ${modeLabel}${RST}`,
        cols,
        C.bg1
      )
    );
    lines.push(C.bg0 + " ".repeat(cols) + RST);

    // Calculate modal / popup / footer height
    const popupH = this.acItems.length ? this.acItems.length + 2 : 0;
    const footerH = 4 + popupH;
    const feedH = Math.max(4, rows - lines.length - footerH);

    // Format feed entries into styled rows
    const styledFeed = [];
    const innerW = Math.max(24, cols - 6);
    for (const item of this.feed) {
      if (item.kind === "user") {
        for (const ln of wrapPlain(`Вы: ${item.text}`, Math.min(72, innerW - 8))) {
          const box = `${C.bgWhite}${BOLD}${C.black} ${ln} ${RST}`;
          const pad = Math.max(2, cols - visLen(box) - 3);
          styledFeed.push(padRight(C.bg0 + " ".repeat(pad) + box, cols, C.bg0));
        }
        styledFeed.push(C.bg0 + " ".repeat(cols) + RST);
      } else if (item.kind === "asstHead") {
        styledFeed.push(padRight(`${C.bg0}  ${BOLD}${accent}${item.text}${RST}`, cols, C.bg0));
      } else if (item.kind === "plan") {
        styledFeed.push(padRight(`${C.bg0}  ${padRight(`${C.bg2}${C.sub} ${item.text}`, innerW, C.bg2)}`, cols, C.bg0));
      } else if (item.kind === "tool") {
        styledFeed.push(padRight(`${C.bg0}  ${padRight(`${C.bg1}${C.sub} ${item.text}`, innerW, C.bg1)}`, cols, C.bg0));
      } else if (item.kind === "answer" || item.kind === "code") {
        styledFeed.push(padRight(`${C.bg0}  ${padRight(`${C.bg2} ${item.text}`, innerW, C.bg2)}`, cols, C.bg0));
      } else if (item.kind === "meta") {
        styledFeed.push(padRight(`${C.bg0}  ${C.muted}${item.text}${RST}`, cols, C.bg0));
        styledFeed.push(C.bg0 + " ".repeat(cols) + RST);
      } else if (item.kind === "sys") {
        for (const ln of wrapPlain(item.text, innerW - 2)) {
          styledFeed.push(padRight(`${C.bg0}  ${padRight(`${C.bg2}${C.sub} ${ln}`, innerW, C.bg2)}`, cols, C.bg0));
        }
        styledFeed.push(C.bg0 + " ".repeat(cols) + RST);
      } else if (item.kind === "err") {
        for (const ln of wrapPlain(item.text, innerW - 2)) {
          styledFeed.push(padRight(`${C.bg0}  ${padRight(`${C.bgErr}${C.err} ${ln}`, innerW, C.bgErr)}`, cols, C.bg0));
        }
        styledFeed.push(C.bg0 + " ".repeat(cols) + RST);
      }
    }

    const maxStart = Math.max(0, styledFeed.length - feedH);
    const startIdx = Math.max(0, maxStart - this.scrollOffset);
    for (let i = 0; i < feedH; i++) {
      lines.push(styledFeed[startIdx + i] || C.bg0 + " ".repeat(cols) + RST);
    }

    // Discord/Telegram-style floating "/" or "$" command popup card right above input
    if (this.acItems.length) {
      const popW = Math.min(74, cols - 4);
      lines.push(padRight(`${C.bg0}  ${padRight(`${C.bg2}${C.muted} Команды (↑/↓, Tab или клик)`, popW, C.bg2)}`, cols, C.bg0));
      this.acItems.forEach(([tok, desc], idx) => {
        const rowNum = lines.length + 1;
        const sel = idx === this.acIdx;
        const fill = sel ? C.bg4 : C.bg2;
        const tokStyled = `${BOLD}${sel ? C.white : accent}${tok.padEnd(15)}${RST}${fill}`;
        const descStyled = `${sel ? C.white : C.sub}${clipPlain(desc, popW - 19)}`;
        this._addHit(rowNum, 3, 3 + popW, () => this._applyAutocomplete(idx));
        lines.push(padRight(`${C.bg0}  ${padRight(`${fill} ${tokStyled} ${descStyled}`, popW, fill)}`, cols, C.bg0));
      });
      lines.push(C.bg0 + " ".repeat(cols) + RST);
    }

    // Footer input bar (#0B0B0D with #18181E input field)
    lines.push(C.bg1 + " ".repeat(cols) + RST);
    if (this.busy) {
      lines.push(padRight(`${C.bg1}  ${C.sub}${MODEL_DISPLAY_NAME} думает...`, cols, C.bg1));
    } else {
      const inputW = Math.max(20, cols - 4);
      const shown = this.inputText
        ? `${C.white}${clipPlain(this.cfg.promptSymbol + this.inputText + "▌", inputW - 2)}`
        : `${C.muted}Напишите задачу... (введите / для списка команд или $ для расширений)`;
      lines.push(padRight(`${C.bg1}  ${padRight(`${C.bg3} ${shown}`, inputW, C.bg3)}`, cols, C.bg1));
    }
    lines.push(
      padRight(
        `${C.bg1}  ${C.muted}Enter — отправить · / — команды · /permissions — права · /folder — папка · /config — настройки · Ctrl+C — выход`,
        cols,
        C.bg1
      )
    );
    lines.push(C.bg1 + " ".repeat(cols) + RST);

    // Overlay Modals (Permissions, Config, Patch Diff)
    if (this.mode === "permissions") {
      this._overlayPermissionsModal(lines, cols, rows);
    } else if (this.mode === "config") {
      this._overlayConfigModal(lines, cols, rows);
    } else if (this.mode === "patch" && this.pendingPatch) {
      this._overlayPatchModal(lines, cols, rows);
    }

    return lines.slice(0, rows);
  }

  _overlayModal(lines, cols, rows, title, bodyRows) {
    const modalW = Math.min(76, cols - 6);
    const modalH = bodyRows.length + 4;
    const top = Math.max(2, Math.floor((rows - modalH) / 2));
    const padL = Math.floor((cols - modalW) / 2);
    const left = C.bg0 + " ".repeat(padL);
    const right = C.bg0 + " ".repeat(cols - padL - modalW) + RST;

    const place = (offset, content, fill = C.bg2) => {
      const idx = top + offset;
      if (idx >= 0 && idx < lines.length) {
        lines[idx] = left + padRight(fill + content, modalW, fill) + right;
      }
      return idx + 1;
    };

    place(0, "");
    place(1, `  ${BOLD}${this._accent()}${title}${RST}`);
    place(2, `  ${C.muted}${"─".repeat(modalW - 4)}${RST}`);
    bodyRows.forEach((br, i) => {
      const rNum = place(3 + i, br.text, br.fill || C.bg2);
      if (br.onClick) this._addHit(rNum, padL + 2, padL + modalW - 2, br.onClick);
    });
    place(3 + bodyRows.length, "");
  }

  _overlayPermissionsModal(lines, cols, rows) {
    const cur = this.cfg.permissionMode === "FULL_PERMISSION" ? "Без разрешений (Авто)" : "С подтверждением (Ask)";
    const opts = [
      {
        label: "  Без разрешений — применять правки сразу (FULL_PERMISSION)",
        mode: "FULL_PERMISSION",
      },
      {
        label: "  Запрашивать разрешение — показывать diff перед правкой (ASK_MODE)",
        mode: "ASK_MODE",
      },
      { label: "  Отмена (Esc)", mode: null },
    ];
    const body = [
      { text: `  ${C.sub}Текущий режим: ${cur}` },
      { text: "" },
      ...opts.map((o, idx) => ({
        text: `${idx === this.permIdx ? `${BOLD}${C.black}` : C.white}${o.label}`,
        fill: idx === this.permIdx ? C.bgWhite : C.bg3,
        onClick: () => this._selectPermission(o.mode),
      })),
    ];
    this._overlayModal(lines, cols, rows, "Разрешения на правки (/permissions)", body);
  }

  _overlayConfigModal(lines, cols, rows) {
    const entries = [
      { key: "theme", label: "Цветовая тема", value: this.cfg.theme },
      { key: "mode", label: "Режим файлов", value: this.cfg.permissionMode === "FULL_PERMISSION" ? "auto" : "ask" },
      { key: "showPlan", label: "Показывать план", value: this.cfg.showPlan ? "on" : "off" },
      { key: "showToolLogs", label: "Логи инструментов", value: this.cfg.showToolLogs ? "on" : "off" },
      { key: "showTiming", label: "Время размышления", value: this.cfg.showTiming ? "on" : "off" },
      { key: "close", label: "Готово (Esc)", value: "" },
    ];
    const body = [
      { text: `  ${C.sub}Модель: ${MODEL_DISPLAY_NAME}  ·  Enter/клик чтобы переключить` },
      { text: "" },
      ...entries.map((e, idx) => ({
        text: `  ${idx === this.cfgIdx ? `${BOLD}${C.black}` : C.white}${e.label.padEnd(24)} ${e.value}`,
        fill: idx === this.cfgIdx ? C.bgWhite : C.bg3,
        onClick: () => {
          this.cfgIdx = idx;
          this._toggleConfigItem();
        },
      })),
    ];
    this._overlayModal(lines, cols, rows, "Настройки MimiCode CLI (/config)", body);
  }

  _overlayPatchModal(lines, cols, rows) {
    const p = this.pendingPatch;
    const diffLines = String(p.diff || "(новый файл)").split("\n").slice(0, 14);
    const body = [
      { text: `  ${C.white}${p.file} — ${p.explanation}` },
      ...diffLines.map((ln) => ({
        text: `  ${ln.startsWith("+") ? C.ok : ln.startsWith("-") ? C.err : C.sub}${clipPlain(ln, 68)}`,
        fill: C.bg1,
      })),
      { text: "" },
      {
        text: `  ${BOLD}${C.black}  Применить (Y)  `,
        fill: C.bgWhite,
        onClick: () => this._resolvePendingPatch(true),
      },
      {
        text: `  ${C.white}  Отклонить (N)  `,
        fill: C.bg3,
        onClick: () => this._resolvePendingPatch(false),
      },
    ];
    this._overlayModal(lines, cols, rows, "Подтверждение изменения файла", body);
  }

  render() {
    this.hitZones = [];
    const { cols, rows } = this._size();
    const frameRows =
      this.mode === "picker" || this.mode === "new_folder"
        ? this._buildPickerScreen(cols, rows)
        : this._buildChatScreen(cols, rows);
    process.stdout.write(SYNC_START + "\x1b[H" + frameRows.join("\n") + SYNC_END);
  }

  _pickerGoUp() {
    this.pickerDir = path.dirname(this.pickerDir);
    this._refreshPickerEntries();
    this.render();
  }

  _pickerOpenNativeExplorer() {
    this.statusMsg = "Открываю проводник системы...";
    this.render();
    const picked = pickFolderNativeOS(this.pickerDir);
    this.statusMsg = "";
    if (picked) {
      this.pickerDir = picked;
      this._refreshPickerEntries();
    }
    this.render();
  }

  _createNewFolderConfirm() {
    const name = this.newFolderName.trim();
    if (!name) {
      this.mode = "picker";
      this.render();
      return;
    }
    try {
      const target = path.join(this.pickerDir, name);
      fs.mkdirSync(target, { recursive: true });
      this._enterChat(target);
    } catch (err) {
      this.statusMsg = `Ошибка создания папки: ${err.message}`;
      this.mode = "picker";
      this.render();
    }
  }

  _selectPermission(mode) {
    this.mode = "chat";
    if (mode) {
      this.cfg.permissionMode = mode;
      saveConfig(this.cfg);
      const lbl = mode === "FULL_PERMISSION" ? "без запросов (FULL_PERMISSION)" : "с подтверждением diff (ASK_MODE)";
      this._pushFeed({ kind: "sys", text: `Режим разрешений обновлен: ${lbl}.` });
    } else {
      this.render();
    }
  }

  _toggleConfigItem() {
    const themeKeys = Object.keys(THEMES);
    if (this.cfgIdx === 0) {
      const next = (themeKeys.indexOf(this.cfg.theme) + 1) % themeKeys.length;
      this.cfg.theme = themeKeys[next];
    } else if (this.cfgIdx === 1) {
      this.cfg.permissionMode = this.cfg.permissionMode === "FULL_PERMISSION" ? "ASK_MODE" : "FULL_PERMISSION";
    } else if (this.cfgIdx === 2) {
      this.cfg.showPlan = !this.cfg.showPlan;
    } else if (this.cfgIdx === 3) {
      this.cfg.showToolLogs = !this.cfg.showToolLogs;
    } else if (this.cfgIdx === 4) {
      this.cfg.showTiming = !this.cfg.showTiming;
    } else {
      this.mode = "chat";
      this.render();
      return;
    }
    saveConfig(this.cfg);
    this.render();
  }

  _resolvePendingPatch(approve) {
    if (!this.pendingPatch) return;
    const pid = this.pendingPatch.patch_id;
    this.pendingPatch = null;
    this.mode = "chat";
    this.tools.resolvePatch(this.cfg, pid, approve);
    this.render();
  }

  _applyAutocomplete(idx = this.acIdx) {
    if (!this.acItems.length) return false;
    const tok = this.acItems[Math.max(0, Math.min(idx, this.acItems.length - 1))][0];
    this.inputText = this.inputText.slice(0, this.acStart) + tok + " ";
    this.acItems = [];
    this.render();
    return true;
  }

  _enterChat(dirPath) {
    this.cfg.workspacePath = path.resolve(dirPath);
    this.mode = "chat";
    this.statusMsg = "";
    this.feed = [
      {
        kind: "sys",
        text: `Рабочая папка: ${this.cfg.workspacePath}\nМодель: ${MODEL_DISPLAY_NAME} · Расширения: /skill <url>, /mcp <url>`,
      },
    ];
    this.render();
  }

  async _handleChatSubmit(line) {
    const parts = line.split(/\s+/);
    const cmd = parts[0].toLowerCase();

    if (cmd === "/exit" || cmd === "/quit") return this.exit();
    if (cmd === "/clear") {
      this.feed = [];
      this.render();
      return;
    }
    if (cmd === "/folder") {
      this.pickerDir = path.resolve(this.cfg.workspacePath);
      this._refreshPickerEntries();
      this.mode = "picker";
      this.render();
      return;
    }
    if (cmd === "/permissions" || cmd === "/perm") {
      const arg = (parts[1] || "").toLowerCase();
      if (["auto", "full", "off", "full_permission"].includes(arg)) return this._selectPermission("FULL_PERMISSION");
      if (["ask", "on", "confirm", "ask_mode"].includes(arg)) return this._selectPermission("ASK_MODE");
      this.permIdx = this.cfg.permissionMode === "FULL_PERMISSION" ? 0 : 1;
      this.mode = "permissions";
      this.render();
      return;
    }
    if (cmd === "/config") {
      if (parts[1]?.toLowerCase() === "set" && parts.length >= 4) {
        const k = parts[2].toLowerCase();
        const v = parts.slice(3).join(" ");
        if (k === "theme" && THEMES[v]) this.cfg.theme = v;
        else if (k === "mode" && ["auto", "ask"].includes(v.toLowerCase())) this.cfg.permissionMode = v.toLowerCase() === "auto" ? "FULL_PERMISSION" : "ASK_MODE";
        else if (k === "show_plan") this.cfg.showPlan = ["on", "true", "1"].includes(v.toLowerCase());
        else if (k === "show_timing") this.cfg.showTiming = ["on", "true", "1"].includes(v.toLowerCase());
        else if (k === "show_tool_logs") this.cfg.showToolLogs = ["on", "true", "1"].includes(v.toLowerCase());
        else if (k === "temperature") this.cfg.temperature = Math.max(0, Math.min(1, Number(v) || 0.2));
        else if (k === "runtime_url") this.cfg.runtimeUrl = v;
        else return this._pushFeed({ kind: "err", text: `Неизвестный параметр: ${k}` });
        saveConfig(this.cfg);
        return this._pushFeed({ kind: "sys", text: `Сохранено: ${k} = ${v}` });
      }
      this.cfgIdx = 0;
      this.mode = "config";
      this.render();
      return;
    }
    if (cmd === "/doctor") {
      const snap = nativePreflight(this.cfg.workspacePath);
      const h = await this.engine.checkHealth(this.cfg);
      this._pushFeed({
        kind: "sys",
        text: [
          `MimiCode CLI v${VERSION}`,
          `Модель: ${MODEL_DISPLAY_NAME} — ${h.ready ? "готова (online)" : h.error}`,
          `Ядро: ${hasNativeCore() ? "Rust + C++17 native" : "Node.js fallback"}`,
          `ОС: ${snap.os} · Node ${snap.node || process.version}`,
          `Скиллы ($): ${this.skills.skills.size} · MCP ($): ${this.mcp.servers.size}`,
        ].join("\n"),
      });
      return;
    }
    if (cmd === "/context") {
      const m = this.contextStore.getStateWithMeta();
      this._pushFeed({
        kind: "sys",
        text: `context.json: ${m.estimated_tokens} токенов · файлов: ${Object.keys(m.project_map || {}).length} · записей: ${(m.history || []).length}`,
      });
      return;
    }
    if (cmd === "/skills") {
      const list = this.skills.listSkills();
      this._pushFeed({
        kind: "sys",
        text: list.length ? list.map((s) => `${s.ping} — ${s.description}`).join("\n") : "Скиллы не установлены. Используйте /skill <url>",
      });
      return;
    }
    if (cmd === "/mcps") {
      const list = this.mcp.listServers();
      this._pushFeed({
        kind: "sys",
        text: list.length ? list.map((m) => `${m.ping} (${m.transport}, инструментов: ${(m.tools || []).length})`).join("\n") : "MCP не подключены. Используйте /mcp <url>",
      });
      return;
    }
    if (cmd === "/skill" && parts.length === 3 && ["rm", "del", "remove"].includes(parts[1].toLowerCase())) {
      const ok = this.skills.delete(parts[2]);
      this._pushFeed({ kind: "sys", text: ok ? `Удален $${parts[2]}` : `Скилл '${parts[2]}' не найден` });
      return;
    }
    if (cmd === "/mcp" && parts.length === 3 && ["rm", "del", "remove"].includes(parts[1].toLowerCase())) {
      const ok = this.mcp.deleteServer(parts[2]);
      this._pushFeed({ kind: "sys", text: ok ? `Отключен $${parts[2]}` : `MCP '${parts[2]}' не найден` });
      return;
    }
    if (cmd === "/help") {
      this._pushFeed({ kind: "sys", text: SLASH_COMMANDS.map(([t, d]) => `${t.padEnd(15)} ${d}`).join("\n") });
      return;
    }

    // Run Agent Loop
    this.busy = true;
    this._pushFeed([
      { kind: "user", text: line },
      { kind: "asstHead", text: MODEL_DISPLAY_NAME },
    ]);

    try {
      const seenPlans = new Set();
      for await (const ev of this.orchestrator.runStream(this.cfg, line)) {
        if (ev.event === "plan_done" && this.cfg.showPlan && ev.plan && !seenPlans.has(ev.plan)) {
          seenPlans.add(ev.plan);
          this._pushFeed([{ kind: "plan", text: "ПЛАН" }, ...ev.plan.split("\n").map((l) => ({ kind: "plan", text: l }))]);
        } else if (ev.event === "tool_start" && this.cfg.showToolLogs) {
          this._pushFeed({ kind: "tool", text: `> ${ev.tool}  ${ev.label}` });
        } else if (ev.event === "tool_result" && this.cfg.showToolLogs) {
          this._pushFeed({ kind: "tool", text: `  [${ev.ok ? "OK" : "ERR"}] ${ev.summary || ""}` });
        } else if (ev.event === "patch_pending") {
          this.pendingPatch = ev.patch;
          this.mode = "patch";
          this.render();
        } else if (ev.event === "patch_applied" && this.cfg.showToolLogs) {
          this._pushFeed({ kind: "tool", text: `  [Записано] ${ev.file}${ev.bytes ? ` (${ev.bytes} B)` : ""}` });
        } else if (ev.event === "patch_rejected" && this.cfg.showToolLogs) {
          this._pushFeed({ kind: "tool", text: `  [Отклонено] ${ev.file}` });
        } else if (ev.event === "error") {
          this._pushFeed({ kind: "err", text: `Ошибка: ${ev.message}` });
        } else if (ev.event === "final") {
          const mdRows = renderMarkdownRows(ev.answer || "", this._size().cols, this._accent());
          const meta = [];
          if (this.cfg.showTiming) meta.push(`Думал ${Number(ev.elapsed_sec || 0).toFixed(1)} сек`);
          if (ev.modified_files?.length) meta.push("Файлы: " + ev.modified_files.map((m) => m.file).join(", "));
          this._pushFeed([...mdRows, ...(meta.length ? [{ kind: "meta", text: meta.join(" · ") }] : [])]);
        }
      }
    } finally {
      this.busy = false;
      this.pendingPatch = null;
      if (this.mode === "patch") this.mode = "chat";
      this.render();
    }
  }

  _handleMouseSgr(seq) {
    const m = seq.match(/^\x1b\[<(\d+);(\d+);(\d+)([Mm])$/);
    if (!m) return false;
    const btn = Number(m[1]);
    const x = Number(m[2]);
    const y = Number(m[3]);
    const pressed = m[4] === "M";

    if (btn === 64) {
      // Wheel up
      if (this.mode === "picker") this.pickerIdx = Math.max(0, this.pickerIdx - 1);
      else this.scrollOffset += 3;
      this.render();
      return true;
    }
    if (btn === 65) {
      // Wheel down
      if (this.mode === "picker") this.pickerIdx = Math.min(this.pickerEntries.length - 1, this.pickerIdx + 1);
      else this.scrollOffset = Math.max(0, this.scrollOffset - 3);
      this.render();
      return true;
    }
    if (btn === 0 && pressed) {
      for (let i = this.hitZones.length - 1; i >= 0; i--) {
        const z = this.hitZones[i];
        if (y === z.row && x >= z.x1 && x <= z.x2) {
          z.action();
          return true;
        }
      }
    }
    return true;
  }

  exit() {
    try {
      process.stdin.setRawMode(false);
    } catch {}
    process.stdout.write(ALT_OFF);
    process.exit(0);
  }

  start(skipPicker = false) {
    process.stdout.write(ALT_ON);
    if (process.stdin.isTTY) process.stdin.setRawMode(true);

    // Intercept SGR mouse sequences before readline keypress parsing
    process.stdin.on("data", (buf) => {
      const s = buf.toString("utf-8");
      if (s.startsWith("\x1b[<")) {
        this._handleMouseSgr(s);
      }
    });

    readline.emitKeypressEvents(process.stdin);

    if (skipPicker) {
      this._enterChat(this.cfg.workspacePath);
    } else {
      this._refreshPickerEntries();
      this.mode = "picker";
      this.render();
    }

    process.stdout.on("resize", () => this.render());

    process.stdin.on("keypress", (str, key) => {
      if (str && str.startsWith("\x1b[<")) return;
      if (key && key.ctrl && key.name === "c") return this.exit();

      if (this.mode === "permissions") {
        if (key?.name === "up") {
          this.permIdx = (this.permIdx + 2) % 3;
          this.render();
        } else if (key?.name === "down") {
          this.permIdx = (this.permIdx + 1) % 3;
          this.render();
        } else if (key?.name === "return") {
          this._selectPermission(this.permIdx === 0 ? "FULL_PERMISSION" : this.permIdx === 1 ? "ASK_MODE" : null);
        } else if (key?.name === "escape") {
          this._selectPermission(null);
        }
        return;
      }

      if (this.mode === "config") {
        if (key?.name === "up") {
          this.cfgIdx = (this.cfgIdx + 5) % 6;
          this.render();
        } else if (key?.name === "down") {
          this.cfgIdx = (this.cfgIdx + 1) % 6;
          this.render();
        } else if (key?.name === "return" || key?.name === "space") {
          this._toggleConfigItem();
        } else if (key?.name === "escape") {
          this.mode = "chat";
          this.render();
        }
        return;
      }

      if (this.mode === "patch" && this.pendingPatch) {
        const ch = (str || "").toLowerCase();
        if (ch === "y" || ch === "д") this._resolvePendingPatch(true);
        else if (ch === "n" || ch === "н" || key?.name === "escape") this._resolvePendingPatch(false);
        return;
      }

      if (this.mode === "new_folder") {
        if (key?.name === "escape") {
          this.mode = "picker";
          this.newFolderName = "";
          this.render();
        } else if (key?.name === "return") {
          this._createNewFolderConfirm();
        } else if (key?.name === "backspace") {
          this.newFolderName = this.newFolderName.slice(0, -1);
          this.render();
        } else if (str && !key?.ctrl && !key?.meta) {
          this.newFolderName += str;
          this.render();
        }
        return;
      }

      if (this.mode === "picker") {
        if (key?.name === "up") {
          this.pickerIdx = Math.max(0, this.pickerIdx - 1);
          this.render();
        } else if (key?.name === "down") {
          this.pickerIdx = Math.min(this.pickerEntries.length - 1, this.pickerIdx + 1);
          this.render();
        } else if (key?.name === "return") {
          const ent = this.pickerEntries[this.pickerIdx];
          if (ent) {
            this.pickerDir = ent.full;
            this._refreshPickerEntries();
            this.render();
          }
        } else if ((str || "").toLowerCase() === "o" || key?.name === "space") {
          this._enterChat(this.pickerDir);
        } else if ((str || "").toLowerCase() === "n") {
          this.mode = "new_folder";
          this.newFolderName = "";
          this.render();
        } else if ((str || "").toLowerCase() === "e") {
          this._pickerOpenNativeExplorer();
        } else if ((str || "").toLowerCase() === "q") {
          this.exit();
        }
        return;
      }

      // Chat mode
      if (this.busy) return;
      if (this.acItems.length) {
        if (key?.name === "up") {
          this.acIdx = (this.acIdx - 1 + this.acItems.length) % this.acItems.length;
          this.render();
          return;
        }
        if (key?.name === "down") {
          this.acIdx = (this.acIdx + 1) % this.acItems.length;
          this.render();
          return;
        }
        if (key?.name === "tab") {
          this._applyAutocomplete();
          return;
        }
        if (key?.name === "escape") {
          this.acItems = [];
          this.render();
          return;
        }
      }

      if (key?.name === "pageup") {
        this.scrollOffset += 6;
        this.render();
      } else if (key?.name === "pagedown") {
        this.scrollOffset = Math.max(0, this.scrollOffset - 6);
        this.render();
      } else if (key?.name === "return") {
        const text = this.inputText.trim();
        if (this.acItems.length && !this.acItems.some(([t]) => t === text) && text.startsWith("/")) {
          this._applyAutocomplete();
          return;
        }
        this.inputText = "";
        this.acItems = [];
        this.render();
        if (text) this._handleChatSubmit(text);
      } else if (key?.name === "backspace") {
        this.inputText = this.inputText.slice(0, -1);
        this._updateAutocomplete();
        this.render();
      } else if (str && !key?.ctrl && !key?.meta) {
        this.inputText += str;
        this._updateAutocomplete();
        this.render();
      }
    });
  }
}
