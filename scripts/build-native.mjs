import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const nativeDir = path.resolve(__dirname, "..", "native-core");

if (!existsSync(path.join(nativeDir, "Cargo.toml"))) {
  process.exit(0);
}

const probe = spawnSync("cargo", ["--version"], { stdio: "ignore" });
if (probe.status !== 0) {
  // Cargo not installed on target machine: Node.js fallback engine will be used seamlessly.
  process.exit(0);
}

console.log("Building MimiCode native core (Rust + C++17)...");
const res = spawnSync("cargo", ["build", "--release"], {
  cwd: nativeDir,
  stdio: "inherit",
});
if (res.status !== 0) {
  console.warn("Native core build skipped (will use Node.js runtime fallback).");
}
process.exit(0);
