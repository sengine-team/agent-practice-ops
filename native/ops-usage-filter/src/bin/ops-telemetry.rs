use std::collections::{BTreeMap, HashMap, HashSet};
use std::env;
use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::process::ExitCode;

use serde_json::{Map, Value, json};

type Operations = HashMap<String, HashSet<String>>;
const LIMIT: usize = 1024;
const MAX: u64 = i64::MAX as u64;

#[derive(Default)]
struct Totals {
    elapsed: Vec<u64>,
    errors: u64,
    cpu: u64,
    rss: Option<u64>,
}

struct Sample {
    kind: String,
    operation: String,
    source: String,
    boot_id: String,
    start: u64,
    elapsed: u64,
    cpu: u64,
    rss: Option<u64>,
    failed: bool,
}

fn number(value: Option<&Value>) -> Option<u64> {
    value?.as_u64().filter(|n| *n <= MAX)
}
fn field<'a>(row: &'a Map<String, Value>, name: &str) -> Option<&'a str> {
    row.get(name)?.as_str()
}
fn hex(text: &str, length: usize) -> bool {
    text.len() == length
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}
fn invocation(value: Option<&Value>) -> bool {
    match value {
        Some(Value::String(text)) => hex(text, 16),
        Some(Value::Number(number)) => hex(&number.to_string(), 16),
        _ => false,
    }
}
fn boot(text: &str) -> bool {
    let lengths = [8, 4, 4, 4, 12];
    let parts: Vec<_> = text.split('-').collect();
    parts.len() == lengths.len()
        && parts
            .iter()
            .zip(lengths)
            .all(|(part, length)| hex(part, length))
}

fn config(line: &str) -> Result<(Operations, HashSet<String>), &'static str> {
    let value: Value = serde_json::from_str(line).map_err(|_| "invalid telemetry configuration")?;
    let object = value.as_object().ok_or("invalid telemetry configuration")?;
    let mut operations = Operations::new();
    for (kind, values) in object
        .get("operations")
        .and_then(Value::as_object)
        .ok_or("invalid telemetry configuration")?
    {
        let names = values.as_array().ok_or("invalid telemetry configuration")?;
        let mut allowed = HashSet::new();
        for name in names {
            if !allowed.insert(
                name.as_str()
                    .ok_or("invalid telemetry configuration")?
                    .to_owned(),
            ) {
                return Err("invalid telemetry configuration");
            }
        }
        operations.insert(kind.to_owned(), allowed);
    }
    let mut sources = HashSet::new();
    for source in object
        .get("sources")
        .and_then(Value::as_array)
        .ok_or("invalid telemetry configuration")?
    {
        if !sources.insert(
            source
                .as_str()
                .ok_or("invalid telemetry configuration")?
                .to_owned(),
        ) {
            return Err("invalid telemetry configuration");
        }
    }
    Ok((operations, sources))
}

fn row(
    row: &Map<String, Value>,
    operations: &Operations,
    sources: &HashSet<String>,
) -> Option<Sample> {
    if number(row.get("v"))? != 1 {
        return None;
    }
    let kind = field(row, "kind")?;
    let op = field(row, "op")?;
    if !operations.get(kind)?.contains(op) {
        return None;
    }
    let boot_id = field(row, "boot_id")?;
    let source = field(row, "source")?;
    let status = field(row, "status")?;
    if !boot(boot_id)
        || !sources.contains(source)
        || field(row, "division")? != "unknown"
        || !invocation(row.get("invocation"))
        || !matches!(status, "ok" | "error")
    {
        return None;
    }
    let exit = row.get("exit_code")?;
    if !exit.is_null() && number(Some(exit)).is_none_or(|value| value > 255) {
        return None;
    }
    let _start = number(row.get("start_ns"))?;
    let mono = number(row.get("start_mono_ns"))?;
    let elapsed = number(row.get("elapsed_ns"))?;
    let cpu = number(row.get("user_us"))?.checked_add(number(row.get("sys_us"))?)?;
    let rss = match row.get("peak_rss_kib")? {
        Value::Null => None,
        value => Some(number(Some(value))?),
    };
    Some(Sample {
        kind: kind.to_owned(),
        operation: op.to_owned(),
        source: source.to_owned(),
        boot_id: boot_id.to_owned(),
        start: mono,
        elapsed,
        cpu,
        rss,
        failed: status == "error",
    })
}

fn process_line(
    line: &str,
    operations: &Operations,
    sources: &HashSet<String>,
    totals: &mut BTreeMap<String, Totals>,
    edges: &mut HashMap<(String, String), Vec<(u64, i8)>>,
    rejected: &mut u64,
) -> Result<(), &'static str> {
    if line.is_empty() {
        return Ok(());
    }
    let value =
        serde_json::from_str::<Value>(line).map_err(|_| "frame requires Python JSON decoding")?;
    let Some(value) = value.as_object() else {
        *rejected += 1;
        return Ok(());
    };
    // Python decodes the integer token -0 as 0. Serde stores it as a float.
    if value
        .values()
        .any(|v| v.is_f64() && v.as_f64() == Some(0.0))
    {
        return Err("ambiguous zero requires Python JSON decoding");
    }
    let Some(sample) = row(value, operations, sources) else {
        *rejected += 1;
        return Ok(());
    };
    let group = totals
        .entry(format!(
            "{}/{}/{}",
            sample.kind, sample.operation, sample.source
        ))
        .or_default();
    group.elapsed.push(sample.elapsed);
    group.errors += u64::from(sample.failed);
    group.cpu = group
        .cpu
        .checked_add(sample.cpu)
        .ok_or("telemetry CPU count overflow")?;
    group.rss = match (group.rss, sample.rss) {
        (Some(a), Some(b)) => Some(a.max(b)),
        (None, b) => b,
        (a, None) => a,
    };
    if sample.elapsed != 0 {
        let end = sample
            .start
            .checked_add(sample.elapsed)
            .ok_or("telemetry time overflow")?;
        edges
            .entry((sample.kind, sample.boot_id))
            .or_default()
            .extend([(sample.start, 1), (end, -1)]);
    }
    Ok(())
}

fn read_frames(
    input: impl BufRead,
    operations: &Operations,
    sources: &HashSet<String>,
    totals: &mut BTreeMap<String, Totals>,
    edges: &mut HashMap<(String, String), Vec<(u64, i8)>>,
    rejected: &mut u64,
) -> Result<(), &'static str> {
    let mut input = input;
    let mut bytes = Vec::with_capacity(LIMIT);
    loop {
        bytes.clear();
        let read = input
            .by_ref()
            .take((LIMIT + 1) as u64)
            .read_until(b'\n', &mut bytes)
            .map_err(|_| "cannot read telemetry segment")?;
        if read == 0 {
            return Ok(());
        }
        if !bytes.ends_with(b"\n") {
            *rejected += 1;
            input
                .skip_until(b'\n')
                .map_err(|_| "cannot skip long frame")?;
            continue;
        }
        if bytes.len() > LIMIT {
            *rejected += 1;
            continue;
        }
        let text = std::str::from_utf8(&bytes[..bytes.len() - 1])
            .map_err(|_| "telemetry input is not UTF-8")?;
        process_line(text, operations, sources, totals, edges, rejected)?;
    }
}

fn read_segments(
    paths: &[String],
    operations: &Operations,
    sources: &HashSet<String>,
    totals: &mut BTreeMap<String, Totals>,
    edges: &mut HashMap<(String, String), Vec<(u64, i8)>>,
    rejected: &mut u64,
) -> Result<(), &'static str> {
    for path in paths {
        let file = fs::File::open(path).map_err(|_| "cannot read telemetry segment")?;
        read_frames(
            BufReader::new(file),
            operations,
            sources,
            totals,
            edges,
            rejected,
        )?;
    }
    Ok(())
}

fn overlap(edges: &mut [(u64, i8)]) -> u64 {
    edges.sort_unstable();
    let (mut now, mut high) = (0_i64, 0_i64);
    for (_, delta) in edges {
        now += i64::from(*delta);
        high = high.max(now);
    }
    high.try_into().unwrap_or(0)
}

fn report(config_line: &str, paths: &[String], input: impl BufRead) -> Result<Value, &'static str> {
    let (operations, sources) = config(config_line)?;
    let mut totals = BTreeMap::new();
    let mut edges = HashMap::new();
    let mut rejected = 0;
    if paths.is_empty() {
        read_frames(
            input,
            &operations,
            &sources,
            &mut totals,
            &mut edges,
            &mut rejected,
        )?;
    } else {
        read_segments(
            paths,
            &operations,
            &sources,
            &mut totals,
            &mut edges,
            &mut rejected,
        )?;
    }
    let mut groups = Map::new();
    let mut ranking = Vec::new();
    for (key, total) in &mut totals {
        total.elapsed.sort_unstable();
        let n = total.elapsed.len();
        groups.insert(
            key.to_owned(),
            json!({
                "count": n,
                "errors": total.errors,
                "p50_ns": total.elapsed[(n-1)/2],
                "p95_ns": total.elapsed[(n*95).div_ceil(100)-1],
                "cpu_us": total.cpu,
                "peak_rss_kib": total.rss,
            }),
        );
        ranking.push((total.cpu, key.to_owned()));
    }
    ranking.sort_unstable_by(|left, right| right.0.cmp(&left.0).then_with(|| left.1.cmp(&right.1)));
    let mut peaks = Map::new();
    for kind in operations.keys() {
        peaks.insert(
            kind.to_owned(),
            Value::from(
                edges
                    .iter_mut()
                    .filter(|((candidate, _), _)| candidate == kind)
                    .map(|(_, value)| overlap(value))
                    .max()
                    .unwrap_or(0),
            ),
        );
    }
    Ok(json!({
        "window": "entry-to-exit",
        "cpu": "self",
        "rejected": rejected,
        "groups": groups,
        "ranked_by_cpu": ranking.into_iter().map(|(_, key)| key).collect::<Vec<_>>(),
        "peak_overlap": peaks,
    }))
}

fn main() -> ExitCode {
    let mut first = String::new();
    if io::stdin().read_line(&mut first).is_err() || !first.ends_with('\n') {
        return ExitCode::FAILURE;
    }
    match report(
        first.trim_end_matches('\n'),
        &env::args().skip(1).collect::<Vec<_>>(),
        io::stdin().lock(),
    ) {
        Ok(value) => {
            let _ = writeln!(io::stdout().lock(), "{value}");
            ExitCode::SUCCESS
        }
        Err(message) => {
            let _ = writeln!(io::stderr().lock(), "{message}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::report;
    use std::io::Cursor;
    const CONFIG: &str = r#"{"operations":{"cli":["tick"]},"sources":["agent-ops"]}"#;
    const ROW: &str = r#"{"v":1,"kind":"cli","op":"tick","boot_id":"01234567-0123-0123-0123-0123456789ab","source":"agent-ops","division":"unknown","start_ns":1,"elapsed_ns":6,"start_mono_ns":4,"user_us":2,"sys_us":3,"peak_rss_kib":7,"status":"ok","exit_code":null,"invocation":"0123456789abcdef"}"#;
    #[test]
    fn summarizes_and_rejects() {
        let value =
            report(CONFIG, &[], Cursor::new(format!("{ROW}\n{{}}\n"))).expect("valid sample");
        assert_eq!(value["rejected"], 1);
        assert_eq!(value["groups"]["cli/tick/agent-ops"]["cpu_us"], 5);
    }
    #[test]
    fn oversized_frame_does_not_consume_the_next_sample() {
        let input = format!("{}\n{ROW}\n", "x".repeat(65536));
        let value = report(CONFIG, &[], Cursor::new(input)).expect("report");
        assert_eq!(value["rejected"], 1);
        assert_eq!(value["groups"]["cli/tick/agent-ops"]["count"], 1);
    }

    #[test]
    fn unterminated_frame_is_rejected() {
        let value = report(CONFIG, &[], Cursor::new(ROW)).expect("report");
        assert_eq!(value["rejected"], 1);
    }
}
