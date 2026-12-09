import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {
  nativeEstimateTokens,
  nativeListFiles,
  nativeSearchCode,
  nativeTolerantReplace,
} from "./nativeBridge.js";

function simpleUnifiedDiff(rel, oldText, newText) {
  const a = oldText ? oldText.split(/\r?\n/) : [];
  const b = newText ? newText.split(/\r?\n/) : [];
  const out = [`--- a/${rel}`, `+++ b/${rel}`];
  const max = Math.max(a.length, b.length);
  let shown = 0;
  for (let i = 0; i < max && shown < 80; i++) {
    if (a[i] !== b[i]) {
      if (a[i] !== undefined) out.push(`- ${a[i]}`);
      if (b[i] !== undefined) out.push(`+ ${b[i]}`);
      shown++;
    }
  }
  return out.join("\n");
}

export class WorkspaceTools {
  constructor(engine, contextStore) {
    this.engine = engine;
    this.contextStore = contextStore;
    this.pendingPatches = new Map();
  }

  _resolvePath(cfg, relOrAbs) {
    const ws = path.resolve(cfg.workspacePath);
    const cleaned = String(relOrAbs || ".").trim().replace(/^[/\\]+/, "") || ".";
    const target = path.isAbsolute(relOrAbs || "") ? path.resolve(relOrAbs) : path.resolve(ws, cleaned);
    const rel = path.relative(ws, target);
    if (rel.startsWith("..") || path.isAbsolute(rel)) {
      throw new Error(`Доступ за пределы проекта запрещен: ${relOrAbs}`);
    }
    return { target, rel: rel.replace(/\\/g, "/") };
  }

  listFiles(cfg, subpath = ".", maxEntries = 120) {
    return nativeListFiles(cfg.workspacePath, subpath, maxEntries);
  }

  async readFile(cfg, filePath, lines = null) {
    let target, rel;
    try {
      ({ target, rel } = this._resolvePath(cfg, filePath));
      if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
        return { ok: false, error: `Файл не найден: ${filePath}` };
      }
    } catch (err) {
      return { ok: false, error: err.message };
    }
    const raw = fs.readFileSync(target, "utf-8");
    const allLines = raw.split(/\r?\n/);
    const total = allLines.length;

    if (Array.isArray(lines) && lines.length >= 2) {
      const start = Math.max(1, Number(lines[0]) || 1);
      let end = Math.min(total, Number(lines[1]) || total);
      if (end - start + 1 > cfg.maxReadLines) end = start + cfg.maxReadLines - 1;
      const content = allLines.slice(start - 1, end).map((l, i) => `${start + i}: ${l}`).join("\n");
      return { ok: true, mode: "range", file: rel, total_lines: total, content };
    }

    const toks = nativeEstimateTokens(raw);
    if (toks < cfg.maxFileRawTokens) {
      const content = allLines.map((l, i) => `${i + 1}: ${l}`).join("\n");
      return { ok: true, mode: "raw", file: rel, total_lines: total, content };
    }

    const map = await this.engine.indexLargeFile(cfg, rel, raw);
    return {
      ok: true,
      mode: "graphite_index",
      file: rel,
      total_lines: total,
      content: `[SYSTEM: FILE TOO LARGE (${toks} tokens). GRAPHITE 2.3 INDEX MAP FOR ${rel}]\n${map}`,
    };
  }

  searchCode(cfg, query, glob = "", maxMatches = 60) {
    return nativeSearchCode(cfg.workspacePath, query, glob, maxMatches);
  }

  runCommand(cfg, command) {
    return new Promise((resolve) => {
      const ws = path.resolve(cfg.workspacePath);
      const child = spawn(command, { cwd: ws, shell: true });
      let out = "";
      let timedOut = false;
      const timer = setTimeout(() => {
        timedOut = true;
        try {
          child.kill();
        } catch {}
      }, (cfg.commandTimeoutSec || 30) * 1000);

      child.stdout.on("data", (d) => (out += d.toString("utf-8")));
      child.stderr.on("data", (d) => (out += d.toString("utf-8")));
      child.on("close", (code) => {
        clearTimeout(timer);
        if (timedOut) {
          return resolve({ ok: false, exit_code: -1, output: `[TIMEOUT: ${cfg.commandTimeoutSec}s]` });
        }
        const lines = out.split(/\r?\n/);
        const truncated = lines.length > 60;
        const body = truncated
          ? [...lines.slice(0, 20), `... [обрезано ${lines.length - 60} строк] ...`, ...lines.slice(-40)].join("\n")
          : out;
        resolve({ ok: code === 0, exit_code: code ?? -1, truncated, output: body.trim() || "(пустой вывод)" });
      });
      child.on("error", (err) => {
        clearTimeout(timer);
        resolve({ ok: false, exit_code: -1, output: `Ошибка: ${err.message}` });
      });
    });
  }

  async applyOrQueueChange(cfg, filePath, explanation, place, replacement) {
    let target, rel;
    try {
      ({ target, rel } = this._resolvePath(cfg, filePath));
      if (!fs.existsSync(target)) return { ok: false, error: `Файл не найден: ${filePath}` };
    } catch (err) {
      return { ok: false, error: err.message };
    }
    const original = fs.readFileSync(target, "utf-8");
    const patched = nativeTolerantReplace(original, place, replacement);
    if (!patched.ok || typeof patched.updated !== "string") {
      return { ok: false, error: `${patched.error || "Ошибка патча"} (${rel})` };
    }
    const diff = simpleUnifiedDiff(rel, original, patched.updated);
    if (cfg.permissionMode === "ASK_MODE") {
      return this._queuePatch("add_change", rel, explanation, diff, { place, replacement });
    }
    fs.writeFileSync(target, patched.updated, "utf-8");
    return { ok: true, status: "applied", file: rel, bytes: fs.statSync(target).size, explanation, diff, engine: patched.engine };
  }

  async applyOrQueueCreate(cfg, filePath, explanation, content) {
    if (!content) return { ok: false, error: `Пустое содержимое для ${filePath}` };
    let target, rel;
    try {
      ({ target, rel } = this._resolvePath(cfg, filePath));
    } catch (err) {
      return { ok: false, error: err.message };
    }
    const existing = fs.existsSync(target) ? fs.readFileSync(target, "utf-8") : "";
    const diff = simpleUnifiedDiff(rel, existing, content);
    if (cfg.permissionMode === "ASK_MODE") {
      return this._queuePatch("create_file", rel, explanation, diff, { content });
    }
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, content, "utf-8");
    this.contextStore.indexFileAsync(cfg, rel, content).catch(() => {});
    return { ok: true, status: "applied", file: rel, bytes: fs.statSync(target).size, explanation, diff };
  }

  _queuePatch(action, file, explanation, diff, extra) {
    const patchId = `patch_${crypto.randomBytes(4).toString("hex")}`;
    let resolver;
    const promise = new Promise((r) => (resolver = r));
    const entry = { patch_id: patchId, action, file, explanation, diff, status: "pending", ...extra, _resolve: resolver, _promise: promise };
    this.pendingPatches.set(patchId, entry);
    return {
      ok: true,
      status: "pending_approval",
      patch: { patch_id: patchId, action, file, explanation, diff, status: "pending" },
      patchObj: entry,
    };
  }

  async waitForPatchDecision(patchObj) {
    await patchObj._promise;
    return patchObj;
  }

  resolvePatch(cfg, patchId, approve) {
    const patch = this.pendingPatches.get(patchId);
    if (!patch || patch.status !== "pending") return { ok: false, error: "Патч недоступен" };
    if (!approve) {
      patch.status = "rejected";
      patch._resolve(false);
      return { ok: true };
    }
    try {
      const { target, rel } = this._resolvePath(cfg, patch.file);
      if (patch.action === "add_change") {
        const orig = fs.readFileSync(target, "utf-8");
        const r = nativeTolerantReplace(orig, patch.place || "", patch.replacement || "");
        if (!r.ok) {
          patch.status = "rejected";
          patch.error = r.error;
          patch._resolve(false);
          return { ok: false, error: r.error };
        }
        fs.writeFileSync(target, r.updated, "utf-8");
      } else {
        fs.mkdirSync(path.dirname(target), { recursive: true });
        fs.writeFileSync(target, patch.content || "", "utf-8");
        this.contextStore.indexFileAsync(cfg, rel, patch.content || "").catch(() => {});
      }
      patch.status = "approved";
      patch._resolve(true);
      return { ok: true };
    } catch (err) {
      patch.status = "rejected";
      patch.error = err.message;
      patch._resolve(false);
      return { ok: false, error: err.message };
    }
  }
}
