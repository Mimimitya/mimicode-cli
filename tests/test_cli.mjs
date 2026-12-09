import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { MODEL_DISPLAY_NAME, ROOT_DIR } from "../src/config.js";
import {
  hasNativeCore,
  nativeEstimateTokens,
  nativeListFiles,
  nativePreflight,
  nativeSearchCode,
  nativeTolerantReplace,
} from "../src/nativeBridge.js";
import { SkillsManager } from "../src/skillsManager.js";
import { StreamingProtocolParser, generateNonce } from "../src/streamParser.js";
import { MIMIAI_BANNER, SLASH_COMMANDS } from "../src/tui.js";

// 1. Strict NDA scan across ALL Rust, C++, JS, MD, and installer files
function testNdaNoVendorLeaks() {
  const forbidden = ["qwen", "deepseek", "openai", "openrouter", "quartz", "sapphire", "diamond"];
  const files = [
    ...fs.readdirSync(path.join(ROOT_DIR, "src")).map((f) => path.join(ROOT_DIR, "src", f)),
    path.join(ROOT_DIR, "bin", "mimi.js"),
    path.join(ROOT_DIR, "native-core", "src", "main.rs"),
    path.join(ROOT_DIR, "native-core", "cpp", "patch_engine.cpp"),
    path.join(ROOT_DIR, "README.md"),
    path.join(ROOT_DIR, "install.sh"),
    path.join(ROOT_DIR, "install.ps1"),
    path.join(ROOT_DIR, "package.json"),
  ];
  for (const fp of files) {
    const content = fs.readFileSync(fp, "utf-8").toLowerCase();
    for (const word of forbidden) {
      assert.ok(!content.includes(word), `NDA leak '${word}' found in ${fp}`);
    }
  }
}

// 2. Rust + C++17 native core FFI tests
function testRustCppNativeCore() {
  assert.equal(MODEL_DISPLAY_NAME, "MimiAI Graphite 2.3");
  assert.equal(hasNativeCore(), true, "Expected compiled Rust+C++ mimicode-core binary");

  const toks = nativeEstimateTokens("Привет мир! function test() { return 42; }");
  assert.ok(toks > 5, `Unexpected token count: ${toks}`);

  const patchRes = nativeTolerantReplace(
    "export function hi() {\r\n  const x = 1;\r\n  return x;\r\n}\r\n",
    "const x = 1;\nreturn x;",
    "  const x = 2;\n  return x;"
  );
  assert.equal(patchRes.ok, true);
  assert.equal(patchRes.engine, "cpp-ffi");
  assert.ok(patchRes.updated.includes("const x = 2;"));

  const pre = nativePreflight(ROOT_DIR);
  assert.equal(pre.ok, true);
  assert.equal(pre.engine, "rust+cpp");

  const list = nativeListFiles(ROOT_DIR, ".", 50);
  assert.equal(list.ok, true);
  assert.equal(list.engine, "rust");
  assert.ok(list.files.some((f) => f.path.includes("package.json")));

  const search = nativeSearchCode(ROOT_DIR, "MimiAI Graphite 2.3", "*.js", 10);
  assert.equal(search.ok, true);
  assert.equal(search.engine, "rust");
  assert.ok(search.count >= 1);
}

// 3. Stream parser, Skills, and TUI banner/commands
function testParserSkillsAndTui() {
  const nonce = generateNonce();
  const parser = new StreamingProtocolParser(nonce);
  const raw = `<plan>\n1. Check\n</plan>\n${nonce}\n{"type":"list_files","path":"."}\n${nonce}\n{"type":"final","continue_editing":false,"answer":"Готово"}\n`;
  const evs = [...parser.feed(raw), ...parser.finalize()];
  const cmds = evs.filter((e) => e.event === "command").map((e) => e.command.type);
  assert.deepEqual(cmds, ["list_files", "final"]);

  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "mimi-test-"));
  const sm = new SkillsManager(tmp);
  const rec = sm.registerFromMarkdown("---\nname: demo\ndescription: Clean\n---\nBody", "SKILL.md");
  assert.equal(rec.name, "demo");
  assert.equal(sm.resolveMentions("Используй $demo").length, 1);

  assert.ok(MIMIAI_BANNER.join("\n").includes("███"));
  assert.ok(SLASH_COMMANDS.some(([t]) => t === "/permissions"));
}

testNdaNoVendorLeaks();
testRustCppNativeCore();
testParserSkillsAndTui();
console.log("ALL_POLYGLOT_TESTS_PASSED");
