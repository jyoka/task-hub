//! task-rs: a local-first Rust copy of `task list`, `task list --watch` and `task events`, for comparing speed and
//! memory with bin/task. It reads the same local files (config.ini, board-cache.json, runs/, events.jsonl, and for the
//! TUI's details readiness.json) and prints the same lines. It calls GitHub only when the user asks (`task-rs fetch`, `list --fetch`, a card opened
//! in the TUI for its comments and its PR's size), and then only reads. Experimental: not part of task-hub, see rust/README.md.

use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::process::{self, Command, Stdio};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use std::io::{self, Write};
use std::{env, fs, thread};

mod actions;
mod art;
mod children;
mod decide;
mod decision;
mod gate;
mod markdown;
mod report;
mod text_box;
mod tui;

const VERSION: &str = env!("CARGO_PKG_VERSION"); // task-rs's own version, not task-hub's
const STATUSES: [&str; 7] = ["Backlog", "Ready", "In progress", "In review", "wait for merge", "Blocked", "Done"];
const NEEDS_USER: [&str; 3] = ["Backlog", "In review", "Blocked"];
const IN_PROGRESS: &str = "In progress";
const WATCH_SECONDS: u64 = 60;
const LIST_USAGE: &str = "task-rs list [--fetch] [--watch]";
const META_MAX_AGE: f64 = 3600.0; // as bin/task: field names renamed on the board are read again within the hour
// bin/task's PROJECT_QUERY and ITEMS_QUERY: "@<field>" is replaced by the field's name as spelled on the board
const PROJECT_QUERY: &str = r#"query($owner: String!, $number: Int!) { repositoryOwner(login: $owner) { ... on ProjectV2Owner {
  projectV2(number: $number) { id url fields(first: 50) { nodes {
    ... on ProjectV2FieldCommon { id name dataType } ... on ProjectV2SingleSelectField { options { id name } } } } } } } }"#;
const ITEMS_QUERY: &str = r#"query($id: ID!, $q: String!, $after: String) { node(id: $id) { ... on ProjectV2 {
  items(first: 100, after: $after, query: $q) { pageInfo { hasNextPage endCursor } nodes { id updatedAt
    content { ... on Issue { number title url body state repository { nameWithOwner }
      blockedBy(first: 50) { nodes { number title state stateReason repository { nameWithOwner } } } } }
    status: fieldValueByName(name: "@Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
    repo: fieldValueByName(name: "@Target repo") { ... on ProjectV2ItemFieldTextValue { text } }
    agent: fieldValueByName(name: "@Agent") { ... on ProjectV2ItemFieldTextValue { text } }
    base: fieldValueByName(name: "@Base branch") { ... on ProjectV2ItemFieldTextValue { text } }@review@runs_on } } } } }"#;
// the optional Review field, in ITEMS_QUERY only when the Project has it
const ITEMS_REVIEW: &str = r#"
    review: fieldValueByName(name: "@Review") { ... on ProjectV2ItemFieldSingleSelectValue { name } }"#;
// the Runs on field of a board several machines use, likewise: bin/task reads it from the file `fetch` writes
const ITEMS_RUNS_ON: &str = r#"
    runs_on: fieldValueByName(name: "@Runs on") { ... on ProjectV2ItemFieldSingleSelectValue { name } }"#;

// ---------- paths and output ----------

/// The home folder as Python's Path.home() finds it for bin/task: HOME, else what the login's record says. An empty HOME
/// is "/" there.
fn home_dir() -> PathBuf {
    #[allow(deprecated)] // until Rust 1.87, for what it did on Windows
    let home = env::var_os("HOME").map(PathBuf::from).or_else(env::home_dir).unwrap_or_default();
    if home.as_os_str().is_empty() { PathBuf::from("/") } else { home }
}

fn state(name: &str) -> PathBuf {
    home_dir().join(".local/state/task-hub").join(name)
}

/// The path as a person writes it: `~` for the home folder it is in.
fn tilde(p: &PathBuf) -> String {
    tilde_in(p, &home_dir())
}

fn tilde_in(p: &Path, home: &Path) -> String {
    match p.strip_prefix(home) {
        Ok(rest) if rest.as_os_str().is_empty() => "~".into(),
        Ok(rest) => format!("~{}{}", std::path::MAIN_SEPARATOR, rest.display()),
        Err(_) => p.display().to_string(),
    }
}

/// A line on stdout. A reader that is gone (`task-rs list --watch | head -1`) ends task-rs quietly with `code`:
/// println! would panic there, and the release build would abort with a core dump.
fn say(line: &str, code: i32) {
    if writeln!(io::stdout(), "{line}").is_err() {
        process::exit(code);
    }
}

fn out(lines: &[String]) {
    say(&lines.join("\n"), 0);
}

/// A note on stderr, such as the local board's age: stdout keeps only the answer, and a note nobody reads is no
/// reason to stop before it.
fn note(line: &str) {
    let _ = writeln!(io::stderr(), "{line}");
}

fn fail(msg: &str, help: &str, code: i32) -> ! {
    say(&format!("error: {msg}"), code);
    if !help.is_empty() {
        say(&format!("help: {help}"), code);
    }
    process::exit(code)
}

fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

fn is_number(s: &str) -> bool {
    // -?\d+(\.\d+)?
    let s = s.strip_prefix('-').unwrap_or(s);
    let (int, frac) = match s.split_once('.') {
        Some((i, f)) => (i, Some(f)),
        None => (s, None),
    };
    let digits = |p: &str| !p.is_empty() && p.chars().all(|c| c.is_ascii_digit());
    digits(int) && frac.map_or(true, digits)
}

/// bin/task's q(): a TOON value, quoted as JSON when it could be misread.
fn q(s: &str) -> String {
    if s.is_empty() || s != s.trim() || s.chars().any(|c| ",:\"\\[]{}\n#".contains(c))
        || matches!(s, "true" | "false" | "null") || is_number(s) {
        return serde_json::to_string(s).unwrap_or_default();
    }
    s.to_string()
}

// ---------- config ----------

const BOARD_HELP: &str = "add:  [board]  project = <owner>/<project number>  issues = <owner>/<issues repo>  (see docs/setup.md)";

/// The [board] of config.ini, or an end with its help: for the commands, before they print anything.
fn board_config() -> (String, String, String) {
    try_board_config().unwrap_or_else(|e| fail(&e, BOARD_HELP, 1))
}

/// What config.ini says: (section, name) to value.
type Ini = HashMap<(String, String), String>;

/// The section whose values stand in for a name that another one does not have.
const DEFAULT_SECTION: &str = "DEFAULT";
/// The names task-rs reads that bin/task's config() gives a value of their own, an empty one: [DEFAULT] never stands in
/// for these.
const INI_EMPTY: [(&str, &str); 3] = [("runner", "pre_start_check"), ("runner", "readiness"), ("autopilot", "repos")];

/// A value as configparser gives it to bin/task: the section's own, else [DEFAULT]'s.
fn ini_value<'a>(values: &'a Ini, section: &str, name: &str) -> Option<&'a str> {
    [section, DEFAULT_SECTION].iter().find_map(|s| values.get(&(s.to_string(), name.to_string()))).map(String::as_str)
}

/// Just enough of configparser, as bin/task's config() sets it up, for what task-rs reads (with ini_value).
/// A comment starts a line or has a space before it. A line indented more than its name goes on that name's value.
fn ini_values(text: &str) -> Ini {
    let mut values: Ini = INI_EMPTY.iter().map(|(s, n)| ((s.to_string(), n.to_string()), String::new())).collect();
    let (mut section, mut last) = (String::new(), None::<(String, usize)>);
    for raw in text.trim_start_matches('\u{feff}').lines() {
        let comment = raw.char_indices().find(|(i, c)| (*c == ';' || *c == '#')
            && (*i == 0 || raw[..*i].ends_with(char::is_whitespace))).map_or(raw.len(), |(i, _)| i);
        let line = raw[..comment].trim();
        if line.is_empty() {
            continue;
        }
        let indent = raw.len() - raw.trim_start().len();
        match &last {
            Some((name, at)) if indent > *at => {
                let value: &mut String = values.entry((section.clone(), name.clone())).or_default();
                value.push('\n');
                value.push_str(line);
                continue;
            }
            _ => {}
        }
        if line.starts_with('[') && line.ends_with(']') {
            section = line[1..line.len() - 1].trim().to_string();
            last = None;
        } else if let Some(at) = line.find(|c| c == '=' || c == ':') {
            let name = line[..at].trim().to_lowercase();
            values.insert((section.clone(), name.clone()), line[at + 1..].trim().to_string());
            last = Some((name, indent));
        }
    }
    values
}

fn config_path() -> PathBuf {
    home_dir().join(".config/task-hub/config.ini")
}

fn config_values() -> Ini {
    ini_values(&fs::read_to_string(config_path()).unwrap_or_default())
}

/// The [board] project and issues of config.ini. An Err, not an end: the TUI reads it again on every reload, and an
/// exit there would leave the terminal in raw mode.
fn try_board_config() -> Result<(String, String, String), String> {
    let path = config_path();
    let values = config_values();
    let board = |name: &str| ini_value(&values, "board", name).and_then(|v| v.lines().next()).unwrap_or("").to_string();
    let (project, issues) = (board("project"), board("issues"));
    let name = |s: &str| !s.is_empty() && s.chars().all(|c| is_word(c) || c == '.' || c == '-');
    let ok_project = project.split_once('/').map_or(false, |(o, n)| name(o) && !n.is_empty()
        && n.chars().all(|c| c.is_ascii_digit()));
    let ok_issues = issues.split_once('/').map_or(false, |(o, r)| name(o) && name(r));
    if !ok_project || !ok_issues {
        return Err(format!("the board is not configured in {}", tilde(&path)));
    }
    let (owner, number) = project.split_once('/').unwrap();
    Ok((owner.to_string(), number.to_string(), issues))
}

// ---------- the board cache ----------

fn read_json(path: &PathBuf) -> Value {
    fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok()).filter(Value::is_object)
        .unwrap_or(Value::Null)
}

fn read_number(path: &PathBuf) -> f64 {
    fs::read_to_string(path).ok().and_then(|s| s.trim().parse().ok()).unwrap_or(0.0)
}

fn ago(seconds: f64) -> String {
    let s = seconds.max(0.0) as u64;
    match s {
        0..=59 => format!("{s}s"),
        60..=3599 => format!("{}m", s / 60),
        3600..=86399 => format!("{}h", s / 3600),
        _ => format!("{}d", s / 86400),
    }
}

/// The open items of the local board (board-cache.json), at any age: GitHub is read only by `fetch`.
fn local_items() -> Result<Vec<Value>, String> {
    let (items, age, changed) = load_local()?;
    let changed = if changed { ", task-hub changed the board since" } else { "" };
    note(&format!("board: local copy from {} ago{changed} (`task-rs fetch` reads GitHub)", ago(age)));
    Ok(items)
}

/// The local board's items, its age in seconds, and whether task-hub changed the board after it was read.
fn load_local() -> Result<(Vec<Value>, f64, bool), String> {
    let (owner, number, issues) = try_board_config()?;
    let mut data = read_json(&state("board-cache.json"));
    let (Some(at), Some(Value::Array(_))) = (data.get("fetched_at").and_then(Value::as_f64), data.get("items")) else {
        return Err("no local board yet: run `task-rs fetch` to read it from GitHub".into());
    };
    if data.get("key") != Some(&serde_json::json!([owner, number, issues])) {
        return Err("the local board is of another board: run `task-rs fetch`".into());
    }
    let changed = at <= read_number(&state("board-cache.stale"));
    match data["items"].take() {
        Value::Array(items) => Ok((items, now() - at, changed)),
        _ => unreachable!(),
    }
}

// ---------- fetch: the only GitHub calls, and only when asked ----------

/// What `gh` prints, or the last line of its error. Every GitHub call of task-rs goes through here.
fn gh<S: AsRef<OsStr>>(args: &[S]) -> Result<Vec<u8>, String> {
    let gh = env::var("TASK_GH").unwrap_or_else(|_| "gh".into());
    let o = children::output(Command::new(gh).args(args).stdin(Stdio::null())).map_err(|e| format!("cannot run gh: {e}"))?;
    if !o.status.success() {
        let err = String::from_utf8_lossy(if o.stderr.is_empty() { &o.stdout } else { &o.stderr }).to_string();
        return Err(err.trim().lines().last().unwrap_or("gh failed").to_string());
    }
    Ok(o.stdout)
}

fn graphql(query: &str, vars: &[(&str, &str, bool)]) -> Result<Value, String> {
    let mut args: Vec<String> = ["api", "graphql", "-f"].map(String::from).into();
    args.push(format!("query={query}"));
    for (k, v, number) in vars { // -F sends an int as a number (an Int! variable)
        args.extend([if *number { "-F" } else { "-f" }.to_string(), format!("{k}={v}")]);
    }
    let v: Value = serde_json::from_slice(&gh(&args)?).map_err(|e| format!("gh printed no JSON: {e}"))?;
    Ok(v["data"].clone())
}

/// Reads a PR's changed files and line counts from GitHub (one call, reads only). `pr` is its URL: no repository
/// needs to be checked out here.
fn fetch_pr_diff(pr: &str) -> Result<report::PrDiff, String> {
    report::parse_pr_diff(&gh(&["pr", "view", pr, "--json", "files,additions,deletions,changedFiles"])?)
}

/// The Project's id and the field names as spelled on the board: from board-meta.json (bin/task's), else GitHub.
/// "Review" and "Runs on" are among the names only when the Project has that field ("Runs on": as a single select).
fn project(owner: &str, number: &str, issues: &str) -> Result<(String, HashMap<String, String>), String> {
    let saved = read_json(&state("board-meta.json"));
    let fresh = saved.get("at").and_then(Value::as_f64).map_or(false, |at| (0.0..META_MAX_AGE).contains(&(now() - at)));
    if fresh && saved.get("key") == Some(&serde_json::json!([owner, number, issues])) {
        if let (Some(id), Some(names)) = (saved["board"]["id"].as_str(), saved["board"]["names"].as_object()) {
            let mut names: HashMap<String, String> = names.iter()
                .map(|(k, v)| (k.clone(), v.as_str().unwrap_or(k).to_string())).collect();
            if let Some(review) = saved["board"]["review"]["name"].as_str() {
                names.insert("Review".into(), review.into());
            }
            if let Some(runs_on) = saved["board"]["runs_on"]["name"].as_str() {
                names.insert("Runs on".into(), runs_on.into());
            }
            return Ok((id.to_string(), names));
        }
    }
    let data = graphql(PROJECT_QUERY, &[("owner", owner, false), ("number", number, true)])?;
    let p = &data["repositoryOwner"]["projectV2"];
    let id = p["id"].as_str().ok_or(format!("cannot read GitHub Project {owner}/{number}"))?;
    let fields: HashMap<String, String> = p["fields"]["nodes"].as_array().into_iter().flatten()
        .filter_map(|f| f["name"].as_str()).map(|n| (n.to_lowercase(), n.to_string())).collect();
    let runs_on = p["fields"]["nodes"].as_array().into_iter().flatten()
        .filter(|f| f["dataType"] == "SINGLE_SELECT").filter_map(|f| f["name"].as_str())
        .find(|n| n.eq_ignore_ascii_case("Runs on")).map(|n| ("Runs on".to_string(), n.to_string()));
    let names = ["Status", "Target repo", "Agent", "Base branch"].iter()
        .map(|n| (n.to_string(), fields.get(&n.to_lowercase()).cloned().unwrap_or(n.to_string())))
        .chain(fields.get("review").map(|review| ("Review".to_string(), review.clone()))).chain(runs_on).collect();
    Ok((id.to_string(), names))
}

/// Reads the open cards from GitHub into board-cache.json, the same file bin/task writes and reads.
/// Returns how many cards were read, and whether they were saved (not when task-hub changed the board meanwhile).
fn fetch() -> Result<(usize, bool), String> {
    let (owner, number, issues) = try_board_config()?;
    let (id, names) = project(&owner, &number, &issues)?;
    let mut query = ITEMS_QUERY.replace("@review", if names.contains_key("Review") { ITEMS_REVIEW } else { "" })
        .replace("@runs_on", if names.contains_key("Runs on") { ITEMS_RUNS_ON } else { "" });
    for (n, spelled) in &names {
        query = query.replace(&format!("\"@{n}\""), &serde_json::to_string(spelled).unwrap());
    }
    let fetched_at = now(); // before the read: a board change during it makes this read stale
    let (mut items, mut after) = (vec![], String::new());
    loop {
        let mut vars = vec![("id", id.as_str(), false), ("q", "-status:Done", false)];
        if !after.is_empty() {
            vars.push(("after", after.as_str(), false));
        }
        let mut page = graphql(&query, &vars)?["node"]["items"].take();
        if let Value::Array(nodes) = page["nodes"].take() {
            items.extend(nodes);
        }
        match page["pageInfo"]["endCursor"].as_str() {
            Some(cursor) if page["pageInfo"]["hasNextPage"] == true => after = cursor.to_string(),
            _ => break,
        }
    }
    let n = items.len();
    if fetched_at <= read_number(&state("board-cache.stale")) { // bin/task would never use it
        return Ok((n, false));
    }
    let text = serde_json::json!({"key": [owner, number, issues], "fetched_at": fetched_at, "items": items});
    // a temp file of this process only: two fetches at once never write the same one
    let (path, tmp) = (state("board-cache.json"), state(&format!("board-cache.json.{}.rs-tmp", process::id())));
    fs::write(&tmp, text.to_string()).and_then(|_| fs::rename(&tmp, &path)).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        format!("cannot save the local board: {e}")
    })?;
    Ok((n, true))
}

// an Issue's newest comments, oldest first: never in ITEMS_QUERY, which bin/task also runs every minute
const COMMENTS_QUERY: &str = r#"query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) {
  issue(number: $number) { comments(last: 100) { totalCount nodes { author { login } createdAt body } } } } }"#;

/// Where task-rs keeps an Issue's comments: its own file, never board-cache.json, which bin/task shares.
fn comments_path(issues: &str, number: u64) -> PathBuf {
    // owners have no "_", so "<owner>_<repo>" is never another repository's
    state(&format!("task-rs/comments-{}-{number}.json", issues.replacen('/', "_", 1)))
}

/// The comments last read from GitHub for this Issue: {"fetched_at", "total", "comments"}, or Null.
fn saved_comments(issues: &str, number: u64) -> Value {
    let saved = read_json(&comments_path(issues, number));
    let ok = saved.get("key") == Some(&serde_json::json!([issues, number])) && saved["fetched_at"].is_f64()
        && saved["comments"].is_array();
    if ok { saved } else { Value::Null }
}

/// Reads the Issue's comments from GitHub (one call, reads only) and saves them for the next time it cannot.
fn fetch_comments(issues: &str, number: u64) -> Result<Value, String> {
    let (owner, name) = issues.split_once('/').unwrap_or((issues, ""));
    let fetched_at = now();
    let data = graphql(COMMENTS_QUERY, &[("owner", owner, false), ("name", name, false),
                                         ("number", &number.to_string(), true)])?;
    let comments = &data["repository"]["issue"]["comments"];
    let Some(nodes) = comments["nodes"].as_array() else { return Err(format!("no Issue {issues}#{number} on GitHub")) };
    let saved = serde_json::json!({"key": [issues, number], "fetched_at": fetched_at,
                                   "total": comments["totalCount"].as_u64().unwrap_or(nodes.len() as u64),
                                   "comments": nodes});
    let path = comments_path(issues, number);
    let tmp = path.with_extension(format!("json.{}.tmp", process::id()));
    let _ = path.parent().map(fs::create_dir_all);
    if fs::write(&tmp, saved.to_string()).and_then(|_| fs::rename(&tmp, &path)).is_err() {
        let _ = fs::remove_file(&tmp); // shown all the same: only the next offline read misses it
    }
    Ok(saved)
}

fn fetched_line(result: &Result<(usize, bool), String>) -> String {
    match result {
        Ok((n, true)) => format!("fetched {n} open card(s) from GitHub (read only)"),
        Ok((n, false)) => format!("read {n} open card(s), but not saved: task-hub changed the board meanwhile; fetch again"),
        Err(e) => format!("fetch failed: {e} (the local board is unchanged)"),
    }
}

fn cmd_fetch() {
    board_config(); // not configured: that error and its help, not a failed fetch
    let result = fetch();
    match result {
        Ok((_, true)) => out(&[fetched_line(&result)]),
        _ => fail(&fetched_line(&result), "check `gh auth status`, then run `task-rs fetch` again", 1),
    }
}

// ---------- tasks ----------

struct Blocker {
    reference: String,
    number: String,
    state: String,
    reason: String,
}

#[derive(Clone)]
struct Task {
    id: String,
    url: String,
    body: String,
    base: String,
    worktree: String,
    pr: String,
    log: String,
    started: String,
    num: u64,
    title: String,
    updated: String,
    status: String,
    repo: String,
    agent: String,
    stage: String,
    running: bool,
    research: bool, // what its run on this machine recorded: the Issue's labels are not on the local board
    waits_for: String,
    readiness: String, // `list` only (Gate::list): the TUI has its own line
    review: String,
}

fn text(v: &Value, key: &str) -> String {
    v.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

fn canonical(status: &str) -> String {
    STATUSES.iter().find(|s| s.to_lowercase() == status.to_lowercase()).map(|s| s.to_string())
        .unwrap_or_else(|| if status.is_empty() { "Backlog".into() } else { status.into() })
}

/// Task numbers under a "Blocked by" or "Ready conditions" heading of the Issue body, in order.
fn mentioned_blockers(body: &str) -> Vec<String> {
    let mut found: Vec<String> = vec![];
    let mut inside = false;
    for line in body.lines() {
        let rest = line.trim_start();
        if rest.starts_with('#') && !rest[1..].starts_with(|c: char| c.is_ascii_digit()) {
            let heading = rest.trim_start_matches('#').trim_start().to_lowercase();
            inside = ["blocked by", "ready conditions"].iter().any(|h| heading.starts_with(h)
                && !heading[h.len()..].starts_with(is_word));
        } else if inside {
            let before = found.len(); // as bin/task: a number twice on one line counts twice, on two lines once
            let chars: Vec<char> = line.chars().collect();
            for i in 0..chars.len() {
                if chars[i] != '#' || (i > 0 && (is_word(chars[i - 1]) || chars[i - 1] == '/')) {
                    continue;
                }
                let digits: String = chars[i + 1..].iter().take_while(|c| c.is_ascii_digit()).collect();
                let next = chars.get(i + 1 + digits.len());
                if !digits.is_empty() && !next.map_or(false, |&c| is_word(c)) && !found[..before].contains(&digits) {
                    found.push(digits);
                }
            }
        }
    }
    found
}

fn waiting_reason(b: &Blocker, statuses: &HashMap<String, String>) -> String {
    if b.state == "CLOSED" {
        return if b.reason == "NOT_PLANNED" || b.reason == "DUPLICATE" {
            format!("closed as {}", b.reason.to_lowercase().replace('_', " "))
        } else { String::new() };
    }
    if b.reference.starts_with('#') {
        return statuses.get(&b.number).cloned().unwrap_or_else(|| "open, not on the board".into());
    }
    "open".into()
}

/// Seconds since 1970 of "YYYY-MM-DDTHH:MM:SSZ".
fn epoch(stamp: &str) -> Option<f64> {
    let n = |a: usize, b: usize| stamp.get(a..b)?.parse::<i64>().ok();
    let (y, m, d) = (n(0, 4)?, n(5, 7)?, n(8, 10)?);
    let (hh, mm, ss) = (n(11, 13)?, n(14, 16)?, n(17, 19)?);
    let (y, m) = if m <= 2 { (y - 1, m + 12) } else { (y, m) }; // days from civil, March-based year
    let days = 365 * y + y / 4 - y / 100 + y / 400 + (153 * (m - 3) + 2) / 5 + d - 719469;
    Some((days * 86400 + hh * 3600 + mm * 60 + ss) as f64)
}

fn alive(id: &str, run: &Value) -> bool {
    let pid = match run.get("pid") {
        Some(Value::Number(n)) if n.as_i64() != Some(0) => n.to_string(),
        Some(Value::String(s)) if !s.is_empty() => s.clone(),
        _ => {
            // launched but `_run` has not recorded itself yet; give it two minutes
            return epoch(&text(run, "started")).map_or(false, |at| now() - at < 120.0);
        }
    };
    if cfg!(windows) {
        let _ = id;
        return false; // bin/task asks Windows for the command line; this prototype does not
    }
    Command::new("ps").args(["-p", &pid, "-o", "command="]).output()
        .map_or(false, |o| o.status.success() && String::from_utf8_lossy(&o.stdout).contains("_run"))
}

fn tasks(items: &[Value], issues: &str) -> Vec<Task> {
    let mut result = vec![];
    let mut extra: Vec<(Vec<Blocker>, Vec<String>)> = vec![];
    for item in items {
        let content = &item["content"];
        let Some(number) = content.get("number").and_then(Value::as_u64) else { continue };
        if content["repository"]["nameWithOwner"].as_str().unwrap_or("").to_lowercase() != issues.to_lowercase() {
            continue; // a PR, or an Issue from another repo
        }
        let value = |k: &str| {
            let f = &item[k];
            let name = text(f, "name");
            (if name.is_empty() { text(f, "text") } else { name }).trim().to_string()
        };
        let blockers = content["blockedBy"]["nodes"].as_array().map(|nodes| nodes.iter().filter(|n| n.is_object())
            .map(|n| {
                let repo = n["repository"]["nameWithOwner"].as_str().unwrap_or("");
                let num = n["number"].to_string();
                Blocker {
                    reference: if repo.to_lowercase() == issues.to_lowercase() { format!("#{num}") }
                               else { format!("{repo}#{num}") },
                    number: num,
                    state: text(n, "state"),
                    reason: text(n, "stateReason"),
                }
            }).collect()).unwrap_or_default();
        let id = number.to_string();
        let run = read_json(&state(&format!("runs/{id}.json")));
        result.push(Task {
            url: text(content, "url"),
            body: text(content, "body"),
            base: value("base"),
            worktree: text(&run, "worktree"),
            pr: text(&run, "pr"),
            log: text(&run, "log"),
            started: text(&run, "started"),
            running: alive(&id, &run),
            stage: text(&run, "stage"),
            research: text(&run, "research") == "yes",
            title: text(content, "title"),
            updated: text(item, "updatedAt"),
            status: canonical(&value("status")),
            repo: value("repo"),
            agent: value("agent"),
            num: number,
            id,
            waits_for: String::new(),
            readiness: String::new(),
            review: value("review"),
        });
        extra.push((blockers, mentioned_blockers(content["body"].as_str().unwrap_or(""))));
    }
    let statuses: HashMap<String, String> = result.iter().map(|t| (t.id.clone(), t.status.clone())).collect();
    for (t, (blockers, mentioned)) in result.iter_mut().zip(extra) {
        let linked: HashSet<&str> = blockers.iter().filter(|b| b.reference.starts_with('#'))
            .map(|b| b.number.as_str()).collect();
        let mut waits: Vec<String> = blockers.iter().filter_map(|b| {
            let why = waiting_reason(b, &statuses);
            (!why.is_empty()).then(|| format!("{} ({why})", b.reference))
        }).collect();
        waits.extend(mentioned.iter().filter(|n| !linked.contains(n.as_str()) && **n != t.id)
            .filter_map(|n| statuses.get(n).map(|s| format!("#{n} ({s}, only in the body: link it)"))));
        if t.running && t.status != IN_PROGRESS {
            let stage = if t.stage.is_empty() { "starting" } else { &t.stage };
            waits.push(format!("its last run, still running ({stage})"));
        }
        t.waits_for = waits.join(", ");
    }
    // the card changed last first, as on the board
    result.sort_by(|a, b| (&b.updated, b.num).cmp(&(&a.updated, a.num)));
    result
}

fn shown_status(t: &Task) -> String {
    if t.running && !t.stage.is_empty() { format!("{} › {}", t.status, t.stage) } else { t.status.clone() }
}

/// Whether the Project has the Review field, as bin/task last read it (at any age: `list` never calls GitHub).
fn has_review(board: &(String, String, String)) -> bool {
    let saved = read_json(&state("board-meta.json"));
    saved.get("key") == Some(&serde_json::json!([board.0, board.1, board.2])) && saved["board"]["review"].is_object()
}

/// `list`'s lines below decide_lines; the row of board[i] is line i + 2 here.
fn list_lines(board: &[Task], readiness: bool, review: bool) -> Vec<String> {
    let counts: Vec<(&str, usize)> = STATUSES.iter().filter(|s| **s != "Done")
        .map(|s| (*s, board.iter().filter(|t| t.status == *s).count())).collect();
    let mut lines = vec![format!("counts: {}",
        counts.iter().map(|(s, n)| format!("{s}={n}")).collect::<Vec<_>>().join(", "))];
    if board.is_empty() {
        lines.push("tasks: 0 open tasks".into());
    } else {
        lines.push(format!("tasks[{}]{{id,title,status,repo,agent,waits_for{}{}}}:", board.len(),
            if readiness { ",pre_start_check" } else { "" }, if review { ",review" } else { "" }));
        for t in board {
            let status = shown_status(t);
            let mut row = vec![&t.id, &t.title, &status, &t.repo, &t.agent, &t.waits_for];
            row.extend(readiness.then_some(&t.readiness));
            row.extend(review.then_some(&t.review));
            lines.push(format!("  {}", row.into_iter().map(|v| q(v)).collect::<Vec<_>>().join(",")));
        }
    }
    let needs: usize = counts.iter().filter(|(s, _)| NEEDS_USER.contains(s)).map(|(_, n)| n).sum();
    lines.push(format!("needs_you: {needs} (Backlog to approve, In review, Blocked)"));
    lines
}

/// The cards, the lines above their list (bin/task's decide_lines), and the list.
fn read_board() -> Result<(Vec<Task>, Vec<String>, Vec<String>), String> {
    let config = board_config();
    let mut board = tasks(&local_items()?, &config.2);
    let readiness = gate::Gate::load().list(&mut board)?;
    let newest = decide::newest_status_events();
    decide::review_findings(&mut board, &newest);
    let head = decide::decide_lines(&board, &newest, now());
    let lines = list_lines(&board, readiness, has_review(&config));
    Ok((board, head, lines))
}

fn local_now() -> String {
    Command::new("date").arg("+%Y-%m-%d %H:%M:%S %Z").output().ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default()
}

fn cmd_list(flags: &HashMap<String, String>) {
    board_config(); // not configured: that error and its help, before any fetch
    if flags.contains_key("fetch") || flags.contains_key("sync") {
        let result = fetch();
        if !matches!(result, Ok((_, true))) {
            note(&format!("{}; showing the local board", fetched_line(&result)));
        }
    }
    if !flags.contains_key("watch") {
        match read_board() {
            Ok((_, head, lines)) => out(&[head, lines].concat()),
            Err(e) => fail(&e, "", 1),
        }
        return;
    }
    let terminal = std::io::IsTerminal::is_terminal(&std::io::stdout());
    let mut last: Option<HashMap<String, String>> = None;
    loop {
        let lines = match read_board() {
            Ok((board, head, mut lines)) => {
                for (i, t) in board.iter().enumerate() {
                    if terminal && last.as_ref().map_or(false, |l| l.get(&t.id) != Some(&shown_status(t))) {
                        lines[i + 2] = format!("\x1b[1;33m{}\x1b[0m", lines[i + 2]);
                    }
                }
                last = Some(board.iter().map(|t| (t.id.clone(), shown_status(t))).collect());
                [head, lines].concat()
            }
            Err(e) => vec![format!("error: {e}")],
        };
        let head = if terminal {
            format!("\x1b[H\x1b[2J== {} (every {WATCH_SECONDS}s, read only; Ctrl-C to stop)", local_now())
        } else {
            format!("== {}", local_now())
        };
        out(&[vec![head], lines].concat());
        if env::var_os("TASK_WATCH_ONCE").is_some() {
            return;
        }
        thread::sleep(Duration::from_secs(WATCH_SECONDS));
    }
}

// ---------- events ----------

fn shown(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

/// events.jsonl as bin/task reads it: a byte that is not UTF-8 is a \u{fffd} in its line, not the end of them all.
fn events_text() -> String {
    String::from_utf8_lossy(&fs::read(state("events.jsonl")).unwrap_or_default()).into_owned()
}

fn event_line(e: &Value) -> String {
    let mut parts = vec![format!("event: #{} {}", shown(&e["id"]), shown(&e["event"])), text(e, "title"), text(e, "repo")];
    for k in ["reason", "decision", "pr"] {
        match e.get(k) {
            None | Some(Value::Null) | Some(Value::Bool(false)) => {}
            Some(Value::String(s)) if s.is_empty() => {}
            Some(v) => parts.push(format!("{k} {}", shown(v))),
        }
    }
    parts.join(" | ")
}

fn cmd_events(flags: &HashMap<String, String>) {
    if flags.contains_key("digest") || flags.contains_key("follow") || flags.contains_key("next") {
        fail("--digest, --follow and --next are not in the Rust prototype", "use `task events`", 2);
    }
    let only: HashSet<String> = flags.get("only").map(|o| o.split(',').map(|e| e.trim().to_lowercase())
        .filter(|e| !e.is_empty()).collect()).unwrap_or_default();
    let text_ = events_text();
    let lines: Vec<&str> = text_.lines().collect();
    let recent = &lines[lines.len().saturating_sub(20)..];
    let shown_lines: Vec<String> = recent.iter().filter(|l| l.starts_with('{'))
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .filter(|e| only.is_empty() || only.contains(&text(e, "event").to_lowercase()))
        .map(|e| event_line(&e)).collect();
    if shown_lines.is_empty() {
        out(&[format!("events: none yet in {}", tilde(&state("events.jsonl")))]);
    } else {
        out(&shown_lines);
    }
}

// ---------- main ----------

fn main() {
    let argv: Vec<String> = env::args().skip(1).collect();
    match argv.first().map(String::as_str) {
        Some("-v" | "-V" | "--version") => return out(&[VERSION.into()]),
        None | Some("-h" | "--help" | "help") => {
            return out(&["commands (read only, a Rust prototype of bin/task):".into(),
                         format!("  {LIST_USAGE}  # the open cards from the local board; --fetch reads GitHub first"),
                         "  task-rs fetch  # copy the open cards from GitHub to the local board (reads only)".into(),
                         "  task-rs events [--only \"In review,Blocked\"]  # the last 20 events".into(),
                         "  task-rs tui  # a live, read-only terminal view of the board, runs and events".into(),
                         "  task-rs tui --frames  # the same screen as JSON lines, for another program to draw".into()]);
        }
        _ => {}
    }
    let (name, rest) = (argv[0].as_str(), &argv[1..]);
    let known: &[(&str, bool)] = match name {
        "list" => &[("watch", false), ("fetch", false), ("sync", false)], // --sync, sync: the 0.1 names
        "fetch" | "sync" => &[],
        "tui" => &[("frames", false)],
        "events" => &[("only", true), ("digest", false), ("follow", false), ("next", false)],
        _ => fail(&format!("unknown command {}", serde_json::to_string(name).unwrap()), "commands: list, fetch, events, tui", 2),
    };
    let mut flags = HashMap::new();
    let mut i = 0;
    while i < rest.len() {
        let Some(f) = rest[i].strip_prefix("--") else {
            fail(&format!("`{name}` takes no arguments, got {}", rest[i]), "", 2);
        };
        match known.iter().find(|(k, _)| *k == f) {
            None => fail(&format!("unknown flag {} for `{name}`", rest[i]), "", 2),
            Some((_, true)) => {
                let Some(v) = rest.get(i + 1) else { fail(&format!("{} needs a value", rest[i]), "", 2) };
                flags.insert(f.to_string(), v.clone());
                i += 1;
            }
            Some((_, false)) => {
                flags.insert(f.to_string(), String::new());
            }
        }
        i += 1;
    }
    match name {
        "list" => cmd_list(&flags),
        "fetch" | "sync" => cmd_fetch(),
        "tui" => tui::run(flags.contains_key("frames")),
        _ => cmd_events(&flags),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[cfg(unix)]
    fn only_the_home_folder_at_the_start_of_a_path_is_a_tilde() {
        for (path, home, shown) in [("/Users/jo/app", "/Users/jo", "~/app"), ("/Users/jo/app", "/Users/jo/", "~/app"),
                                    ("/Users/jo", "/Users/jo", "~"), ("/Users/joe/app", "/Users/jo", "/Users/joe/app"),
                                    ("/mnt/Users/jo/app", "/Users/jo", "/mnt/Users/jo/app"), ("/opt/app", "/", "~/opt/app")] {
            assert_eq!(tilde_in(Path::new(path), Path::new(home)), shown);
        }
    }

    #[test]
    fn default_stands_in_for_a_name_its_section_does_not_have() {
        let values = ini_values("[DEFAULT]\nissues = a/b\nproject = a/1\nrepos = a/c\nreadiness = require\n[board]\nproject = a/2\n[default]\nother = x\n");
        let value = |section: &str, name: &str| ini_value(&values, section, name);
        assert_eq!((value("board", "project"), value("board", "issues")), (Some("a/2"), Some("a/b")));
        // names bin/task's config() has a value for
        assert_eq!((value("autopilot", "repos"), value("runner", "readiness")), (Some(""), Some("")));
        assert_eq!(value("board", "other"), None);
    }
}
