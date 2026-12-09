import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { ROOT_DIR } from "./config.js";

const BIN_NAME = process.platform === "win32" ? "mimicode-core.exe" : "mimicode-core";
const NATIVE_BIN = path.join(ROOT_DIR, "native-core", "target", "release", BIN_NAME);

export function hasNativeCore() {
  return fs.existsSync(NATIVE_BIN);
}

function runNative(args, stdinText = null) {
  if (!hasNativeCore()) return null;
  try {
    const res = spawnSync(NATIVE_BIN, args, {
      input: stdinText ?? undefined,
      encoding: "utf-8",
      maxBuffer: 16 * 1024 * 1024,
      timeout: 15000,
    });
    if (res.status !== 0 || !res.stdout) return null;
    return JSON.parse(res.stdout.trim());
  } catch {
    return null;
  }
}

export function nativeEstimateTokens(text) {
  if (!text) return 0;
  const r = runNative(["estimate-tokens"], text);
  if (r && r.ok && typeof r.tokens === "number") return r.tokens;
  return Math.max(1, Math.floor(text.length / 3.5));
}

export function nativeTolerantReplace(original, place, replacement) {
  const r = runNative(["patch"], JSON.stringify({ original, place, replacement }));
  if (r && typeof r.ok === "boolean") {
    return r;
  }
  // Pure JS fallback
  if (!place) return { ok: false, error: "Пустой блок <<<PLACE>>>", engine: "js-fallback" };
  if (original.includes(place)) {
    return { ok: true, updated: original.replace(place, replacement), engine: "js-fallback" };
  }
  const origLf = original.replace(/\r\n/g, "\n");
  const placeLf = place.replace(/\r\n/g, "\n");
  const replLf = replacement.replace(/\r\n/g, "\n");
  if (origLf.includes(placeLf)) {
    return { ok: true, updated: origLf.replace(placeLf, replLf), engine: "js-fallback" };
  }
  const origLines = origLf.split("\n");
  const placeTrimmed = placeLf.split("\n").map((l) => l.trim()).filter(Boolean);
  if (!placeTrimmed.length) return { ok: false, error: "Пустой блок <<<PLACE>>>", engine: "js-fallback" };
  const nonEmpty = [];
  origLines.forEach((l, i) => {
    const t = l.trim();
    if (t) nonEmpty.push([i, t]);
  });
  const plen = placeTrimmed.length;
  for (let i = 0; i + plen <= nonEmpty.length; i++) {
    let ok = true;
    for (let j = 0; j < plen; j++) {
      if (nonEmpty[i + j][1] !== placeTrimmed[j]) {
        ok = false;
        break;
      }
    }
    if (ok) {
      const startIdx = nonEmpty[i][0];
      const endIdx = nonEmpty[i + plen - 1][0];
      const merged = [...origLines.slice(0, startIdx), ...replLf.split("\n"), ...origLines.slice(endIdx + 1)];
      return { ok: true, updated: merged.join("\n"), engine: "js-fallback" };
    }
  }
  return { ok: false, error: "Фрагмент <<<PLACE>>> не найден в файле.", engine: "js-fallback" };
}

export function nativePreflight(workspacePath) {
  const r = runNative(["preflight", workspacePath]);
  if (r && r.ok) return r;
  const ws = path.resolve(workspacePath);
  let scripts = {};
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(ws, "package.json"), "utf-8"));
    if (pkg.scripts) scripts = pkg.scripts;
  } catch {}
  return {
    ok: true,
    engine: "node-fallback",
    os: `${os.platform()} (${os.arch()})`,
    shell: process.platform === "win32" ? "powershell" : process.env.SHELL || "sh",
    node: process.version,
    rust: null,
    package_manager: fs.existsSync(path.join(ws, "package.json")) ? "npm" : "unknown",
    workspace_root: ws,
    package_scripts: scripts,
    collected_ms: 1.0,
  };
}

export function nativeListFiles(workspacePath, subpath = ".", maxEntries = 120) {
  const r = runNative(["list-files", workspacePath, subpath, String(maxEntries)]);
  if (r && r.ok) return r;
  const SKIP = new Set([".git", "node_modules", "target", "dist", "build", ".next", "__pycache__", ".venv"]);
  const ws = path.resolve(workspacePath);
  const start = subpath === "." ? ws : path.resolve(ws, subpath);
  const files = [];
  function walk(dir) {
    if (files.length >= maxEntries || !fs.existsSync(dir)) return;
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      if (files.length >= maxEntries) break;
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) {
        if (!SKIP.has(ent.name)) walk(full);
      } else if (ent.isFile()) {
        const size = fs.statSync(full).size;
        files.push({ path: path.relative(ws, full).replace(/\\/g, "/"), size });
      }
    }
  }
  walk(start);
  return { ok: true, engine: "node-fallback", files, truncated: files.length >= maxEntries };
}

export function nativeSearchCode(workspacePath, query, glob = "", maxMatches = 60) {
  const r = runNative(["search", workspacePath, query, glob || "", String(maxMatches)]);
  if (r && r.ok) return r;
  const listing = nativeListFiles(workspacePath, ".", 400);
  const qLower = query.toLowerCase();
  const matches = [];
  const ws = path.resolve(workspacePath);
  for (const f of listing.files || []) {
    if (matches.length >= maxMatches) break;
    if (glob && glob.startsWith("*.") && !f.path.endsWith(glob.slice(1))) continue;
    if (f.size > 1_000_000) continue;
    try {
      const lines = fs.readFileSync(path.join(ws, f.path), "utf-8").split(/\r?\n/);
      for (let i = 0; i < lines.length; i++) {
        if (lines[i].toLowerCase().includes(qLower)) {
          matches.push(`${f.path}:${i + 1}: ${lines[i].trim().slice(0, 160)}`);
          if (matches.length >= maxMatches) break;
        }
      }
    } catch {}
  }
  return { ok: true, engine: "node-fallback", count: matches.length, matches };
}
