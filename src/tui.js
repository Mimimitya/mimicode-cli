import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { MODEL_DISPLAY_NAME, THEMES, VERSION, saveConfig } from "./config.js";
import { hasNativeCore, nativePreflight } from "./nativeBridge.js";

const RST = "\x1b[0m";
const BOLD = "\x1b[1m";
const INV = "\x1b[7m";
const CLEAR = "\x1b[2J\x1b[H";
const ALT_ON = "\x1b[?1049h";
const ALT_OFF = "\x1b[?1049l";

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

function centerLine(text, width) {
  const plainLen = text.replace(/\x1b\[[0-9;]*m/g, "").length;
  const pad = Math.max(0, Math.floor((width - plainLen) / 2));
  return " ".repeat(pad) + text;
}

function formatMdAnsi(md, pal) {
  const lines = String(md || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inCode = false;
  for (const raw of lines) {
    if (raw.trim().startsWith("```")) {
      inCode = !inCode;
      out.push(`${pal.dim}${"─".repeat(48)}${RST}`);
      continue;
    }
    if (inCode) {
      out.push(`  \x1b[37m${raw}${RST}`);
      continue;
    }
    let ln = raw;
    if (/^#{1,4}\s+/.test(ln)) {
      out.push(`${pal.accent}${ln.replace(/^#{1,4}\s+/, "")}${RST}`);
      continue;
    }
    ln = ln.replace(/\*\*([^*\n]+)\*\*/g, `${BOLD}$1${RST}`);
    ln = ln.replace(/`([^`\n]+)`/g, `\x1b[48;5;236m $1 ${RST}`);
    out.push(ln);
  }
  return out;
}

function wrapLines(lines, width) {
  const w = Math.max(30, width - 4);
  const out = [];
  for (const ln of lines) {
    if (ln.replace(/\x1b\[[0-9;]*m/g, "").length <= w) {
      out.push(ln);
    } else {
      let rest = ln;
      while (rest.length > w) {
        out.push(rest.slice(0, w));
        rest = rest.slice(w);
      }
      if (rest) out.push(rest);
    }
  }
  return out;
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

    this.mode = "picker"; // "picker" | "chat" | "patch" | "new_folder"
    this.pickerDir = path.resolve(cfg.workspacePath);
    this.pickerEntries = [];
    this.pickerIdx = 0;
    this.newFolderName = "";

    this.logLines = [];
    this.scrollOffset = 0;
    this.inputText = "";
    this.acItems = [];
    this.acIdx = 0;
    this.acStart = 0;
    this.busy = false;
    this.statusMsg = "";
    this.pendingPatch = null;
  }

  _pal() {
    return THEMES[this.cfg.theme] || THEMES.white;
  }

  _size() {
    return {
      cols: process.stdout.columns || 110,
      rows: process.stdout.rows || 32,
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
    let cands = [];
    if (prefix === "/") {
      cands = SLASH_COMMANDS;
    } else {
      cands = [
        ...this.skills.listSkills().map((s) => [s.ping, s.description]),
        ...this.mcp.listServers().map((s) => [s.ping, `MCP (${s.transport}, инструментов: ${(s.tools || []).length})`]),
      ];
    }
    this.acItems = cands.filter(([tok]) => tok.toLowerCase().slice(1).startsWith(q)).slice(0, 8);
    this.acIdx = Math.min(this.acIdx, Math.max(0, this.acItems.length - 1));
  }

  _pushLog(lines) {
    const arr = Array.isArray(lines) ? lines : [String(lines)];
    this.logLines.push(...arr);
    this.scrollOffset = 0;
    this.render();
  }

  render() {
    const { cols, rows } = this._size();
    const pal = this._pal();
    let out = CLEAR;

    if (this.mode === "picker" || this.mode === "new_folder") {
      out += "\n";
      for (const b of MIMIAI_BANNER) out += centerLine(`${pal.accent}${b}${RST}`, cols) + "\n";
      out += centerLine(`${pal.dim}${MODEL_DISPLAY_NAME}  ·  Выберите папку проекта или создайте новую${RST}`, cols) + "\n\n";
      out += `  ${pal.accent}Текущая папка:${RST} ${this.pickerDir}\n`;
      out += `  ${pal.dim}${"─".repeat(Math.max(20, cols - 4))}${RST}\n`;

      const listRows = Math.max(5, rows - 17);
      const start = Math.max(0, this.pickerIdx - Math.floor(listRows / 2));
      const slice = this.pickerEntries.slice(start, start + listRows);
      slice.forEach((ent, i) => {
        const realIdx = start + i;
        const prefix = realIdx === this.pickerIdx ? `${INV} > ${ent.name} ${RST}` : `   ${ent.name}`;
        out += `  ${prefix}\n`;
      });

      if (this.mode === "new_folder") {
        out += `\n  ${pal.accent}Имя новой папки:${RST} ${this.newFolderName}▌  ${pal.dim}(Enter — создать, Esc — отмена)${RST}\n`;
      } else {
        out += `\n  ${pal.dim}[↑/↓] выбор · [Enter] войти · [O] открыть эту папку · [E] проводник системы · [N] создать новую · [Q] выход${RST}\n`;
      }
      if (this.statusMsg) out += `  ${pal.err}${this.statusMsg}${RST}\n`;
      process.stdout.write(out);
      return;
    }

    // Main Fullscreen Chat Workspace
    for (const b of MIMIAI_BANNER) out += centerLine(`${pal.accent}${b}${RST}`, cols) + "\n";
    const modeLabel = this.cfg.permissionMode === "FULL_PERMISSION" ? "Авто" : "Подтверждать";
    const coreLabel = hasNativeCore() ? "Rust+C++" : "Node";
    out +=
      centerLine(
        `${pal.dim}${MODEL_DISPLAY_NAME} · ${coreLabel} · Папка: ${this.cfg.workspacePath} · Файлы: ${modeLabel}${RST}`,
        cols
      ) + "\n";
    out += `${pal.dim}${"─".repeat(cols)}${RST}\n`;

    const popupHeight = this.acItems.length ? this.acItems.length + 2 : 0;
    const headerHeight = 9;
    const footerHeight = 4 + popupHeight;
    const bodyHeight = Math.max(4, rows - headerHeight - footerHeight);

    const wrapped = wrapLines(this.logLines, cols);
    const maxStart = Math.max(0, wrapped.length - bodyHeight);
    const startIdx = Math.max(0, maxStart - this.scrollOffset);
    const visible = wrapped.slice(startIdx, startIdx + bodyHeight);

    for (let i = 0; i < bodyHeight; i++) {
      out += `  ${visible[i] || ""}\n`;
    }

    // Discord/Telegram-style floating "/" or "$" command popup right ABOVE input
    if (this.acItems.length) {
      out += `${pal.dim}┌─ Команды ${"─".repeat(Math.max(10, Math.min(64, cols - 16)))}${RST}\n`;
      this.acItems.forEach(([tok, desc], idx) => {
        const row = `${tok.padEnd(15)} ${desc}`.slice(0, cols - 6);
        out += idx === this.acIdx ? `  ${INV} ${row} ${RST}\n` : `  ${pal.accent}${tok.padEnd(15)}${RST} ${pal.dim}${desc.slice(0, cols - 24)}${RST}\n`;
      });
      out += `${pal.dim}└${"─".repeat(Math.max(10, Math.min(73, cols - 6)))}${RST}\n`;
    }

    out += `${pal.dim}${"─".repeat(cols)}${RST}\n`;
    if (this.mode === "patch" && this.pendingPatch) {
      out += `  ${pal.accent}Применить изменения в ${this.pendingPatch.file}? [Y] Да / [N] Нет${RST}\n`;
    } else if (this.busy) {
      out += `  ${pal.dim}${MODEL_DISPLAY_NAME} думает...${RST}\n`;
    } else {
      out += `  ${pal.accent}${this.cfg.promptSymbol}${RST}${this.inputText}▌\n`;
    }
    out += `  ${pal.dim}/ — команды · /permissions — права · /folder — папка · /config — настройки · PgUp/PgDn — прокрутка · Ctrl+C — выход${RST}`;
    process.stdout.write(out);
  }

  _enterChat(dirPath) {
    this.cfg.workspacePath = path.resolve(dirPath);
    this.mode = "chat";
    this.statusMsg = "";
    this.logLines = [
      `${this._pal().dim}Рабочая папка: ${this.cfg.workspacePath}${RST}`,
      `${this._pal().dim}Модель: ${MODEL_DISPLAY_NAME} · Расширения: /skill <url>, /mcp <url>${RST}`,
      "",
    ];
    this.render();
  }

  async _handleChatSubmit(line) {
    const pal = this._pal();
    const parts = line.split(/\s+/);
    const cmd = parts[0].toLowerCase();

    if (cmd === "/exit" || cmd === "/quit") return this.exit();
    if (cmd === "/clear") {
      this.logLines = [];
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
      if (["auto", "full", "off", "full_permission"].includes(arg)) this.cfg.permissionMode = "FULL_PERMISSION";
      else if (["ask", "on", "confirm", "ask_mode"].includes(arg)) this.cfg.permissionMode = "ASK_MODE";
      else this.cfg.permissionMode = this.cfg.permissionMode === "FULL_PERMISSION" ? "ASK_MODE" : "FULL_PERMISSION";
      saveConfig(this.cfg);
      const lbl = this.cfg.permissionMode === "FULL_PERMISSION" ? "без запросов (FULL_PERMISSION)" : "с подтверждением diff (ASK_MODE)";
      this._pushLog([`${pal.ok}Разрешения обновлены:${RST} ${lbl}`, ""]);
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
        else {
          this._pushLog(`${pal.err}Неизвестный параметр: ${k}${RST}`);
          return;
        }
        saveConfig(this.cfg);
        this._pushLog([`${pal.ok}Сохранено:${RST} ${k} = ${v}`, ""]);
      } else {
        this._pushLog([
          `${pal.accent}Настройки MimiCode CLI (${MODEL_DISPLAY_NAME})${RST}`,
          `  theme          = ${this.cfg.theme}  (white | cyan | green | amber | minimal)`,
          `  mode           = ${this.cfg.permissionMode === "FULL_PERMISSION" ? "auto" : "ask"}`,
          `  show_plan      = ${this.cfg.showPlan ? "on" : "off"}`,
          `  show_timing    = ${this.cfg.showTiming ? "on" : "off"}`,
          `  show_tool_logs = ${this.cfg.showToolLogs ? "on" : "off"}`,
          `  temperature    = ${this.cfg.temperature}`,
          `  runtime_url    = ${this.cfg.runtimeUrl}`,
          `${pal.dim}Изменить: /config set <параметр> <значение>${RST}`,
          "",
        ]);
      }
      return;
    }
    if (cmd === "/doctor") {
      const snap = nativePreflight(this.cfg.workspacePath);
      const h = await this.engine.checkHealth(this.cfg);
      this._pushLog([
        `${pal.accent}Диагностика MimiCode CLI v${VERSION}${RST}`,
        `  Модель:  ${MODEL_DISPLAY_NAME} — ${h.ready ? `${pal.ok}готова (online)${RST}` : `${pal.err}${h.error}${RST}`}`,
        `  Ядро:    ${hasNativeCore() ? "Rust + C++17 native" : "Node.js fallback"}`,
        `  ОС:      ${snap.os} · Node ${snap.node || process.version}`,
        `  Скиллы:  ${this.skills.skills.size} · MCP: ${this.mcp.servers.size}`,
        "",
      ]);
      return;
    }
    if (cmd === "/context") {
      const m = this.contextStore.getStateWithMeta();
      this._pushLog([`context.json: ${m.estimated_tokens} токенов · файлов: ${Object.keys(m.project_map || {}).length} · записей: ${(m.history || []).length}`, ""]);
      return;
    }
    if (cmd === "/skills") {
      const list = this.skills.listSkills();
      this._pushLog(list.length ? [...list.map((s) => `  ${pal.accent}${s.ping}${RST} — ${s.description}`), ""] : ["Скиллы не установлены. Используйте /skill <url>", ""]);
      return;
    }
    if (cmd === "/mcps") {
      const list = this.mcp.listServers();
      this._pushLog(list.length ? [...list.map((m) => `  ${pal.accent}${m.ping}${RST} (${m.transport}, инструментов: ${(m.tools || []).length})`), ""] : ["MCP не подключены. Используйте /mcp <url>", ""]);
      return;
    }
    if (cmd === "/skill" && parts.length === 3 && ["rm", "del", "remove"].includes(parts[1].toLowerCase())) {
      const ok = this.skills.delete(parts[2]);
      this._pushLog([ok ? `Удален $${parts[2]}` : `Скилл '${parts[2]}' не найден`, ""]);
      return;
    }
    if (cmd === "/mcp" && parts.length === 3 && ["rm", "del", "remove"].includes(parts[1].toLowerCase())) {
      const ok = this.mcp.deleteServer(parts[2]);
      this._pushLog([ok ? `Отключен $${parts[2]}` : `MCP '${parts[2]}' не найден`, ""]);
      return;
    }
    if (cmd === "/help") {
      this._pushLog([...SLASH_COMMANDS.map(([t, d]) => `  ${pal.accent}${t.padEnd(15)}${RST} ${pal.dim}${d}${RST}`), ""]);
      return;
    }

    // Run Agent Loop
    this.busy = true;
    this._pushLog([`${INV} Вы: ${line} ${RST}`, `${pal.accent}${MODEL_DISPLAY_NAME}${RST}`]);

    try {
      const seenPlans = new Set();
      for await (const ev of this.orchestrator.runStream(this.cfg, line)) {
        if (ev.event === "plan_done" && this.cfg.showPlan && ev.plan && !seenPlans.has(ev.plan)) {
          seenPlans.add(ev.plan);
          this._pushLog([`${pal.dim}ПЛАН:${RST}`, ...ev.plan.split("\n").map((l) => `  ${pal.dim}${l}${RST}`)]);
        } else if (ev.event === "tool_start" && this.cfg.showToolLogs) {
          this._pushLog(`${pal.dim}>${RST} ${ev.tool} ${pal.dim}${ev.label}${RST}`);
        } else if (ev.event === "tool_result" && this.cfg.showToolLogs) {
          this._pushLog(`  ${ev.ok ? `${pal.ok}OK${RST}` : `${pal.err}ERR${RST}`} ${pal.dim}${ev.summary || ""}${RST}`);
        } else if (ev.event === "patch_pending") {
          this.pendingPatch = ev.patch;
          this.mode = "patch";
          this._pushLog([`${pal.accent}Diff: ${ev.patch.file} — ${ev.patch.explanation}${RST}`, ...String(ev.patch.diff || "").split("\n").slice(0, 20)]);
        } else if (ev.event === "patch_applied" && this.cfg.showToolLogs) {
          this._pushLog(`  ${pal.ok}Записано${RST} ${ev.file}${ev.bytes ? ` (${ev.bytes} B)` : ""}`);
        } else if (ev.event === "patch_rejected" && this.cfg.showToolLogs) {
          this._pushLog(`  ${pal.err}Отклонено${RST} ${ev.file}`);
        } else if (ev.event === "error") {
          this._pushLog([`${pal.err}Ошибка: ${ev.message}${RST}`, ""]);
        } else if (ev.event === "final") {
          const mdLines = formatMdAnsi(ev.answer || "", pal);
          const meta = [];
          if (this.cfg.showTiming) meta.push(`Думал ${Number(ev.elapsed_sec || 0).toFixed(1)} сек`);
          if (ev.modified_files?.length) meta.push("Файлы: " + ev.modified_files.map((m) => m.file).join(", "));
          this._pushLog(["", ...mdLines, meta.length ? `${pal.dim}${meta.join(" · ")}${RST}` : "", ""]);
        }
      }
    } finally {
      this.busy = false;
      this.pendingPatch = null;
      if (this.mode === "patch") this.mode = "chat";
      this.render();
    }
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
    readline.emitKeypressEvents(process.stdin);
    if (process.stdin.isTTY) process.stdin.setRawMode(true);

    if (skipPicker) {
      this._enterChat(this.cfg.workspacePath);
    } else {
      this._refreshPickerEntries();
      this.mode = "picker";
      this.render();
    }

    process.stdout.on("resize", () => this.render());

    process.stdin.on("keypress", (str, key) => {
      if (key && key.ctrl && key.name === "c") return this.exit();

      if (this.mode === "patch" && this.pendingPatch) {
        const ch = (str || "").toLowerCase();
        if (ch === "y" || ch === "д") {
          const pid = this.pendingPatch.patch_id;
          this.pendingPatch = null;
          this.mode = "chat";
          this.tools.resolvePatch(this.cfg, pid, true);
          this.render();
        } else if (ch === "n" || ch === "н" || key?.name === "escape") {
          const pid = this.pendingPatch.patch_id;
          this.pendingPatch = null;
          this.mode = "chat";
          this.tools.resolvePatch(this.cfg, pid, false);
          this.render();
        }
        return;
      }

      if (this.mode === "new_folder") {
        if (key?.name === "escape") {
          this.mode = "picker";
          this.newFolderName = "";
          this.render();
        } else if (key?.name === "return") {
          const name = this.newFolderName.trim();
          if (name) {
            const target = path.join(this.pickerDir, name);
            fs.mkdirSync(target, { recursive: true });
            this._enterChat(target);
          } else {
            this.mode = "picker";
            this.render();
          }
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
          const picked = pickFolderNativeOS(this.pickerDir);
          if (picked) {
            this.pickerDir = picked;
            this._refreshPickerEntries();
          }
          this.render();
        } else if ((str || "").toLowerCase() === "q") {
          this.exit();
        }
        return;
      }

      // Chat mode input handling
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
          const tok = this.acItems[this.acIdx][0];
          this.inputText = this.inputText.slice(0, this.acStart) + tok + " ";
          this.acItems = [];
          this.render();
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
          const tok = this.acItems[this.acIdx][0];
          this.inputText = this.inputText.slice(0, this.acStart) + tok + " ";
          this.acItems = [];
          this.render();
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
