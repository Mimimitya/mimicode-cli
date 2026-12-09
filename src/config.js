import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const VERSION = "2.3.0";
export const MODEL_DISPLAY_NAME = "MimiAI Graphite 2.3";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const SRC_DIR = __dirname;
export const ROOT_DIR = path.resolve(__dirname, "..");
export const IDENTITY_PATH = path.join(SRC_DIR, "identity.md");

export const STATE_DIR = path.join(os.homedir(), ".mimicode");
fs.mkdirSync(STATE_DIR, { recursive: true });
export const CONFIG_PATH = path.join(STATE_DIR, "config.json");

export const THEMES = {
  white: { accent: "\x1b[1;97m", dim: "\x1b[90m", ok: "\x1b[32m", err: "\x1b[91m", bgBox: "\x1b[48;5;234m" },
  cyan: { accent: "\x1b[1;96m", dim: "\x1b[90m", ok: "\x1b[32m", err: "\x1b[91m", bgBox: "\x1b[48;5;234m" },
  green: { accent: "\x1b[1;92m", dim: "\x1b[90m", ok: "\x1b[92m", err: "\x1b[91m", bgBox: "\x1b[48;5;234m" },
  amber: { accent: "\x1b[1;93m", dim: "\x1b[90m", ok: "\x1b[32m", err: "\x1b[91m", bgBox: "\x1b[48;5;234m" },
  minimal: { accent: "\x1b[37m", dim: "\x1b[90m", ok: "\x1b[37m", err: "\x1b[91m", bgBox: "\x1b[48;5;233m" },
};

export function defaultConfig() {
  return {
    modelDisplayName: MODEL_DISPLAY_NAME,
    runtimeUrl: "http://127.0.0.1:11434",
    runtimeModel: "mimiai-graphite-2.3",
    permissionMode: "FULL_PERMISSION", // FULL_PERMISSION | ASK_MODE
    theme: "white",
    promptSymbol: "mimi > ",
    showPlan: true,
    showTiming: true,
    showToolLogs: true,
    temperature: 0.2,
    maxIterations: 10,
    maxFileRawTokens: 5000,
    maxContextTokens: 5000,
    maxReadLines: 350,
    commandTimeoutSec: 30,
    workspacePath: process.cwd(),
  };
}

export function loadConfig() {
  const cfg = defaultConfig();
  if (fs.existsSync(CONFIG_PATH)) {
    try {
      const raw = JSON.parse(fs.readFileSync(CONFIG_PATH, "utf-8"));
      for (const k of Object.keys(cfg)) {
        if (raw[k] !== undefined && raw[k] !== null) {
          cfg[k] = raw[k];
        }
      }
    } catch {}
  }
  if (process.env.MIMICODE_RUNTIME_URL) cfg.runtimeUrl = process.env.MIMICODE_RUNTIME_URL.trim();
  if (process.env.MIMICODE_RUNTIME_MODEL) cfg.runtimeModel = process.env.MIMICODE_RUNTIME_MODEL.trim();
  cfg.modelDisplayName = MODEL_DISPLAY_NAME;
  return cfg;
}

export function saveConfig(cfg) {
  fs.mkdirSync(STATE_DIR, { recursive: true });
  const toSave = { ...cfg };
  delete toSave.workspacePath;
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(toSave, null, 2), "utf-8");
  return cfg;
}
