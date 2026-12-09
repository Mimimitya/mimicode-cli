import fs from "node:fs";
import { IDENTITY_PATH, MODEL_DISPLAY_NAME } from "./config.js";
import { nativePreflight } from "./nativeBridge.js";
import { StreamingProtocolParser, generateNonce } from "./streamParser.js";
import { customWebSearch, fetchUrlSmart } from "./webSearch.js";

function formatPreflight(snap) {
  const scripts = Object.entries(snap.package_scripts || {}).map(([k, v]) => `${k}: ${v}`).join(", ") || "нет";
  return [
    "[PREFLIGHT SNAPSHOT]",
    `OS: ${snap.os}`,
    `Shell: ${snap.shell}`,
    `Node: ${snap.node || process.version}`,
    `Rust: ${snap.rust || "нет"}`,
    `Package Manager: ${snap.package_manager}`,
    `Workspace: ${snap.workspace_root}`,
    `package.json scripts: ${scripts}`,
  ].join("\n");
}

export class AgentOrchestrator {
  constructor({ engine, contextStore, tools, skills, mcp }) {
    this.engine = engine;
    this.contextStore = contextStore;
    this.tools = tools;
    this.skills = skills;
    this.mcp = mcp;
  }

  _buildSystemPrompt(cfg, nonce, userMessage, planMode) {
    const identity = fs
      .readFileSync(IDENTITY_PATH, "utf-8")
      .replaceAll("[CURRENT_NONCE]", nonce)
      .replaceAll("[PERMISSION_MODE]", cfg.permissionMode);

    const preflight = formatPreflight(nativePreflight(cfg.workspacePath));
    const ctxBlock = `[GLOBAL MEMORY: context.json]\n\`\`\`json\n${this.contextStore.getSerialized()}\n\`\`\``;
    const listing = this.tools.listFiles(cfg, ".", 50);
    const filesPreview =
      listing.ok && listing.files?.length
        ? listing.files.map((f) => `- ${f.path} (${f.size} B)`).join("\n")
        : "(папка проекта пуста)";

    const extras = [`[PROJECT FILES]\n${filesPreview}`];

    if (planMode) {
      extras.push("[MODE: /plan]\nСоставь пошаговый план внутри <plan>...</plan> и последовательно выполни все пункты.");
    }

    for (const sk of this.skills.resolveMentions(userMessage)) {
      extras.push(`[ACTIVE SKILL: $${sk.name}]\nОписание: ${sk.description}\nИнструкции:\n${sk.content}`);
    }

    const mentionedMcp = this.mcp.resolveMentions(userMessage);
    const servers = mentionedMcp.length ? mentionedMcp : [...this.mcp.servers.values()];
    if (servers.length) {
      const lines = [
        "[AVAILABLE MCP SERVERS]",
        "Используй реальные MCP-инструменты ниже, передавай все обязательные параметры (`*`) и проверяй ответ.",
      ];
      for (const srv of servers) {
        lines.push(`### Server \`$${srv.name}\` (${srv.transport}): ${srv.description || srv.url || srv.command}`);
        for (const t of srv.tools || []) {
          const props = t.inputSchema?.properties || {};
          const req = new Set(t.inputSchema?.required || []);
          const sig = Object.entries(props)
            .map(([k, v]) => {
              const tt = Array.isArray(v?.enum) ? v.enum.join("/") : v?.type || "any";
              return `${k}${req.has(k) ? "*" : ""}:${tt}`;
            })
            .join(", ");
          const desc = String(t.description || "").replace(/\s+/g, " ").slice(0, 140);
          lines.push(`  - \`${t.name}(${sig})\`: ${desc}`);
        }
      }
      extras.push(lines.join("\n"));
    }

    return [identity, preflight, ctxBlock, ...extras].join("\n\n---\n\n");
  }

  async *runStream(cfg, userMessage) {
    const t0 = performance.now();
    let clean = userMessage.trim();
    const planMode = clean.startsWith("/plan");
    if (planMode) {
      clean = clean.slice(5).trim() || "Составь план работы и выполни его по пунктам.";
    } else if (clean.startsWith("/skill")) {
      const arg = clean.slice(6).trim();
      clean = `Установи скилл автономно без ручных форм. Запрос: ${arg}. Прочитай ссылку через fetch_url или файл через read_file, затем вызови install_skill и сообщи имя $скилла.`;
    } else if (clean.startsWith("/mcp")) {
      const arg = clean.slice(4).trim();
      clean = `Установи и подключи MCP-сервер автономно. Запрос: ${arg}. Прочитай инструкцию через fetch_url/web_search, выполни установку через run_command если нужно, затем вызови install_mcp и сообщи имя $сервера и список инструментов.`;
    }

    const nonce = generateNonce();
    const systemPrompt = this._buildSystemPrompt(cfg, nonce, clean, planMode);
    const messages = [
      { role: "system", content: systemPrompt },
      { role: "user", content: clean },
    ];

    let finalComment = null;
    const allModified = [];
    const rejected = [];
    const failed = [];
    let finalAnswer = null;
    const maxIters = Math.max(1, Math.min(25, Number(cfg.maxIterations) || 10));

    for (let iter = 1; iter <= maxIters; iter++) {
      const parser = new StreamingProtocolParser(nonce);
      let fullText = "";
      const toolResults = [];
      let continueEditing = false;
      let sawFinal = false;
      let hadError = false;

      for await (const chunk of this.engine.streamChat(cfg, messages)) {
        if (chunk.error) {
          yield { event: "error", message: chunk.error };
          return;
        }
        if (chunk.delta) {
          fullText += chunk.delta;
          for (const ev of parser.feed(chunk.delta)) {
            if (ev.event === "command") {
              for await (const tev of this._handleCommand(cfg, ev.command, toolResults, allModified, rejected, failed)) {
                if (tev._finalMeta) {
                  sawFinal = true;
                  continueEditing = Boolean(tev.continueEditing);
                  finalComment = tev.comment || finalComment;
                  if (tev.answer) finalAnswer = tev.answer;
                } else if (tev._toolError) {
                  hadError = true;
                } else {
                  yield tev;
                }
              }
            } else {
              yield ev;
            }
          }
        }
      }

      for (const ev of parser.finalize()) {
        if (ev.event === "command") {
          for await (const tev of this._handleCommand(cfg, ev.command, toolResults, allModified, rejected, failed)) {
            if (tev._finalMeta) {
              sawFinal = true;
              continueEditing = Boolean(tev.continueEditing);
              finalComment = tev.comment || finalComment;
              if (tev.answer) finalAnswer = tev.answer;
            } else if (tev._toolError) {
              hadError = true;
            } else {
              yield tev;
            }
          }
        } else {
          yield ev;
        }
      }

      messages.push({ role: "assistant", content: fullText });
      if (hadError && iter < maxIters) {
        continueEditing = true;
        finalAnswer = null;
      }
      if ((!sawFinal && !toolResults.length) || (sawFinal && !continueEditing)) break;
      messages.push({ role: "user", content: toolResults.length ? toolResults.join("\n\n") : "[SYSTEM: Продолжай выполнение задачи.]" });
    }

    this.contextStore.appendTaskRecordZeroCost(clean, finalComment, allModified);
    await this.contextStore.maybeCompressBackground(cfg);

    let answer = finalAnswer;
    if (!answer) {
      if (allModified.length) answer = "Изменения записаны: " + allModified.map((m) => `\`${m.file}\``).join(", ") + ".";
      else if (rejected.length) answer = "Изменения отклонены: " + rejected.map((f) => `\`${f}\``).join(", ") + ".";
      else if (failed.length) answer = "Задача не завершена из-за ошибок:\n- " + failed.slice(-3).join("\n- ");
      else answer = "Работа завершена без изменений в файлах.";
    }

    yield {
      event: "final",
      model: MODEL_DISPLAY_NAME,
      answer,
      modified_files: allModified,
      elapsed_sec: Number(((performance.now() - t0) / 1000).toFixed(2)),
    };
  }

  async *_handleCommand(cfg, cmd, toolResults, modifiedFiles, rejectedFiles, failedTools) {
    const p = cmd.payload || {};
    if (cmd.type === "final") {
      yield { _finalMeta: true, continueEditing: p.continue_editing, comment: p.comment, answer: p.answer };
      return;
    }
    if (cmd.type === "list_files") {
      const sub = String(p.path || ".");
      yield { event: "tool_start", tool: "list_files", label: sub };
      const r = this.tools.listFiles(cfg, sub);
      yield { event: "tool_result", tool: "list_files", ok: r.ok, summary: r.ok ? `Файлов: ${r.files.length} (${r.engine})` : r.error };
      toolResults.push(`[TOOL RESULT: list_files ${sub}]\n` + ((r.files || []).map((f) => `- ${f.path} (${f.size} B)`).join("\n") || "(пусто)"));
      return;
    }
    if (cmd.type === "read_file") {
      const fp = String(p.file || "");
      yield { event: "tool_start", tool: "read_file", label: fp };
      const r = await this.tools.readFile(cfg, fp, p.lines);
      yield { event: "tool_result", tool: "read_file", ok: r.ok, summary: r.ok ? `${r.mode} (${r.total_lines} строк)` : r.error };
      toolResults.push(`[TOOL RESULT: read_file ${fp}]\n${r.ok ? r.content : r.error}`);
      return;
    }
    if (cmd.type === "search_code") {
      const q = String(p.query || "");
      yield { event: "tool_start", tool: "search_code", label: q };
      const r = this.tools.searchCode(cfg, q, p.glob || "");
      yield { event: "tool_result", tool: "search_code", ok: r.ok, summary: `Совпадений: ${r.count} (${r.engine})` };
      toolResults.push(`[TOOL RESULT: search_code '${q}']\n` + ((r.matches || []).join("\n") || "Ничего не найдено."));
      return;
    }
    if (cmd.type === "run_command") {
      const command = String(p.command || "");
      yield { event: "tool_start", tool: "run_command", label: command };
      const r = await this.tools.runCommand(cfg, command);
      yield { event: "tool_result", tool: "run_command", ok: r.ok, summary: `exit ${r.exit_code}` };
      toolResults.push(`[TOOL RESULT: run_command \`${command}\` (exit=${r.exit_code})]\n${r.output}`);
      return;
    }
    if (cmd.type === "add_change" || cmd.type === "create_file") {
      const fp = String(p.file || "");
      const expl = String(p.explanation || "Изменение файла");
      yield { event: "tool_start", tool: cmd.type, label: `${fp}: ${expl}` };
      const r =
        cmd.type === "add_change"
          ? await this.tools.applyOrQueueChange(cfg, fp, expl, cmd.place || "", cmd.replacement || "")
          : await this.tools.applyOrQueueCreate(cfg, fp, expl, cmd.content || "");
      if (!r.ok) {
        failedTools.push(`${cmd.type} ${fp}: ${r.error}`);
        yield { event: "tool_result", tool: cmd.type, ok: false, summary: r.error };
        yield { _toolError: true };
        toolResults.push(`[TOOL RESULT: ${cmd.type} ${fp}] ОШИБКА: ${r.error}`);
        return;
      }
      if (r.status === "pending_approval") {
        yield { event: "patch_pending", patch: r.patch };
        const decided = await this.tools.waitForPatchDecision(r.patchObj);
        if (decided.status === "approved") {
          modifiedFiles.push({ file: decided.file, summary: expl });
          yield { event: "patch_applied", file: decided.file };
          toolResults.push(`[TOOL RESULT: ${cmd.type} ${decided.file}] Подтверждено и записано.`);
        } else {
          rejectedFiles.push(decided.file);
          yield { event: "patch_rejected", file: decided.file };
          toolResults.push(`[TOOL RESULT: ${cmd.type} ${decided.file}] Отклонено пользователем.`);
        }
        return;
      }
      modifiedFiles.push({ file: r.file, summary: expl });
      yield { event: "patch_applied", file: r.file, bytes: r.bytes };
      toolResults.push(`[TOOL RESULT: ${cmd.type} ${r.file}] Записано (${r.bytes} байт).`);
      return;
    }
    if (cmd.type === "web_search") {
      const q = String(p.query || "");
      yield { event: "tool_start", tool: "web_search", label: q };
      const r = await customWebSearch(q, p.max_results || 5);
      yield { event: "tool_result", tool: "web_search", ok: !r.error, summary: `Результатов: ${r.count}` };
      toolResults.push(`[TOOL RESULT: web_search '${q}']\n` + (r.results.map((x) => `- ${x.title} (${x.url}): ${x.snippet}`).join("\n") || r.error || "Пусто"));
      return;
    }
    if (cmd.type === "fetch_url") {
      const u = String(p.url || "");
      yield { event: "tool_start", tool: "fetch_url", label: u };
      const r = await fetchUrlSmart(u);
      const ok = !r.error && Boolean(r.text);
      yield { event: "tool_result", tool: "fetch_url", ok, summary: ok ? `${r.text.length} симв.` : r.error };
      toolResults.push(`[TOOL RESULT: fetch_url '${r.url}']\n${ok ? r.text : r.error}`);
      return;
    }
    if (cmd.type === "install_skill") {
      const sourceUrl = String(p.source_url || "").trim();
      let content = String(p.content || "").trim();
      yield { event: "tool_start", tool: "install_skill", label: String(p.name || sourceUrl) };
      if (sourceUrl && !content) {
        const fetched = await fetchUrlSmart(sourceUrl, 24000);
        if (fetched.error || !fetched.text) {
          yield { event: "tool_result", tool: "install_skill", ok: false, summary: fetched.error || "Ошибка загрузки" };
          toolResults.push(`[TOOL RESULT: install_skill] ОШИБКА: ${fetched.error}`);
          return;
        }
        content = fetched.text;
      }
      const rec = this.skills.registerFromMarkdown(content, sourceUrl ? sourceUrl.split("/").pop() : "SKILL.md", p.name || null);
      yield { event: "tool_result", tool: "install_skill", ok: true, summary: `Установлен $${rec.name}` };
      toolResults.push(`[TOOL RESULT: install_skill] Установлен $${rec.name}: ${rec.description}`);
      return;
    }
    if (cmd.type === "install_mcp") {
      const name = String(p.name || "mcp").trim();
      const transport = String(p.transport || "stdio").trim().toLowerCase();
      yield { event: "tool_start", tool: "install_mcp", label: `$${name} (${transport})` };
      const r = await this.mcp.registerServer({
        name,
        transport,
        url: p.url || "",
        command: p.command || "",
        args: p.args || [],
        headers: p.headers || {},
        description: p.description || "",
      });
      const tnames = (r.server.tools || []).map((t) => t.name);
      yield { event: "tool_result", tool: "install_mcp", ok: true, summary: `$${r.server.name} · инструментов: ${tnames.length}` };
      toolResults.push(`[TOOL RESULT: install_mcp $${r.server.name}] Подключен (${transport}). Инструменты (${tnames.length}): ${tnames.join(", ")}`);
      return;
    }
    if (cmd.type === "mcp_call") {
      const srv = String(p.server || "");
      const tname = String(p.tool || "");
      yield { event: "tool_start", tool: "mcp_call", label: `$${srv}.${tname}` };
      const r = await this.mcp.callTool(srv, tname, p.arguments || {});
      const textOut = r.ok && Array.isArray(r.result?.content)
        ? r.result.content.filter((c) => c?.text).map((c) => c.text).join("\n").trim()
        : "";
      const preview = r.ok ? (textOut ? textOut.slice(0, 120).replace(/\n/g, " ") : `$${srv}.${tname}`) : String(r.error);
      yield { event: "tool_result", tool: "mcp_call", ok: r.ok, summary: preview };
      if (!r.ok) failedTools.push(`mcp_call ${srv}.${tname}: ${r.error}`);
      toolResults.push(`[TOOL RESULT: mcp_call ${srv}.${tname} (ok=${r.ok})]\n${(textOut || JSON.stringify(r)).slice(0, 4000)}`);
    }
  }
}
