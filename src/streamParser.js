import crypto from "node:crypto";

export function generateNonce() {
  return `@@CMD_${crypto.randomBytes(3).toString("hex").toUpperCase()}@@`;
}

export class StreamingProtocolParser {
  constructor(nonce) {
    this.nonce = nonce;
    this.buffer = "";
    this.planText = "";
    this._planEmitted = 0;
    this._planClosed = false;
    this._parsedBlocks = 0;
  }

  feed(chunk) {
    this.buffer += chunk;
    const events = [];

    if (!this._planClosed) {
      const start = this.buffer.indexOf("<plan>");
      if (start !== -1) {
        const bodyStart = start + 6;
        const end = this.buffer.indexOf("</plan>", bodyStart);
        if (end !== -1) {
          const full = this.buffer.slice(bodyStart, end);
          const delta = full.slice(this._planEmitted);
          if (delta) events.push({ event: "plan_delta", text: delta });
          this.planText = full.trim();
          this._planEmitted = full.length;
          this._planClosed = true;
          events.push({ event: "plan_done", plan: this.planText });
        } else {
          const partial = this.buffer.slice(bodyStart);
          const safe = Math.max(0, partial.length - 7);
          if (safe > this._planEmitted) {
            events.push({ event: "plan_delta", text: partial.slice(this._planEmitted, safe) });
            this._planEmitted = safe;
          }
        }
      }
    }

    const parts = this.buffer.split(this.nonce);
    const completed = Math.max(0, parts.length - 2);
    while (this._parsedBlocks < completed) {
      const rawBlock = parts[this._parsedBlocks + 1];
      this._parsedBlocks++;
      const cmd = this._parseBlock(rawBlock);
      if (cmd) events.push({ event: "command", command: cmd });
    }
    return events;
  }

  finalize() {
    const events = [];
    if (!this._planClosed) {
      const start = this.buffer.indexOf("<plan>");
      if (start !== -1) {
        let body = this.buffer.slice(start + 6);
        const end = body.indexOf("</plan>");
        if (end !== -1) body = body.slice(0, end);
        this.planText = body.trim();
        this._planClosed = true;
        events.push({ event: "plan_done", plan: this.planText });
      }
    }

    const parts = this.buffer.split(this.nonce);
    const total = Math.max(0, parts.length - 1);
    while (this._parsedBlocks < total) {
      const rawBlock = parts[this._parsedBlocks + 1];
      this._parsedBlocks++;
      const cmd = this._parseBlock(rawBlock);
      if (cmd) events.push({ event: "command", command: cmd });
    }

    if (total === 0) {
      const cleaned = this.buffer.replace(/<plan>[\s\S]*?<\/plan>/g, "").trim();
      if (cleaned) {
        events.push({
          event: "command",
          command: {
            type: "final",
            payload: { type: "final", continue_editing: false, comment: "Ответ модели.", answer: cleaned, modified_files: [] },
          },
        });
      }
    }
    return events;
  }

  _parseBlock(rawBlock) {
    const text = rawBlock.trim();
    if (!text) return null;
    const lines = text.split(/\r?\n/);
    const jsonIdx = lines.findIndex((l) => l.trim().startsWith("{"));
    if (jsonIdx === -1) return null;
    const afterStart = lines.slice(jsonIdx).join("\n");
    const { obj, remainder } = this._extractJson(afterStart);
    if (!obj || typeof obj !== "object" || !obj.type) return null;

    const cmd = { type: String(obj.type).trim(), payload: obj, place: null, replacement: null, content: null };
    if (cmd.type === "add_change") {
      const m = remainder.match(/<<<PLACE>>>\r?\n?([\s\S]*?)\r?\n?<<<WITH>>>\r?\n?([\s\S]*?)(?:\r?\n?<<<END>>>|$)/);
      if (m) {
        cmd.place = m[1];
        cmd.replacement = m[2].replace(/\s+$/, "");
      }
    } else if (cmd.type === "create_file") {
      const m = remainder.match(/<<<CONTENT>>>\r?\n?([\s\S]*?)(?:\r?\n?<<<END>>>|$)/);
      if (m) {
        const rawC = m[1];
        const fence = rawC.trim().match(/^```[a-zA-Z0-9_-]*\r?\n([\s\S]*?)\r?\n```\s*$/);
        cmd.content = fence ? fence[1] : rawC;
      }
    }
    return cmd;
  }

  _extractJson(text) {
    // Find balanced JSON object from first '{'
    const start = text.indexOf("{");
    if (start === -1) return { obj: null, remainder: text };
    let depth = 0;
    let inStr = false;
    let esc = false;
    for (let i = start; i < text.length; i++) {
      const ch = text[i];
      if (inStr) {
        if (esc) esc = false;
        else if (ch === "\\") esc = true;
        else if (ch === '"') inStr = false;
      } else {
        if (ch === '"') inStr = true;
        else if (ch === "{") depth++;
        else if (ch === "}") {
          depth--;
          if (depth === 0) {
            const slice = text.slice(start, i + 1);
            try {
              return { obj: JSON.parse(slice), remainder: text.slice(i + 1) };
            } catch {
              break;
            }
          }
        }
      }
    }
    const firstLine = text.split(/\r?\n/)[0].trim();
    try {
      return { obj: JSON.parse(firstLine), remainder: text.split(/\r?\n/).slice(1).join("\n") };
    } catch {
      return { obj: null, remainder: text };
    }
  }
}
