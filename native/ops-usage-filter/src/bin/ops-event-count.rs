use std::env;
use std::io::{self, BufRead, Read, Write};
use std::process::ExitCode;

use serde_json::Value;

const MAX_LINE_BYTES: usize = 16 * 1024 * 1024;

fn event_timestamp(value: &Value) -> Result<Option<f64>, &'static str> {
    let Some(object) = value.as_object() else {
        return Ok(None);
    };
    let Some(stamp) = object.get("ts") else {
        return Ok(None);
    };
    let Some(number) = stamp.as_number() else {
        return Ok(None);
    };
    let Some(value) = number.as_f64() else {
        return Err("event timestamp cannot be represented as a float");
    };
    if !value.is_finite() {
        return Err("event timestamp is not finite");
    }
    Ok(Some(value))
}

fn count(input: impl BufRead, cutoff: f64) -> Result<usize, &'static str> {
    if !cutoff.is_finite() {
        return Err("cutoff must be finite");
    }
    let mut input = input;
    let mut line = Vec::with_capacity(4096);
    let mut removed = 0_usize;
    loop {
        line.clear();
        let mut limited = input.by_ref().take(
            (MAX_LINE_BYTES + 1)
                .try_into()
                .map_err(|_| "size overflow")?,
        );
        let read = limited
            .read_until(b'\n', &mut line)
            .map_err(|_| "could not read events")?;
        if read == 0 {
            return Ok(removed);
        }
        if line.len() > MAX_LINE_BYTES {
            return Err("event line exceeds the size limit");
        }
        let text = std::str::from_utf8(&line).map_err(|_| "event ledger is not UTF-8")?;
        let value = serde_json::from_str::<Value>(text)
            .map_err(|_| "event ledger needs Python JSON parsing")?;
        match event_timestamp(&value)? {
            Some(stamp) if stamp < cutoff => {
                removed = removed.checked_add(1).ok_or("event count overflow")?;
            }
            _ => {}
        }
    }
}

fn run(arguments: impl Iterator<Item = String>) -> Result<(), &'static str> {
    let mut arguments = arguments;
    let Some(raw_cutoff) = arguments.next() else {
        return Err("usage: ops-event-count CUTOFF");
    };
    if arguments.next().is_some() {
        return Err("usage: ops-event-count CUTOFF");
    }
    let cutoff = raw_cutoff.parse::<f64>().map_err(|_| "invalid cutoff")?;
    let removed = count(io::stdin().lock(), cutoff)?;
    writeln!(io::stdout().lock(), "{removed}").map_err(|_| "could not write event count")
}

fn main() -> ExitCode {
    match run(env::args().skip(1)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(message) => {
            let _ = writeln!(io::stderr().lock(), "ops-event-count: {message}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use std::io::Cursor;

    use super::count;

    #[test]
    fn counts_only_expired_numeric_timestamps() {
        let input = concat!(
            "{\"ts\":3}\n",
            "{\"ts\":3.5}\n",
            "{\"ts\":4}\n",
            "{\"ts\":true}\n",
            "{\"ts\":\"3\"}\n",
            "{}\n",
        );
        assert_eq!(count(Cursor::new(input), 4.0), Ok(2));
    }

    #[test]
    fn preserves_python_scan_fallbacks_for_unsafe_input() {
        assert!(count(Cursor::new(b"{\"ts\":1}\n\xff"), 2.0).is_err());
        assert!(count(Cursor::new(b"{\"ts\":1}\n"), f64::NAN).is_err());
        assert!(count(Cursor::new(b"not json\n"), 2.0).is_err());
    }
}
