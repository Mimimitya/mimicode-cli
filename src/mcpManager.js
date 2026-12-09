import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import readline from "node:readline";
import { STATE_DIR, VERSION } from "./config.js";

const MCP_PATH = path.join(STATE_DIR, "mcp_servers.json");

export class MCPManager {
  constructor(filePath = MCP_PATH) {
    this.filePath = filePath;
    this.servers = new Map();
    this._load();
  }

  _load() {
    if (!fs.existsSync(this.filePath)) return;
    try {
      const raw = JSON.parse(fs.readFileSync(this.filePath, "utf-8"));
      for (const s of raw.servers || []) {
        if (s.name) this.servers.set(s.name, s);
      }
    } catch {
      this.servers.clear();
    }
  }

  _save() {
    fs.mkdirSync(path.dirname(this.filePath), { recursive: true });
    fs.writeFileSync(
      this.filePath,
      JSON.stringify({ servers: [...this.servers.values()] }, null, 2),
      "utf-8"
    );
  }

  static slugify(name) {
    return String(name || "mcp").trim().toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|[-_]+$/g, "") || "mcp";
  }

  async registerServer({ name, transport = "stdio", url = "", command = "", args = [], headers = {}, description = "" }) {
    const slug = MCPManager.slugify(name);
    const spec = {
      name: slug,
      transport: transport === "http" ? "http" : "stdio",
      url: String(url || "").trim(),
      command: String(command || "").trim(),
      args: Array.isArray(args) ? args.map(String) : [],
      headers: headers && typeof headers === "object" ? headers : {},
      description: String(description || "").trim(),
      tools: [],
      created_at: Date.now() / 1000,
    };
    const discovery = await (spec.transport === "http"
      ? this._httpRpc(spec, "tools/list", {})
      : this._stdioRpc(spec, "tools/list", {}));
    if (discovery.ok && Array.isArray(discovery.tools)) {
      spec.tools = discovery.tools;
    }
    this.servers.set(slug, spec);
    this._save();
    return { ok: true, server: spec, discovery };
  }

  deleteServer(name) {
    const slug = MCPManager.slugify(name);
    if (!this.servers.has(slug)) return false;
    this.servers.delete(slug);
    this._save();
    return true;
  }

  listServers() {
    return [...this.servers.values()]
      .sort((a, b) => (b.created_at || 0) - (a.created_at || 0))
      .map((s) => ({ ...s, ping: `$${s.name}` }));
  }

  resolveMentions(message) {
    const found = new Set([...String(message || "").matchAll(/\$([a-zA-Z0-9_-]+)/g)].map((m) => m[1].toLowerCase()));
    return [...found].map((k) => this.servers.get(k)).filter(Boolean);
  }

  async callTool(serverName, toolName, args = {}) {
    const spec = this.servers.get(MCPManager.slugify(serverName));
    if (!spec) return { ok: false, error: `MCP-сервер '${serverName}' не зарегистрирован` };
    const params = { name: toolName, arguments: args || {} };
    return spec.transport === "http" ? this._httpRpc(spec, "tools/call", params) : this._stdioRpc(spec, "tools/call", params);
  }

  _parseHttpBody(text, ctype) {
    if (ctype.includes("text/event-stream") || /^\s*(event:|data:)/.test(text)) {
      let last = null;
      for (const raw of text.split(/\r?\n/)) {
        const ln = raw.trim();
        if (ln.startsWith("data:")) {
          const payload = ln.slice(5).trim();
          if (payload && payload !== "[DONE]") {
            try {
              const obj = JSON.parse(payload);
              if (obj && typeof obj === "object") last = obj;
            } catch {}
          }
        }
      }
      return last;
    }
    try {
      return JSON.parse(text);
    } catch {
      return null;
    }
  }

  async _httpRpc(spec, method, params) {
    if (!spec.url) return { ok: false, error: "Не указан URL MCP-сервера" };
    const headers = {
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      ...(spec.headers || {}),
    };
    try {
      try {
        const initResp = await fetch(spec.url, {
          method: "POST",
          headers,
          body: JSON.stringify({
            jsonrpc: "2.0",
            id: 1,
            method: "initialize",
            params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "MimiCode", version: VERSION } },
          }),
        });
        const sid = initResp.headers.get("mcp-session-id");
        if (sid) {
          headers["Mcp-Session-Id"] = sid;
          await fetch(spec.url, {
            method: "POST",
            headers,
            body: JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized", params: {} }),
          });
        }
      } catch {}

      const resp = await fetch(spec.url, {
        method: "POST",
        headers,
        body: JSON.stringify({ jsonrpc: "2.0", id: 2, method, params }),
      });
      if (!resp.ok) return { ok: false, error: `HTTP MCP ${resp.status}` };
      const bodyText = await resp.text();
      const data = this._parseHttpBody(bodyText, (resp.headers.get("content-type") || "").toLowerCase());
      if (!data) return { ok: false, error: `Некорректный ответ HTTP MCP: ${bodyText.slice(0, 200)}` };
      if (data.error) return { ok: false, error: JSON.stringify(data.error) };
      const res = data.result ?? data;
      if (method === "tools/list") return { ok: true, tools: Array.isArray(res?.tools) ? res.tools : [] };
      if (res && res.isError) {
        const errs = (res.content || []).filter((c) => c?.text).map((c) => c.text);
        return { ok: false, error: errs.join(" ") || JSON.stringify(res), result: res };
      }
      return { ok: true, result: res };
    } catch (err) {
      return { ok: false, error: `HTTP MCP ошибка: ${err.message}` };
    }
  }

  _stdioRpc(spec, method, params) {
    if (!spec.command) return Promise.resolve({ ok: false, error: "Не указана команда stdio MCP" });
    return new Promise((resolve) => {
      let settled = false;
      const done = (val) => {
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          try {
            child.kill();
          } catch {}
          resolve(val);
        }
      };

      const child = spawn(spec.command, spec.args || [], { stdio: ["pipe", "pipe", "pipe"] });
      const timer = setTimeout(() => done({ ok: false, error: "Таймаут ответа от stdio MCP-сервера" }), 45000);

      child.on("error", (err) => done({ ok: false, error: `stdio MCP ошибка: ${err.message}` }));

      const rl = readline.createInterface({ input: child.stdout });
      let initialized = false;

      rl.on("line", (line) => {
        const ln = line.trim();
        if (!ln.startsWith("{")) return;
        let msg;
        try {
          msg = JSON.parse(ln);
        } catch {
          return;
        }
        if (msg.id === 1 && !initialized) {
          initialized = true;
          child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized", params: {} }) + "\n");
          child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: 2, method, params }) + "\n");
        } else if (msg.id === 2) {
          if (msg.error) return done({ ok: false, error: JSON.stringify(msg.error) });
          const res = msg.result ?? {};
          if (method === "tools/list") return done({ ok: true, tools: Array.isArray(res.tools) ? res.tools : [] });
          if (res.isError) {
            const errs = (res.content || []).filter((c) => c?.text).map((c) => c.text);
            return done({ ok: false, error: errs.join(" ") || JSON.stringify(res), result: res });
          }
          return done({ ok: true, result: res });
        }
      });

      child.stdin.write(
        JSON.stringify({
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "MimiCode", version: VERSION } },
        }) + "\n"
      );
    });
  }
}
