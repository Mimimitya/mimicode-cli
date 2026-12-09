import fs from "node:fs";
import path from "node:path";
import { STATE_DIR } from "./config.js";
import { nativeEstimateTokens } from "./nativeBridge.js";

const CONTEXT_PATH = path.join(STATE_DIR, "context.json");

export class ContextStore {
  constructor(engine, filePath = CONTEXT_PATH) {
    this.engine = engine;
    this.filePath = filePath;
    this.compressing = false;
    this.data = this._defaultData();
    this._load();
  }

  _defaultData() {
    return {
      project_map: {},
      decisions: [],
      history: [],
      last_compressed_at: null,
      updated_at: Date.now() / 1000,
    };
  }

  _load() {
    if (!fs.existsSync(this.filePath)) {
      this._save();
      return;
    }
    try {
      const raw = JSON.parse(fs.readFileSync(this.filePath, "utf-8"));
      this.data = {
        project_map: raw.project_map || {},
        decisions: raw.decisions || [],
        history: raw.history || [],
        last_compressed_at: raw.last_compressed_at || null,
        updated_at: raw.updated_at || Date.now() / 1000,
      };
    } catch {
      this.data = this._defaultData();
      this._save();
    }
  }

  _save() {
    fs.mkdirSync(path.dirname(this.filePath), { recursive: true });
    this.data.updated_at = Date.now() / 1000;
    fs.writeFileSync(this.filePath, JSON.stringify(this.data, null, 2), "utf-8");
  }

  getSerialized() {
    return JSON.stringify(this.data, null, 2);
  }

  tokenCount() {
    return nativeEstimateTokens(this.getSerialized());
  }

  getStateWithMeta() {
    return { ...this.data, estimated_tokens: this.tokenCount() };
  }

  updateFileDescription(relPath, desc) {
    this.data.project_map[relPath] = desc;
    this._save();
  }

  async indexFileAsync(cfg, relPath, content) {
    const desc = await this.engine.describeFile(cfg, relPath, content);
    this.updateFileDescription(relPath, desc);
    return desc;
  }

  appendTaskRecordZeroCost(userRequest, comment, modifiedFiles = []) {
    const reqShort = userRequest.trim().replace(/\s+/g, " ").slice(0, 180);
    const parts = [`Запрос: ${reqShort}.`];
    if (modifiedFiles.length) {
      parts.push("Изменения: " + modifiedFiles.map((m) => `${m.file}: ${m.summary || "обновлен"}`).join("; ") + ".");
    } else if (comment) {
      parts.push(`Итог: ${String(comment).trim().slice(0, 220)}.`);
    }
    this.data.history.push(parts.join(" "));
    this._save();
  }

  async maybeCompressBackground(cfg) {
    if (this.compressing || this.tokenCount() <= cfg.maxContextTokens) return false;
    this.compressing = true;
    try {
      const { decisions, history } = await this.engine.compressContext(cfg, [...this.data.history], [...this.data.decisions]);
      this.data.decisions = decisions;
      this.data.history = history;
      this.data.last_compressed_at = Date.now() / 1000;
      this._save();
      return true;
    } finally {
      this.compressing = false;
    }
  }

  clear() {
    this.data = this._defaultData();
    this._save();
  }
}
