import fs from "node:fs";
import path from "node:path";
import { STATE_DIR } from "./config.js";

const SKILLS_DIR = path.join(STATE_DIR, "skills");

export class SkillsManager {
  constructor(dir = SKILLS_DIR) {
    this.dir = dir;
    fs.mkdirSync(this.dir, { recursive: true });
    this.skills = new Map();
    this._loadAll();
  }

  _loadAll() {
    this.skills.clear();
    if (!fs.existsSync(this.dir)) return;
    for (const f of fs.readdirSync(this.dir)) {
      if (!f.endsWith(".json")) continue;
      try {
        const rec = JSON.parse(fs.readFileSync(path.join(this.dir, f), "utf-8"));
        if (rec.name) this.skills.set(rec.name, rec);
      } catch {}
    }
  }

  static slugify(name) {
    return (
      String(name || "")
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9_-]+/g, "-")
        .replace(/^[-_]+|[-_]+$/g, "") || `skill-${Math.floor(Date.now() / 1000)}`
    );
  }

  static parseSkillMarkdown(rawMd, fallbackName = "custom-skill") {
    const text = String(rawMd || "").trim();
    let name = fallbackName;
    let description = "";
    let body = text;
    const fm = text.match(/^---\s*\r?\n([\s\S]*?)\r?\n---\s*\r?\n?([\s\S]*)$/);
    if (fm) {
      const fmRaw = fm[1];
      body = fm[2].trim();
      const nm = fmRaw.match(/^name:\s*(.+)$/m);
      if (nm) name = nm[1].trim().replace(/^["']|["']$/g, "");
      const dm = fmRaw.match(/^description:\s*(?:>-?\s*\r?\n((?:\s+.+\r?\n?)+)|(.+))$/m);
      if (dm) {
        description = dm[1]
          ? dm[1].split(/\r?\n/).map((l) => l.trim()).join(" ")
          : dm[2].trim().replace(/^["']|["']$/g, "");
      }
    }
    if (!description) {
      for (const ln of body.split(/\r?\n/)) {
        const clean = ln.trim().replace(/^[#*\-\s]+/, "").trim();
        if (clean.length > 12) {
          description = clean.slice(0, 220);
          break;
        }
      }
      if (!description) description = `Скилл ${name}.`;
    }
    return { name: SkillsManager.slugify(name), description, body };
  }

  registerFromMarkdown(rawMd, filename = "SKILL.md", overrideName = null) {
    const stem = path.parse(filename).name;
    const fallback = stem.toLowerCase() !== "skill" ? stem : `skill-${Math.floor(Date.now() / 1000)}`;
    const parsed = SkillsManager.parseSkillMarkdown(rawMd, fallback);
    const finalName = overrideName ? SkillsManager.slugify(overrideName) : parsed.name;
    const rec = {
      name: finalName,
      description: parsed.description,
      content: parsed.body,
      source_filename: filename,
      created_at: Date.now() / 1000,
    };
    this.skills.set(finalName, rec);
    fs.writeFileSync(path.join(this.dir, `${finalName}.json`), JSON.stringify(rec, null, 2), "utf-8");
    return rec;
  }

  delete(name) {
    const slug = SkillsManager.slugify(name);
    if (!this.skills.has(slug)) return false;
    this.skills.delete(slug);
    const p = path.join(this.dir, `${slug}.json`);
    if (fs.existsSync(p)) fs.unlinkSync(p);
    return true;
  }

  listSkills() {
    return [...this.skills.values()]
      .sort((a, b) => (b.created_at || 0) - (a.created_at || 0))
      .map((s) => ({ name: s.name, ping: `$${s.name}`, description: s.description }));
  }

  resolveMentions(message) {
    const found = new Set([...String(message || "").matchAll(/\$([a-zA-Z0-9_-]+)/g)].map((m) => m[1].toLowerCase()));
    return [...found].map((k) => this.skills.get(k)).filter(Boolean);
  }
}
