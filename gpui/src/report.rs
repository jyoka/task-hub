//! The decision view's data: an Issue's comments (read from GitHub on demand, cached on disk), task-hub's latest
//! report comment split into its parts, the PR's changed files (its size), and the Please review ticks kept on this
//! machine.
//!
//! Plain Rust, no GPUI: it runs on the background executor (see `Board::open_decision`), and the tests below read it
//! without a window. The report format is docs/task-format.md's; bin/task_hub.py's digest() reads the same parts.
//! Read only toward GitHub: `gh api graphql` with a query, never a mutation, and `gh pr view` for a PR's changes.

use crate::data::{now, state};
use serde_json::Value;
use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::{env, fs, process};

pub const REPORT_MARK: &str = "<!-- task-hub report -->";
pub const REPLAN_MARK: &str = "<!-- task-hub replan -->";
const REVIEW_LINE: &str = "<!-- task-hub review: ";

// ---------- a report, split ----------

/// The automated review's verdict line (`<!-- task-hub review: {...} -->`), or the plain `Verdict:` line of a report
/// written before it (then blocking and minor are unknown: None).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Verdict {
    pub verdict: String,
    pub blocking: Option<u64>,
    pub minor: Option<u64>,
    pub mode: String,
    pub attempt: Option<u64>,
}

/// One task-hub report comment in the order the decision view shows it. Every part is markdown, empty when the
/// report does not have it (an old report has no How to check it yourself; task-hub's own stop has only Blocked).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Report {
    pub blocked: String,
    pub summary: String,
    pub how_to_check: String,
    pub details: String,
    /// The Please review items, top level only; each keeps its own sub-bullets. The Learning route is not one.
    pub review: Vec<String>,
    pub learning_route: String,
    pub verdict: Option<Verdict>,
    /// The whole `## Automated review` section (shown folded under Details).
    pub automated_review: String,
    /// The `PR: <url>` line task-hub appends last.
    pub pr: String,
}

/// `## name` sections, in order, outside code fences: [(name, body)]. Text before the first heading is under "".
fn split_headings<'a>(text: &'a str, level: &str) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = vec![(String::new(), String::new())];
    let mut fence: Option<&'a str> = None;
    for line in text.lines() {
        let trimmed = line.trim_start();
        if let Some(f) = fence {
            if trimmed.starts_with(f) {
                fence = None;
            }
        } else if trimmed.starts_with("```") || trimmed.starts_with("~~~") {
            fence = Some(&trimmed[..3]);
        } else if let Some(name) = line.strip_prefix(level) {
            out.push((name.trim().to_string(), String::new()));
            continue;
        }
        let body = &mut out.last_mut().expect("never empty").1;
        body.push_str(line);
        body.push('\n');
    }
    out.into_iter().map(|(n, b)| (n, b.trim().to_string())).collect()
}

fn marker_len(line: &str) -> Option<usize> {
    // `- `, `* `, `+ `, `1. `, `1) ` at the start of the line
    let b = line.as_bytes();
    if b.len() >= 2 && matches!(b[0], b'-' | b'*' | b'+') && b[1] == b' ' {
        return Some(2);
    }
    let digits = b.iter().take_while(|c| c.is_ascii_digit()).count();
    if digits > 0 && b.len() > digits + 1 && matches!(b[digits], b'.' | b')') && b[digits + 1] == b' ' {
        return Some(digits + 2);
    }
    None
}

/// The common leading spaces of the non-blank lines, removed (a sub-list moved up to the top level).
fn dedent(lines: &[&str]) -> String {
    let n = lines.iter().filter(|l| !l.trim().is_empty())
        .map(|l| l.len() - l.trim_start_matches(' ').len()).min().unwrap_or(0);
    lines.iter().map(|l| l.get(n..).unwrap_or(l.trim_start())).collect::<Vec<_>>().join("\n").trim().to_string()
}

/// Please review as (items, learning route). Items are the top-level list items with their sub-lines; text with no
/// list at all gives one item per paragraph, as digest() falls back to lines.
fn split_review(text: &str) -> (Vec<String>, String) {
    let mut items: Vec<Vec<&str>> = vec![];
    let mut loose: Vec<&str> = vec![];
    for line in text.lines() {
        if let Some(n) = marker_len(line) {
            items.push(vec![&line[n..]]);
        } else if let Some(item) = items.last_mut() {
            item.push(line);
        } else {
            loose.push(line);
        }
    }
    let mut route = String::new();
    let mut out: Vec<String> = vec![];
    if items.is_empty() {
        out = loose.join("\n").split("\n\n").map(str::trim).filter(|p| !p.is_empty()).map(String::from).collect();
    } else {
        let head = loose.join("\n").trim().to_string();
        if !head.is_empty() {
            out.push(head);
        }
    }
    for item in items {
        let first = item[0].trim();
        if let Some(rest) = first.strip_prefix("Learning route:") {
            let mut lines: Vec<&str> = vec![rest.trim()];
            lines.extend(&item[1..]);
            route = dedent(&lines);
        } else {
            let mut lines = vec![first];
            lines.extend(&item[1..]);
            // the item's own first line, then its sub-lines moved up one level
            let sub = dedent(&lines[1..]);
            out.push(if sub.is_empty() { first.to_string() } else { format!("{first}\n\n{sub}") });
        }
    }
    (out, route)
}

fn parse_verdict(review: &str) -> Option<Verdict> {
    let line = review.lines().rev().find_map(|l| l.trim().strip_prefix(REVIEW_LINE)?.strip_suffix("-->"));
    if let Some(v) = line.and_then(|j| serde_json::from_str::<Value>(j.trim()).ok()) {
        if let Some(verdict) = v["verdict"].as_str() {
            return Some(Verdict {
                verdict: verdict.to_string(),
                blocking: v["blocking"].as_u64(),
                minor: v["minor"].as_u64(),
                mode: v["mode"].as_str().unwrap_or("").to_string(),
                attempt: v["attempt"].as_u64(),
            });
        }
    }
    let plain = review.lines().find_map(|l| l.strip_prefix("Verdict: "))?;
    Some(Verdict { verdict: plain.trim().to_string(), ..Default::default() })
}

/// Splits a task-hub report comment (docs/task-format.md) into its parts. Never fails: what is not there is empty.
pub fn parse(body: &str) -> Report {
    let body = body.trim_start().strip_prefix(REPORT_MARK).unwrap_or(body).replace("\r\n", "\n");
    // the last line task-hub appends; only a last line, so an agent's own "PR:" line in its text is not it
    let mut text = body.trim_end().to_string();
    let mut pr = String::new();
    if let Some((before, last)) = text.rsplit_once('\n') {
        if let Some(url) = last.trim().strip_prefix("PR: ").filter(|u| !u.contains(' ')) {
            pr = url.to_string();
            text = before.to_string();
        }
    }
    let mut r = Report { pr, ..Default::default() };
    let mut extra: Vec<String> = vec![]; // `##` sections that are not task-hub's own: shown in Details
    for (name, part) in split_headings(&text, "## ") {
        match name.as_str() {
            "" => {}
            "Blocked" => r.blocked = part,
            "Report" => {
                let subs = split_headings(&part, "### ");
                let mut details: Vec<String> = vec![];
                let named = subs.iter().any(|(n, _)| !n.is_empty());
                for (sub, text) in subs {
                    match sub.as_str() {
                        // an old report without ### headings: all of it is the summary, as digest()'s summary()
                        "" if !named => r.summary = text,
                        "" => details.push(text),
                        "Summary" => r.summary = text,
                        "How to check it yourself" => r.how_to_check = text,
                        "Details" => details.insert(0, text),
                        // a heading the format does not name: kept, under its own name, in Details
                        other => details.push(format!("#### {other}\n\n{text}")),
                    }
                }
                r.details = details.into_iter().filter(|d| !d.trim().is_empty()).collect::<Vec<_>>().join("\n\n");
            }
            "Please review" => (r.review, r.learning_route) = split_review(&part),
            "Automated review" => {
                r.verdict = parse_verdict(&part);
                r.automated_review = part;
            }
            other => extra.push(format!("#### {other}\n\n{part}")),
        }
    }
    if !extra.is_empty() {
        let mut all = vec![r.details.clone()];
        all.extend(extra);
        r.details = all.into_iter().filter(|d| !d.trim().is_empty()).collect::<Vec<_>>().join("\n\n");
    }
    r
}

// ---------- comments: GitHub, read only, cached ----------

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Kind {
    Report,
    Replan,
    Human,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Comment {
    pub author: String,
    /// GitHub's ISO time; also the report's key for its ticks.
    pub created_at: String,
    pub body: String,
    pub kind: Kind,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Comments {
    pub fetched_at: f64,
    pub total: u64,
    /// Oldest first, as GitHub returns them.
    pub list: Vec<Comment>,
}

impl Comments {
    /// The latest task-hub report: the task's current one.
    pub fn latest_report(&self) -> Option<&Comment> {
        self.list.iter().rev().find(|c| c.kind == Kind::Report)
    }
}

const COMMENTS_QUERY: &str = r#"query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) {
  issue(number: $number) { comments(last: 100) { totalCount nodes { author { login } createdAt body } } } } }"#;

/// task-gpui's own copy, beside task-rs's (`task-rs/comments-*.json`), in the same shape: never board-cache.json.
pub fn comments_path(issues: &str, number: u64) -> PathBuf {
    state(&format!("task-gpui/comments-{}-{number}.json", issues.replacen('/', "_", 1)))
}

fn kind(body: &str) -> Kind {
    let head = body.trim_start();
    if head.starts_with(REPORT_MARK) {
        Kind::Report
    } else if head.starts_with(REPLAN_MARK) {
        Kind::Replan
    } else {
        Kind::Human
    }
}

/// {"key", "fetched_at", "total", "comments": [GitHub nodes]} into Comments; None when it is not that Issue's.
pub fn comments_from(saved: &Value, issues: &str, number: u64) -> Option<Comments> {
    let ok = saved.get("key") == Some(&serde_json::json!([issues, number])) && saved["fetched_at"].is_f64();
    let nodes = saved["comments"].as_array().filter(|_| ok)?;
    let list = nodes.iter().map(|n| {
        let body = n["body"].as_str().unwrap_or("").to_string();
        Comment {
            author: n["author"]["login"].as_str().unwrap_or("ghost").to_string(),
            created_at: n["createdAt"].as_str().unwrap_or("").to_string(),
            kind: kind(&body),
            body,
        }
    }).collect();
    Some(Comments {
        fetched_at: saved["fetched_at"].as_f64().unwrap_or(0.0),
        total: saved["total"].as_u64().unwrap_or(nodes.len() as u64),
        list,
    })
}

/// The comments last read from GitHub for this Issue, if any.
pub fn saved_comments(issues: &str, number: u64) -> Option<Comments> {
    let saved = fs::read(comments_path(issues, number)).ok().and_then(|b| serde_json::from_slice(&b).ok())?;
    comments_from(&saved, issues, number)
}

/// Runs `gh` with `args` and returns what it printed (read-only calls only). TASK_GH replaces `gh`, as in task-rs,
/// for a fake in a test. On failure, gh's last error line.
fn gh(args: &[String]) -> Result<Vec<u8>, String> {
    let gh = env::var("TASK_GH").unwrap_or_else(|_| "gh".into());
    let mut cmd = Command::new(gh);
    cmd.env("PATH", crate::data::child_path()); // where gh is when the app has no shell PATH (Homebrew, ~/.local/bin)
    cmd.args(args);
    let o = cmd.output().map_err(|e| format!("cannot run gh: {e}"))?;
    if !o.status.success() {
        let err = String::from_utf8_lossy(if o.stderr.is_empty() { &o.stdout } else { &o.stderr }).to_string();
        return Err(err.trim().lines().last().unwrap_or("gh failed").to_string());
    }
    Ok(o.stdout)
}

/// `gh api graphql` with a query (read only).
fn graphql(query: &str, vars: &[(&str, &str, bool)]) -> Result<Value, String> {
    let mut args: Vec<String> = vec!["api".into(), "graphql".into(), "-f".into(), format!("query={query}")];
    for (k, v, number) in vars {
        args.push(if *number { "-F" } else { "-f" }.into());
        args.push(format!("{k}={v}"));
    }
    let v: Value = serde_json::from_slice(&gh(&args)?).map_err(|e| format!("gh printed no JSON: {e}"))?;
    Ok(v["data"].clone())
}

/// Reads the Issue's comments from GitHub (one call, reads only) and saves them for the next time.
pub fn fetch_comments(issues: &str, number: u64) -> Result<Comments, String> {
    let (owner, name) = issues.split_once('/').unwrap_or((issues, ""));
    let fetched_at = now();
    let data = graphql(COMMENTS_QUERY, &[("owner", owner, false), ("name", name, false),
                                         ("number", &number.to_string(), true)])?;
    let comments = &data["repository"]["issue"]["comments"];
    let Some(nodes) = comments["nodes"].as_array() else { return Err(format!("no Issue {issues}#{number} on GitHub")) };
    let saved = serde_json::json!({"key": [issues, number], "fetched_at": fetched_at,
                                   "total": comments["totalCount"].as_u64().unwrap_or(nodes.len() as u64),
                                   "comments": nodes});
    let _ = write_atomic(&comments_path(issues, number), &saved.to_string()); // shown all the same
    comments_from(&saved, issues, number).ok_or_else(|| "unreadable comments".into())
}

fn write_atomic(path: &Path, text: &str) -> std::io::Result<()> {
    let tmp = path.with_extension(format!("json.{}.tmp", process::id()));
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir)?;
    }
    fs::write(&tmp, text).and_then(|_| fs::rename(&tmp, path)).inspect_err(|_| {
        let _ = fs::remove_file(&tmp);
    })
}

// ---------- the PR's changes: GitHub, read only ----------

/// One changed file of a PR.
#[derive(Clone, Debug, PartialEq)]
pub struct FileChange {
    pub path: String,
    pub additions: u64,
    pub deletions: u64,
}

/// How big a PR is: `gh pr view --json files,additions,deletions,changedFiles`. `files` can be shorter than
/// `changed_files` (gh lists at most the first 100); the view then says how many it shows.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct PrDiff {
    pub changed_files: u64,
    pub additions: u64,
    pub deletions: u64,
    pub files: Vec<FileChange>,
}

/// Reads gh's JSON (`{"additions", "deletions", "changedFiles", "files": [{"path", "additions", "deletions"}]}`).
/// Plain, so `cargo test` checks it: an error, not a guess, when it is not that shape.
pub fn parse_pr_diff(json: &[u8]) -> Result<PrDiff, String> {
    let v: Value = serde_json::from_slice(json).map_err(|e| format!("gh printed no JSON: {e}"))?;
    let num = |o: &Value, k: &str| o[k].as_u64().ok_or_else(|| format!("no \"{k}\" in gh's answer"));
    let files = match &v["files"] {
        Value::Null => vec![],
        Value::Array(list) => list.iter().map(|f| Ok(FileChange {
            path: f["path"].as_str().ok_or("a file without a path in gh's answer")?.to_string(),
            additions: num(f, "additions")?,
            deletions: num(f, "deletions")?,
        })).collect::<Result<_, String>>()?,
        _ => return Err("\"files\" in gh's answer is not a list".into()),
    };
    Ok(PrDiff { changed_files: num(&v, "changedFiles")?, additions: num(&v, "additions")?,
                deletions: num(&v, "deletions")?, files })
}

impl PrDiff {
    /// The one line the decision view's header shows: `3 files, +120 −40` (a minus sign, not a hyphen).
    pub fn summary(&self) -> String {
        let files = if self.changed_files == 1 { "file" } else { "files" };
        format!("{} {files}, +{} \u{2212}{}", self.changed_files, self.additions, self.deletions)
    }

    /// When gh listed fewer files than the PR changed (it lists at most 100): `the first 100 of 250`.
    pub fn listed(&self) -> Option<String> {
        ((self.files.len() as u64) < self.changed_files)
            .then(|| format!("the first {} of {}", self.files.len(), self.changed_files))
    }
}

/// Reads a PR's changed files and line counts from GitHub (one `gh pr view`, read only). `pr` is the PR's URL, so
/// it needs no repository checked out here.
pub fn fetch_pr_diff(pr: &str) -> Result<PrDiff, String> {
    let args = ["pr", "view", pr, "--json", "files,additions,deletions,changedFiles"].map(String::from);
    parse_pr_diff(&gh(&args)?)
}

// ---------- the Please review ticks: this machine only, per task and per report ----------

/// Where the ticks live. Never sent anywhere.
pub fn checks_path() -> PathBuf {
    state("task-gpui/checks.json")
}

/// The ticked items of this task's report `report` (its comment's time). A tick is the item's text, so a tick never
/// moves to another item. A newer report starts with none.
pub fn load_checks(path: &Path, task: &str, report: &str) -> BTreeSet<String> {
    let all: Value = fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok()).unwrap_or(Value::Null);
    let entry = &all[task];
    if entry["report"].as_str() != Some(report) {
        return BTreeSet::new();
    }
    entry["checked"].as_array().map(|a| a.iter().filter_map(Value::as_str).map(String::from).collect())
        .unwrap_or_default()
}

/// Saves this task's ticks for `report`, replacing the task's ticks of an older report; other tasks are kept.
pub fn save_checks(path: &Path, task: &str, report: &str, checked: &BTreeSet<String>) -> Result<(), String> {
    let mut all: Value = fs::read(path).ok().and_then(|b| serde_json::from_slice(&b).ok())
        .filter(Value::is_object).unwrap_or_else(|| serde_json::json!({}));
    all[task] = serde_json::json!({"report": report, "checked": checked});
    write_atomic(path, &serde_json::to_string_pretty(&all).unwrap_or_default()).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    const NEW: &str = "<!-- task-hub report -->

## Report

### Summary

- Decide: should an empty name block saving? Today it does.
- People filling in the signup form now see which field is missing.

### How to check it yourself

1. Open the signup page, leave the name empty and press Send: a red line under Name says it is required

### Details

`forms/signup.py`: added the check.

```markdown
## Blocked
not a real heading: inside a fence
```

## Please review

- `forms/signup.py` `validate`: the empty-name rule.
  - It also trims spaces.
- The error text is English only.

- Learning route:
  - Question: how is a missing field found?
  - Entry point: `forms/signup.py` `validate`

## Automated review

<!-- task-hub review: {\"verdict\": \"needs changes\", \"blocking\": 2, \"minor\": 1, \"mode\": \"goldfish\", \"attempt\": 1, \"scope\": \"full\"} -->
Verdict: needs changes

Two findings.

PR: https://github.com/you/app/pull/41
";

    #[test]
    fn new_format() {
        let r = parse(NEW);
        assert_eq!(r.blocked, "");
        assert!(r.summary.starts_with("- Decide: should an empty name"));
        assert!(r.how_to_check.starts_with("1. Open the signup page"));
        assert!(r.details.contains("added the check") && r.details.contains("## Blocked\nnot a real heading"));
        assert_eq!(r.review, vec![
            "`forms/signup.py` `validate`: the empty-name rule.\n\n- It also trims spaces.".to_string(),
            "The error text is English only.".to_string(),
        ]);
        assert!(r.learning_route.starts_with("- Question: how is a missing field found?"));
        assert_eq!(r.verdict, Some(Verdict { verdict: "needs changes".into(), blocking: Some(2), minor: Some(1),
                                             mode: "goldfish".into(), attempt: Some(1) }));
        assert!(r.automated_review.contains("Two findings."));
        assert_eq!(r.pr, "https://github.com/you/app/pull/41");
    }

    #[test]
    fn old_format_without_how_to_check() {
        // before card 1: no How to check it yourself; and older still: no ### at all, a plain Verdict line
        let r = parse("<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- What you did: x\n\n### Details\n\nd\n\n## Please review\n\n- one\n");
        assert_eq!((r.summary.as_str(), r.how_to_check.as_str(), r.details.as_str()), ("- What you did: x", "", "d"));
        assert_eq!(r.review, vec!["one".to_string()]);
        assert_eq!(r.learning_route, "");

        let r = parse("<!-- task-hub report -->\n\n## Report\n\nDid the thing.\nAll tests pass.\n\n## Please review\n\nCheck a.py.\n\nCheck b.py.\n\n## Automated review\n\nVerdict: pass\n\nPR: https://x/pull/1");
        assert_eq!(r.summary, "Did the thing.\nAll tests pass.");
        assert_eq!((r.how_to_check.as_str(), r.details.as_str()), ("", ""));
        assert_eq!(r.review, vec!["Check a.py.".to_string(), "Check b.py.".to_string()]);
        assert_eq!(r.verdict, Some(Verdict { verdict: "pass".into(), ..Default::default() }));
        assert_eq!(r.pr, "https://x/pull/1");
    }

    #[test]
    fn blocked() {
        // task-hub's own stop: only Blocked
        let r = parse("<!-- task-hub report -->\n\n## Blocked\n\nagent exited without a report (exit 1), see `task log 25`\n");
        assert_eq!(r.blocked, "agent exited without a report (exit 1), see `task log 25`");
        assert_eq!(r, Report { blocked: r.blocked.clone(), ..Default::default() });

        // the agent's: Blocked first, then the report
        let r = parse("<!-- task-hub report -->\n\n## Blocked\n\nNeed the Stripe test key.\n\n## Report\n\n### Summary\n\n- Stopped.\n\n## Please review\n\n- nothing\n\nPR: https://x/pull/2\n");
        assert_eq!((r.blocked.as_str(), r.summary.as_str(), r.pr.as_str()), ("Need the Stripe test key.", "- Stopped.", "https://x/pull/2"));
    }

    #[test]
    fn japanese() {
        let r = parse("<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- 保存の前に、必須の欄を確かめるようにした。\n\n### How to check it yourself\n\n1. 申し込みの画面で名前を空にして送る: 「名前は必須です」と赤く出る\n\n### Details\n\n`フォーム.py` を直した。\n\n## Please review\n\n- 空の名前を誤りにするかどうか(今は誤り)\n  - 空白だけの名前も同じ\n- Learning route:\n  - Question: 欠けた欄はどう見つかるか\n\n## Automated review\n\n<!-- task-hub review: {\"verdict\": \"pass\", \"blocking\": 0, \"minor\": 3, \"mode\": \"agent\", \"attempt\": 2} -->\nVerdict: pass\n");
        assert_eq!(r.summary, "- 保存の前に、必須の欄を確かめるようにした。");
        assert_eq!(r.how_to_check, "1. 申し込みの画面で名前を空にして送る: 「名前は必須です」と赤く出る");
        assert_eq!(r.details, "`フォーム.py` を直した。");
        assert_eq!(r.review, vec!["空の名前を誤りにするかどうか(今は誤り)\n\n- 空白だけの名前も同じ".to_string()]);
        assert_eq!(r.learning_route, "- Question: 欠けた欄はどう見つかるか");
        assert_eq!(r.verdict.as_ref().map(|v| (v.blocking, v.minor)), Some((Some(0), Some(3))));
    }

    #[test]
    fn unknown_headings_go_to_details() {
        let r = parse("<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- s\n\n### Notes\n\nn\n\n## Extra\n\ne\n");
        assert_eq!(r.details, "#### Notes\n\nn\n\n#### Extra\n\ne");
    }

    #[test]
    fn comments_and_latest_report() {
        let saved = serde_json::json!({"key": ["o/r", 7], "fetched_at": 1.0, "total": 3, "comments": [
            {"author": {"login": "joka"}, "createdAt": "2026-11-01T00:00:00Z", "body": "<!-- task-hub report -->\n\n## Blocked\n\nold"},
            {"author": null, "createdAt": "2026-11-02T00:00:00Z", "body": "Please add the key."},
            {"author": {"login": "joka"}, "createdAt": "2026-11-03T00:00:00Z", "body": "\n<!-- task-hub report -->\n\n## Report\n\nnew"},
        ]});
        let c = comments_from(&saved, "o/r", 7).unwrap();
        assert_eq!(c.list.iter().map(|c| c.kind).collect::<Vec<_>>(), vec![Kind::Report, Kind::Human, Kind::Report]);
        assert_eq!(c.list[1].author, "ghost");
        assert_eq!(c.latest_report().unwrap().created_at, "2026-11-03T00:00:00Z");
        assert!(comments_from(&saved, "o/r", 8).is_none(), "another Issue's file is not this one's");
    }

    #[test]
    fn a_pr_diff() {
        let json = br#"{"additions": 120, "changedFiles": 3, "deletions": 40, "files": [
            {"path": "gpui/src/main.rs", "additions": 100, "deletions": 30, "changeType": "MODIFIED"},
            {"path": "gpui/README.md", "additions": 20, "deletions": 0},
            {"path": "old.txt", "additions": 0, "deletions": 10}]}"#;
        let d = parse_pr_diff(json).unwrap();
        assert_eq!((d.changed_files, d.additions, d.deletions), (3, 120, 40));
        assert_eq!(d.files[0], FileChange { path: "gpui/src/main.rs".into(), additions: 100, deletions: 30 });
        assert_eq!(d.files.iter().map(|f| f.path.as_str()).collect::<Vec<_>>(),
                   ["gpui/src/main.rs", "gpui/README.md", "old.txt"]);
        assert_eq!(d.summary(), "3 files, +120 \u{2212}40");
        assert_eq!(d.listed(), None, "every file is listed");
        let one = PrDiff { changed_files: 1, additions: 2, deletions: 0, files: vec![] };
        assert_eq!(one.summary(), "1 file, +2 \u{2212}0");
        assert_eq!(one.listed().as_deref(), Some("the first 0 of 1"));
    }

    #[test]
    fn a_pr_diff_with_no_files() {
        let d = parse_pr_diff(br#"{"additions": 0, "changedFiles": 0, "deletions": 0, "files": []}"#).unwrap();
        assert_eq!(d, PrDiff::default());
        assert_eq!(d.summary(), "0 files, +0 \u{2212}0");
        // gh leaves "files" out when asked only for the counts: still no files, not an error
        assert_eq!(parse_pr_diff(br#"{"additions": 0, "changedFiles": 0, "deletions": 0}"#).unwrap(), PrDiff::default());
    }

    #[test]
    fn a_broken_pr_diff_is_an_error() {
        assert!(parse_pr_diff(b"").unwrap_err().starts_with("gh printed no JSON"));
        assert!(parse_pr_diff(b"{\"additions\": 1,").unwrap_err().starts_with("gh printed no JSON"));
        assert!(parse_pr_diff(b"[]").unwrap_err().contains("changedFiles"));
        assert!(parse_pr_diff(br#"{"additions": 1, "changedFiles": 1, "deletions": 0, "files": [{"additions": 1}]}"#)
            .unwrap_err().contains("path"));
        assert!(parse_pr_diff(br#"{"additions": 1, "changedFiles": 1, "deletions": 0, "files": "x"}"#)
            .unwrap_err().contains("not a list"));
    }

    #[test]
    fn checklist_persistence() {
        let dir = env::temp_dir().join(format!("task-gpui-checks-{}", process::id()));
        let path = dir.join("checks.json");
        let _ = fs::remove_dir_all(&dir);
        assert!(load_checks(&path, "o/r#7", "t1").is_empty(), "no file: nothing ticked");

        let ticked: BTreeSet<String> = ["one".to_string(), "二つ目".to_string()].into();
        save_checks(&path, "o/r#7", "t1", &ticked).unwrap();
        save_checks(&path, "o/r#8", "t9", &["other".to_string()].into()).unwrap();
        assert_eq!(load_checks(&path, "o/r#7", "t1"), ticked, "read back");
        assert!(load_checks(&path, "o/r#7", "t2").is_empty(), "a newer report starts unticked");

        save_checks(&path, "o/r#7", "t2", &["three".to_string()].into()).unwrap();
        assert_eq!(load_checks(&path, "o/r#7", "t2"), ["three".to_string()].into());
        assert!(load_checks(&path, "o/r#7", "t1").is_empty(), "the older report's ticks are replaced");
        assert_eq!(load_checks(&path, "o/r#8", "t9"), ["other".to_string()].into(), "other tasks are kept");

        fs::write(&path, "not json").unwrap();
        assert!(load_checks(&path, "o/r#7", "t2").is_empty(), "a broken file reads as nothing ticked");
        save_checks(&path, "o/r#7", "t2", &ticked).unwrap();
        assert_eq!(load_checks(&path, "o/r#7", "t2"), ticked, "and is replaced on the next tick");
        let _ = fs::remove_dir_all(&dir);
    }
}
