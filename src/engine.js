import { MODEL_DISPLAY_NAME } from "./config.js";
import { nativeEstimateTokens } from "./nativeBridge.js";

export class GraphiteEngine {
  async _discoverModels(cfg) {
    const base = cfg.runtimeUrl.replace(/\/+$/, "");
    try {
      const ctrl = new AbortController();
      const t = setTimeout(() => ctrl.abort(), 3000);
      const resp = await fetch(`${base}/api/tags`, { signal: ctrl.signal });
      clearTimeout(t);
      if (!resp.ok) return { online: false, names: [], error: `HTTP ${resp.status}` };
      const data = await resp.json();
      const names = (data.models || []).map((m) => String(m.name || "")).filter(Boolean);
      return { online: true, names, error: null };
    } catch (err) {
      return { online: false, names: [], error: String(err.message || err) };
    }
  }

  async _resolveTag(cfg) {
    const { online, names } = await this._discoverModels(cfg);
    if (!online) {
      return { tag: null, error: `Локальный рантайм ${MODEL_DISPLAY_NAME} недоступен (${cfg.runtimeUrl}).` };
    }
    if (!names.length) {
      return { tag: null, error: `Веса модели ${MODEL_DISPLAY_NAME} не найдены в локальном рантайме.` };
    }
    const pref = (cfg.runtimeModel || "").trim();
    const match = names.find((n) => n === pref || n.startsWith(`${pref}:`));
    return { tag: match || names[0], error: null };
  }

  async checkHealth(cfg) {
    const { online, names, error } = await this._discoverModels(cfg);
    const ready = online && names.length > 0;
    return {
      online,
      ready,
      modelName: MODEL_DISPLAY_NAME,
      runtimeUrl: cfg.runtimeUrl.replace(/\/+$/, ""),
      error: ready ? null : error || `Модель ${MODEL_DISPLAY_NAME} не установлена`,
    };
  }

  async *streamChat(cfg, messages) {
    const { tag, error } = await this._resolveTag(cfg);
    if (error || !tag) {
      yield { done: true, error: error || `Ошибка запуска ${MODEL_DISPLAY_NAME}` };
      return;
    }

    const base = cfg.runtimeUrl.replace(/\/+$/, "");
    let resp;
    try {
      resp = await fetch(`${base}/api/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model: tag,
          stream: true,
          options: { temperature: Number(cfg.temperature ?? 0.2) },
          messages,
        }),
      });
    } catch (err) {
      yield { done: true, error: `Ошибка соединения с ${MODEL_DISPLAY_NAME}: ${err.message}` };
      return;
    }

    if (!resp.ok || !resp.body) {
      const txt = await resp.text().catch(() => "");
      yield { done: true, error: `Ошибка рантайма ${MODEL_DISPLAY_NAME} (HTTP ${resp.status}): ${txt.slice(0, 200)}` };
      return;
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let lineBuf = "";
    let pending = "";
    let inThink = false;
    let outAcc = "";
    let inToks = 0;
    let outToks = 0;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      lineBuf += decoder.decode(value, { stream: true });
      const lines = lineBuf.split("\n");
      lineBuf = lines.pop() || "";

      for (const raw of lines) {
        const ln = raw.trim();
        if (!ln) continue;
        let data;
        try {
          data = JSON.parse(ln);
        } catch {
          continue;
        }
        const delta = data?.message?.content || "";
        if (delta) {
          pending += delta;
          while (pending.length) {
            if (inThink) {
              const endIdx = pending.indexOf("</think>");
              if (endIdx !== -1) {
                pending = pending.slice(endIdx + 8);
                inThink = false;
              } else {
                if (pending.length > 16) pending = pending.slice(-16);
                break;
              }
            } else {
              const startIdx = pending.indexOf("<think>");
              if (startIdx !== -1) {
                const before = pending.slice(0, startIdx);
                if (before) {
                  outAcc += before;
                  yield { delta: before, done: false };
                }
                pending = pending.slice(startIdx + 7);
                inThink = true;
              } else {
                const safe = Math.max(0, pending.length - 8);
                if (safe > 0) {
                  const emit = pending.slice(0, safe);
                  pending = pending.slice(safe);
                  outAcc += emit;
                  yield { delta: emit, done: false };
                }
                break;
              }
            }
          }
        }
        if (data.done) {
          inToks = Number(data.prompt_eval_count || 0);
          outToks = Number(data.eval_count || 0);
        }
      }
    }

    if (pending && !inThink) {
      outAcc += pending;
      yield { delta: pending, done: false };
    }

    yield {
      done: true,
      inputTokens: inToks || nativeEstimateTokens(messages.map((m) => m.content).join("\n")),
      outputTokens: outToks || nativeEstimateTokens(outAcc),
    };
  }

  async _oneshot(cfg, systemPrompt, userPrompt, numPredict = 600) {
    const { tag, error } = await this._resolveTag(cfg);
    if (error || !tag) return { ok: false, text: "" };
    const base = cfg.runtimeUrl.replace(/\/+$/, "");
    try {
      const resp = await fetch(`${base}/api/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model: tag,
          stream: false,
          options: { temperature: 0.1, num_predict: numPredict },
          messages: [
            { role: "system", content: systemPrompt },
            { role: "user", content: userPrompt },
          ],
        }),
      });
      if (!resp.ok) return { ok: false, text: "" };
      const data = await resp.json();
      const raw = String(data?.message?.content || "").replace(/<think>[\s\S]*?<\/think>/g, "").trim();
      return { ok: true, text: raw };
    } catch {
      return { ok: false, text: "" };
    }
  }

  async indexLargeFile(cfg, relPath, content) {
    const lines = content.split(/\r?\n/);
    const numbered = lines.map((l, i) => `${i + 1}: ${l}`).join("\n").slice(0, 48000);
    const r = await this._oneshot(
      cfg,
      `Ты — индексатор кода ${MODEL_DISPLAY_NAME}. Верни карту файла в формате [start-end] Описание без кода.`,
      `Файл: ${relPath} (${lines.length} строк)\n\n${numbered}`,
      600
    );
    if (r.ok && r.text) return r.text;
    const step = Math.max(50, Math.floor(lines.length / 8) || 1);
    const chunks = [];
    for (let s = 1; s <= lines.length; s += step) {
      chunks.push(`[${s}-${Math.min(lines.length, s + step - 1)}] Блок ${relPath}`);
    }
    return chunks.join("\n");
  }

  async describeFile(cfg, relPath, content) {
    const r = await this._oneshot(
      cfg,
      "Опиши этот файл ровно в 1 короткое предложение на русском для оглавления проекта. Без кода.",
      `Файл: ${relPath}\n\n${content.slice(0, 8000)}`,
      120
    );
    if (r.ok && r.text) return r.text.split("\n")[0].trim().slice(0, 220);
    return `Файл проекта (${content.split(/\r?\n/).length} строк).`;
  }

  async compressContext(cfg, history, decisions) {
    if (history.length <= 2) return { decisions, history };
    const older = history.slice(0, -2);
    const recent = history.slice(-2);
    const r = await this._oneshot(
      cfg,
      `Ты — модуль сжатия памяти ${MODEL_DISPLAY_NAME}. Схлопни историю в 3-4 тезиса. Верни строго JSON-массив строк.`,
      `Решения: ${JSON.stringify(decisions)}\nИстория: ${JSON.stringify(older)}`,
      400
    );
    if (r.ok && r.text) {
      try {
        const m = r.text.match(/\[[\s\S]*\]/);
        const parsed = JSON.parse(m ? m[0] : r.text);
        if (Array.isArray(parsed) && parsed.length) {
          return { decisions: parsed.map(String).slice(0, 8), history: recent };
        }
      } catch {}
    }
    return { decisions: [...decisions, ...older.slice(-3)].slice(-6), history: recent };
  }
}
