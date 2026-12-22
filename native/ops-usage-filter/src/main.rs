use std::env;
use std::io::{self, BufRead, Write};
use std::process::ExitCode;

use serde_json::Value;

const MAX_LINE_BYTES: usize = 16 * 1024 * 1024;
const MAX_LINE_READ_BYTES: u64 = 16 * 1024 * 1024 + 3;

#[derive(Clone, Copy)]
enum Host {
    Claude,
    Codex,
}

impl Host {
    fn parse(value: &str) -> Result<Self, &'static str> {
        match value {
            "claude" => Ok(Self::Claude),
            "codex" => Ok(Self::Codex),
            _ => Err("usage: ops-usage-filter claude|codex"),
        }
    }
}

fn string_field<'a>(value: &'a Value, field: &str) -> Option<&'a str> {
    value.get(field).and_then(Value::as_str)
}

fn keep_claude(value: &Value) -> bool {
    matches!(string_field(value, "type"), Some("user" | "assistant"))
}

fn keep_codex(value: &Value) -> bool {
    if matches!(
        string_field(value, "type"),
        Some("session_meta" | "turn_context" | "token_usage_record")
    ) {
        return true;
    }
    let Some(payload) = value.get("payload") else {
        return false;
    };
    match string_field(payload, "type") {
        Some("token_count") => string_field(value, "type") == Some("event_msg"),
        Some("task_started" | "task_complete" | "user_message") => true,
        Some("message") => string_field(payload, "role") == Some("user"),
        _ => false,
    }
}

fn keep(host: Host, value: &Value) -> bool {
    match host {
        Host::Claude => keep_claude(value),
        Host::Codex => keep_codex(value),
    }
}

fn has_python_split_boundary(text: &str) -> bool {
    if text
        .as_bytes()
        .iter()
        .any(|byte| matches!(byte, b'\r' | 0x0B | 0x0C | 0x1C..=0x1E))
    {
        return true;
    }
    if text.is_ascii() {
        return false;
    }
    text.contains('\u{0085}') || text.contains('\u{2028}') || text.contains('\u{2029}')
}

fn filter_lines(input: impl BufRead, output: impl Write, host: Host) -> Result<(), &'static str> {
    let mut input = input;
    let mut output = io::BufWriter::new(output);
    let mut line = Vec::with_capacity(4096);
    loop {
        line.clear();
        let read = <&mut _ as std::io::Read>::take(&mut input, MAX_LINE_READ_BYTES)
            .read_until(b'\n', &mut line)
            .map_err(|_| "could not read transcript")?;
        if read == 0 {
            return output
                .flush()
                .map_err(|_| "could not write filtered transcript");
        }
        let without_newline = line.strip_suffix(b"\n").unwrap_or(&line);
        let text_bytes = without_newline
            .strip_suffix(b"\r")
            .unwrap_or(without_newline);
        if text_bytes.len() > MAX_LINE_BYTES {
            return Err("transcript line exceeds the size limit");
        }
        if text_bytes.is_empty() || text_bytes.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        let text = std::str::from_utf8(text_bytes).map_err(|_| "transcript is not UTF-8")?;
        if has_python_split_boundary(text) {
            return Err("transcript uses an unsupported line boundary");
        }
        let value: Value = serde_json::from_str(text).map_err(|_| "transcript line is not JSON")?;
        if !value.is_object() {
            return Err("transcript line is not a JSON object");
        }
        if keep(host, &value) {
            output
                .write_all(&line)
                .map_err(|_| "could not write filtered transcript")?;
        } else {
            output
                .write_all(b"{}\n")
                .map_err(|_| "could not write filtered transcript")?;
        }
    }
}

fn run(arguments: impl Iterator<Item = String>) -> Result<(), &'static str> {
    let mut arguments = arguments;
    let Some(host_arg) = arguments.next() else {
        return Err("usage: ops-usage-filter claude|codex");
    };
    if arguments.next().is_some() {
        return Err("usage: ops-usage-filter claude|codex");
    }
    let host = Host::parse(&host_arg)?;
    filter_lines(io::stdin().lock(), io::stdout().lock(), host)
}

fn main() -> ExitCode {
    match run(env::args().skip(1)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            let _ = writeln!(io::stderr().lock(), "ops-usage-filter: {message}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use std::io::Cursor;

    use super::{Host, filter_lines};

    fn filter(input: &[u8], host: Host) -> Result<Vec<u8>, &'static str> {
        let mut output = Vec::new();
        filter_lines(Cursor::new(input), &mut output, host)?;
        Ok(output)
    }

    #[test]
    fn preserves_codex_records_used_by_the_parser() {
        let input = concat!(
            "{\"type\":\"session_meta\"}\n",
            "{\"type\":\"event_msg\",\"payload\":{\"type\":\"token_count\"}}\n",
            "{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_started\"}}\n",
            "{\"type\":\"event_msg\",\"payload\":{\"type\":\"noise\"}}\n",
            "{\"payload\":{\"type\":\"message\",\"role\":\"user\"}}\n",
            "{\"payload\":{\"type\":\"message\",\"role\":\"assistant\"}}\n"
        );
        let actual = filter(input.as_bytes(), Host::Codex);
        let expected = concat!(
            "{\"type\":\"session_meta\"}\n",
            "{\"type\":\"event_msg\",\"payload\":{\"type\":\"token_count\"}}\n",
            "{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_started\"}}\n",
            "{}\n",
            "{\"payload\":{\"type\":\"message\",\"role\":\"user\"}}\n",
            "{}\n"
        )
        .as_bytes()
        .to_vec();
        assert_eq!(actual, Ok(expected));
    }

    #[test]
    fn preserves_only_claude_user_and_assistant_records() {
        let input = b"{\"type\":\"user\"}\r\n{\"type\":\"assistant\"}\n{\"type\":\"system\"}\n";
        let actual = filter(input, Host::Claude);
        let expected = b"{\"type\":\"user\"}\r\n{\"type\":\"assistant\"}\n{}\n".to_vec();
        assert_eq!(actual, Ok(expected));
    }

    #[test]
    fn rejects_records_that_could_change_python_line_boundaries() {
        let input = b"{\"type\":\"user\",\"message\":\"a\xC2\x85b\"}\n";
        assert!(filter(input, Host::Claude).is_err());
    }

    #[test]
    fn accepts_final_records_and_rejects_invalid_input() {
        assert_eq!(
            filter(b"{\"type\":\"user\"}", Host::Claude),
            Ok(b"{\"type\":\"user\"}".to_vec())
        );
        assert!(filter(b"[1]\n", Host::Claude).is_err());
        assert!(filter(b"{bad}\n", Host::Claude).is_err());
    }
}
