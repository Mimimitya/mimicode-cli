use serde::{Deserialize, Serialize};
use std::env;
use std::ffi::{CStr, CString};
use std::fs;
use std::io::{self, Read};
use std::os::raw::c_char;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Instant;

extern "C" {
    fn cpp_estimate_tokens(text_ptr: *const c_char, len: usize) -> i64;
    fn cpp_tolerant_replace(
        original_ptr: *const c_char,
        place_ptr: *const c_char,
        replacement_ptr: *const c_char,
    ) -> *mut c_char;
    fn cpp_free_str(ptr: *mut c_char);
}

const SKIP_DIRS: &[&str] = &[
    ".git",
    "node_modules",
    "target",
    "dist",
    "build",
    ".next",
    "__pycache__",
    ".venv",
    "venv",
];

#[derive(Serialize)]
struct FileEntry {
    path: String,
    size: u64,
}

#[derive(Deserialize)]
struct PatchInput {
    original: String,
    place: String,
    replacement: String,
}

#[derive(Serialize)]
struct PatchOutput {
    ok: bool,
    updated: Option<String>,
    error: Option<String>,
    engine: &'static str,
}

fn estimate_tokens_ffi(text: &str) -> i64 {
    unsafe { cpp_estimate_tokens(text.as_ptr() as *const c_char, text.len()) }
}

fn tolerant_replace_ffi(original: &str, place: &str, replacement: &str) -> Result<String, String> {
    let c_orig = CString::new(original).map_err(|_| "NUL byte in original".to_string())?;
    let c_place = CString::new(place).map_err(|_| "NUL byte in place".to_string())?;
    let c_repl = CString::new(replacement).map_err(|_| "NUL byte in replacement".to_string())?;
    unsafe {
        let ptr = cpp_tolerant_replace(c_orig.as_ptr(), c_place.as_ptr(), c_repl.as_ptr());
        if ptr.is_null() {
            return Err("Фрагмент <<<PLACE>>> не найден в файле.".to_string());
        }
        let result = CStr::from_ptr(ptr).to_string_lossy().into_owned();
        cpp_free_str(ptr);
        Ok(result)
    }
}

fn walk_files(root: &Path, dir: &Path, out: &mut Vec<FileEntry>, max_entries: usize) {
    if out.len() >= max_entries {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut paths: Vec<PathBuf> = entries.filter_map(|e| e.ok().map(|x| x.path())).collect();
    paths.sort();

    for p in paths {
        if out.len() >= max_entries {
            break;
        }
        let Some(name) = p.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if p.is_dir() {
            if !SKIP_DIRS.contains(&name) {
                walk_files(root, &p, out, max_entries);
            }
        } else if p.is_file() {
            if let Ok(rel) = p.strip_prefix(root) {
                let size = fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
                out.push(FileEntry {
                    path: rel.to_string_lossy().replace('\\', "/"),
                    size,
                });
            }
        }
    }
}

fn glob_matches(filename: &str, glob: &str) -> bool {
    if glob.is_empty() || glob == "*" {
        return true;
    }
    if let Some(ext) = glob.strip_prefix("*.") {
        return filename.ends_with(&format!(".{}", ext));
    }
    filename.contains(glob)
}

fn search_files(
    root: &Path,
    dir: &Path,
    query_lower: &str,
    glob: &str,
    matches: &mut Vec<String>,
    max_matches: usize,
) {
    if matches.len() >= max_matches {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        if matches.len() >= max_matches {
            break;
        }
        let p = entry.path();
        let Some(name) = p.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if p.is_dir() {
            if !SKIP_DIRS.contains(&name) {
                search_files(root, &p, query_lower, glob, matches, max_matches);
            }
        } else if p.is_file() && glob_matches(name, glob) {
            if let Ok(meta) = fs::metadata(&p) {
                if meta.len() > 1_000_000 {
                    continue;
                }
            }
            if let Ok(content) = fs::read_to_string(&p) {
                let rel = p
                    .strip_prefix(root)
                    .map(|r| r.to_string_lossy().replace('\\', "/"))
                    .unwrap_or_else(|_| name.to_string());
                for (idx, line) in content.lines().enumerate() {
                    if line.to_lowercase().contains(query_lower) {
                        let snippet: String = line.trim().chars().take(160).collect();
                        matches.push(format!("{}:{}: {}", rel, idx + 1, snippet));
                        if matches.len() >= max_matches {
                            break;
                        }
                    }
                }
            }
        }
    }
}

fn probe_cmd(bin: &str, arg: &str) -> Option<String> {
    Command::new(bin)
        .arg(arg)
        .output()
        .ok()
        .and_then(|o| {
            let s = String::from_utf8_lossy(&o.stdout).trim().to_string();
            if s.is_empty() {
                None
            } else {
                s.lines().next().map(|l| l.to_string())
            }
        })
}

fn cmd_preflight(workspace: &str) {
    let t0 = Instant::now();
    let ws = PathBuf::from(workspace);
    let pkg_manager = if ws.join("pnpm-lock.yaml").exists() {
        "pnpm"
    } else if ws.join("yarn.lock").exists() {
        "yarn"
    } else if ws.join("bun.lockb").exists() || ws.join("bun.lock").exists() {
        "bun"
    } else if ws.join("package.json").exists() {
        "npm"
    } else if ws.join("Cargo.toml").exists() {
        "cargo"
    } else {
        "unknown"
    };

    let mut scripts = serde_json::Map::new();
    if let Ok(raw) = fs::read_to_string(ws.join("package.json")) {
        if let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) {
            if let Some(obj) = val.get("scripts").and_then(|s| s.as_object()) {
                for (k, v) in obj.iter().take(25) {
                    scripts.insert(k.clone(), v.clone());
                }
            }
        }
    }

    let out = serde_json::json!({
        "ok": true,
        "engine": "rust+cpp",
        "os": format!("{} ({})", env::consts::OS, env::consts::ARCH),
        "shell": if cfg!(windows) { "powershell" } else { "sh" },
        "node": probe_cmd("node", "-v"),
        "rust": probe_cmd("rustc", "--version"),
        "package_manager": pkg_manager,
        "workspace_root": ws.canonicalize().unwrap_or(ws).to_string_lossy(),
        "package_scripts": scripts,
        "collected_ms": (t0.elapsed().as_secs_f64() * 1000.0 * 10.0).round() / 10.0,
    });
    println!("{}", out);
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!("Usage: mimicode-core <preflight|list-files|search|estimate-tokens|patch>");
        std::process::exit(1);
    }

    match args[1].as_str() {
        "preflight" => {
            let ws = args.get(2).map(String::as_str).unwrap_or(".");
            cmd_preflight(ws);
        }
        "list-files" => {
            let ws = PathBuf::from(args.get(2).map(String::as_str).unwrap_or("."));
            let sub = args.get(3).map(String::as_str).unwrap_or(".");
            let max_entries: usize = args.get(4).and_then(|s| s.parse().ok()).unwrap_or(120);
            let target = if sub == "." || sub.is_empty() { ws.clone() } else { ws.join(sub) };
            let mut files = Vec::new();
            walk_files(&ws, &target, &mut files, max_entries);
            let out = serde_json::json!({
                "ok": true,
                "engine": "rust",
                "files": files,
                "truncated": files.len() >= max_entries,
            });
            println!("{}", out);
        }
        "search" => {
            let ws = PathBuf::from(args.get(2).map(String::as_str).unwrap_or("."));
            let query = args.get(3).map(String::as_str).unwrap_or("");
            let glob = args.get(4).map(String::as_str).unwrap_or("");
            let max_m: usize = args.get(5).and_then(|s| s.parse().ok()).unwrap_or(60);
            let mut matches = Vec::new();
            search_files(&ws, &ws, &query.to_lowercase(), glob, &mut matches, max_m);
            let out = serde_json::json!({
                "ok": true,
                "engine": "rust",
                "count": matches.len(),
                "matches": matches,
            });
            println!("{}", out);
        }
        "estimate-tokens" => {
            let mut buf = String::new();
            let _ = io::stdin().read_to_string(&mut buf);
            let tokens = estimate_tokens_ffi(&buf);
            println!("{}", serde_json::json!({ "ok": true, "engine": "cpp-ffi", "tokens": tokens }));
        }
        "patch" => {
            let mut buf = String::new();
            let _ = io::stdin().read_to_string(&mut buf);
            match serde_json::from_str::<PatchInput>(&buf) {
                Ok(inp) => match tolerant_replace_ffi(&inp.original, &inp.place, &inp.replacement) {
                    Ok(updated) => println!(
                        "{}",
                        serde_json::to_string(&PatchOutput {
                            ok: true,
                            updated: Some(updated),
                            error: None,
                            engine: "cpp-ffi",
                        })
                        .unwrap()
                    ),
                    Err(e) => println!(
                        "{}",
                        serde_json::to_string(&PatchOutput {
                            ok: false,
                            updated: None,
                            error: Some(e),
                            engine: "cpp-ffi",
                        })
                        .unwrap()
                    ),
                },
                Err(e) => println!(
                    "{}",
                    serde_json::to_string(&PatchOutput {
                        ok: false,
                        updated: None,
                        error: Some(format!("Invalid JSON: {}", e)),
                        engine: "cpp-ffi",
                    })
                    .unwrap()
                ),
            }
        }
        other => {
            eprintln!("Unknown subcommand: {}", other);
            std::process::exit(1);
        }
    }
}
