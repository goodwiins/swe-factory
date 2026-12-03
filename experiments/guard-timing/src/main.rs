use serde_json::Value;
use std::env;
use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};

fn ordinary_comment(raw: &[u8]) -> bool {
    let Ok(event) = serde_json::from_slice::<Value>(raw) else {
        return false;
    };
    if event.get("tool_name").and_then(Value::as_str) != Some("mcp__claude_ai_Linear__save_comment") {
        return false;
    }
    let Some(body) = event.pointer("/tool_input/body").and_then(Value::as_str) else {
        return false;
    };
    // A leading ASCII letter survives the Python guard's markup stripping. Restrict
    // the whole string to ASCII so Unicode normalization is always Python's job.
    body.is_ascii() && body.as_bytes().first().is_some_and(|b| {
        b.is_ascii_alphabetic() && !b.eq_ignore_ascii_case(&b'o')
    })
}

fn main() -> io::Result<()> {
    let mut raw = Vec::new();
    io::stdin().read_to_end(&mut raw)?;
    if ordinary_comment(&raw) {
        return Ok(());
    }
    let root = env::var_os("CLAUDE_PLUGIN_ROOT")
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "missing CLAUDE_PLUGIN_ROOT"))?;
    let script = PathBuf::from(root).join("payload/factory/bin/linear-guard");
    let mut python = Command::new("/usr/bin/python3")
        .arg("-I").arg(script).stdin(Stdio::piped()).spawn()?;
    python.stdin.take().expect("piped stdin").write_all(&raw)?;
    std::process::exit(python.wait()?.code().unwrap_or(1));
}
