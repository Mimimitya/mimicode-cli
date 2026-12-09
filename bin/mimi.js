#!/usr/bin/env node
import path from "node:path";
import { MODEL_DISPLAY_NAME, VERSION, loadConfig } from "../src/config.js";
import { ContextStore } from "../src/contextStore.js";
import { GraphiteEngine } from "../src/engine.js";
import { MCPManager } from "../src/mcpManager.js";
import { hasNativeCore, nativePreflight } from "../src/nativeBridge.js";
import { AgentOrchestrator } from "../src/orchestrator.js";
import { SkillsManager } from "../src/skillsManager.js";
import { WorkspaceTools } from "../src/tools.js";
import { MimiTUI } from "../src/tui.js";

function parseArgs(argv) {
  const out = { dir: null, ask: false, auto: false, version: false, help: false, prompt: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "-v" || a === "--version") out.version = true;
    else if (a === "-h" || a === "--help") out.help = true;
    else if (a === "--ask") out.ask = true;
    else if (a === "--auto") out.auto = true;
    else if ((a === "-d" || a === "--dir") && argv[i + 1]) out.dir = argv[++i];
    else out.prompt.push(a);
  }
  return out;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.version) {
    console.log(`MimiCode CLI ${VERSION} (${MODEL_DISPLAY_NAME}) [${hasNativeCore() ? "Rust+C++17" : "Node.js"}]`);
    return;
  }
  if (args.help) {
    console.log(`MimiCode CLI ${VERSION} (${MODEL_DISPLAY_NAME})\n`);
    console.log("Использование:");
    console.log("  mimi                  Полноэкранный TUI с выбором папки");
    console.log("  mimi -d <папка>       Открыть сразу в указанной папке");
    console.log('  mimi "запрос"         Одноразовый запрос в текущей папке');
    console.log("  mimi doctor           Диагностика MimiAI Graphite 2.3 и Rust+C++ ядра");
    console.log("  mimi --ask | --auto   Режим разрешений на правки файлов");
    return;
  }

  const cfg = loadConfig();
  if (args.ask) cfg.permissionMode = "ASK_MODE";
  if (args.auto) cfg.permissionMode = "FULL_PERMISSION";
  cfg.workspacePath = path.resolve(args.dir || process.cwd());

  const engine = new GraphiteEngine();
  const contextStore = new ContextStore(engine);
  const tools = new WorkspaceTools(engine, contextStore);
  const skills = new SkillsManager();
  const mcp = new MCPManager();
  const orchestrator = new AgentOrchestrator({ engine, contextStore, tools, skills, mcp });

  if (args.prompt.length === 1 && args.prompt[0] === "doctor") {
    const snap = nativePreflight(cfg.workspacePath);
    const h = await engine.checkHealth(cfg);
    console.log(`MimiCode CLI v${VERSION}`);
    console.log(`Модель:       ${MODEL_DISPLAY_NAME} — ${h.ready ? "готова (online)" : h.error}`);
    console.log(`Нативное ядро:${hasNativeCore() ? " Rust + C++17 (mimicode-core)" : " Node.js fallback"}`);
    console.log(`ОС:           ${snap.os}`);
    console.log(`Node.js:      ${snap.node || process.version}`);
    console.log(`Rust:         ${snap.rust || "не установлен"}`);
    console.log(`Скиллы ($):   ${skills.skills.size}`);
    console.log(`MCP ($):      ${mcp.servers.size}`);
    return;
  }

  if (args.prompt.length > 0) {
    const text = args.prompt.join(" ");
    for await (const ev of orchestrator.runStream(cfg, text)) {
      if (ev.event === "tool_start") console.log(`> ${ev.tool} ${ev.label}`);
      else if (ev.event === "tool_result") console.log(`  [${ev.ok ? "OK" : "ERR"}] ${ev.summary || ""}`);
      else if (ev.event === "error") console.error(`Ошибка: ${ev.message}`);
      else if (ev.event === "final") {
        console.log(`\n${MODEL_DISPLAY_NAME}\n${ev.answer}\n\nДумал ${ev.elapsed_sec} сек`);
      }
    }
    return;
  }

  const tui = new MimiTUI({ cfg, engine, contextStore, tools, skills, mcp, orchestrator });
  tui.start(Boolean(args.dir));
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
