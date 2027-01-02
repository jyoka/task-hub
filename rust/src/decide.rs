//! The head of `task-rs list`: the cards that wait for a decision, as bin/task's decide_lines, next_step and
//! review_findings write them. Only local files: the board and events.jsonl.

use super::{epoch, events_text, text, Task, STATUSES};
use serde_json::Value;
use std::collections::HashMap;
use unicode_width::UnicodeWidthChar;

const DECIDE_CELLS: usize = 150; // one card's row, as bin/task's

/// {task id: its newest Status event on this machine}. A last line still being written is left out.
pub fn newest_status_events() -> HashMap<String, Value> {
    newest_of(&events_text())
}

fn newest_of(events: &str) -> HashMap<String, Value> {
    let whole = &events[..events.rfind('\n').map_or(0, |at| at + 1)];
    whole.split('\n').filter_map(|line| serde_json::from_str::<Value>(line).ok())
        .filter(|e| STATUSES.contains(&text(e, "event").as_str()))
        .filter_map(|e| Some((e.get("id")?.as_str()?.to_string(), e))).collect()
}

/// Each card's Review field with what its review found, when that review gave the verdict the field has.
pub fn review_findings(board: &mut [Task], newest: &HashMap<String, Value>) {
    for t in board.iter_mut().filter(|t| !t.review.is_empty()) {
        let Some(digest) = newest.get(&t.id).and_then(|e| e.get("digest")) else { continue };
        let findings = text(digest, "findings");
        if !findings.is_empty() && text(digest, "verdict") == t.review {
            t.review += &format!(" ({})", findings.split(" (").next().unwrap_or(""));
        }
    }
}

/// What to do about a Blocked whose next step is known (bin/task's LOGGED_OUT and NO_BALANCE), or "".
fn next_step(reason: &str) -> String {
    if let Some(agent) = logged_out(reason) {
        return format!("{agent} is not logged in: log in, then start it again");
    }
    match reason.strip_prefix("not enough balance on ").and_then(|rest| rest.split_once(' ')) {
        Some((name, _)) if !name.is_empty() => format!("not enough balance on {name}: add credit, then start it again"),
        _ => String::new(),
    }
}

/// The agent of `agent "<name>" is not ready: `<command>` exited <n>: <words that say it is logged out>`, in any case.
fn logged_out(reason: &str) -> Option<&str> {
    const SAYS: [&str; 11] = ["not logged in", "not signed in", "logged out", "login", "log in", "sign in",
                              "loggedin\": false", "loggedin\":false", "loggedin: false", "loggedin:false",
                              "not authenticated"];
    let lower = reason.to_ascii_lowercase(); // as long as reason, byte for byte
    lower.match_indices("agent \"").find_map(|(at, open)| {
        let from = at + open.len();
        let to = from + lower[from..].find('"')?;
        let line = lower[to..].strip_prefix("\" is not ready: `")?.split('\n').next()?;
        let said = line.match_indices("` exited ").any(|(i, exited)| {
            let rest = &line[i + exited.len()..];
            let words = rest.trim_start_matches(|c: char| c.is_ascii_digit());
            words.len() < rest.len() && words.strip_prefix(": ").is_some_and(|w| SAYS.iter().any(|s| w.contains(s)))
        });
        (to > from && said).then(|| &reason[from..to])
    })
}

/// s as one line of at most limit terminal cells, without control characters (nor the common invisible ones).
fn clip_cells(s: &str, limit: usize) -> String {
    let blank = |c: char| c.is_control() || matches!(c, '\u{ad}' | '\u{200b}'..='\u{200f}' | '\u{202a}'..='\u{202e}'
                                                     | '\u{2060}'..='\u{206f}' | '\u{feff}' | '\u{e000}'..='\u{f8ff}');
    let s: String = s.chars().map(|c| if blank(c) { ' ' } else { c }).collect();
    let s = s.split_whitespace().collect::<Vec<_>>().join(" ");
    let width = |c: char| c.width().unwrap_or(0);
    if s.chars().map(width).sum::<usize>() <= limit {
        return s;
    }
    let mut used = 0;
    let kept: String = s.chars().take_while(|c| {
        used += width(*c);
        used + 3 <= limit
    }).collect();
    format!("{}...", kept.trim_end())
}

fn waited(seconds: f64) -> String {
    let s = seconds.max(0.0) as u64;
    match s {
        0..=59 => "less than a min".into(),
        60..=3599 => format!("{} min", s / 60),
        3600..=172799 => format!("{} h", s / 3600),
        _ => format!("{} days", s / 86400),
    }
}

/// In review and Blocked cards, the longest wait first, each with its verdict or reason. A card whose newest event
/// here is not the column it is in has no known wait and comes last.
pub fn decide_lines(board: &[Task], newest: &HashMap<String, Value>, now: f64) -> Vec<String> {
    let backlog = board.iter().filter(|t| t.status == "Backlog").count();
    let mut rows: Vec<(Option<f64>, &Task, String)> = board.iter()
        .filter(|t| t.status == "In review" || t.status == "Blocked").map(|t| {
            let e = newest.get(&t.id).filter(|e| text(e, "event") == t.status).unwrap_or(&Value::Null);
            let digest = &e["digest"];
            let what = if t.status == "Blocked" {
                let reason = Some(text(e, "reason")).filter(|r| !r.is_empty()).unwrap_or_else(|| text(digest, "reason"));
                Some(next_step(&reason)).filter(|s| !s.is_empty()).unwrap_or(reason)
            } else {
                text(digest, "verdict")
            };
            (epoch(&text(e, "time")), t, what)
        }).collect();
    let mut lines = vec![];
    if rows.is_empty() {
        lines.push("decide today: 0, nothing waits for your decision".to_string());
    } else {
        lines.push(format!("decide today: {}", rows.len()));
    }
    rows.sort_by(|(a, t, _), (b, u, _)| a.is_none().cmp(&b.is_none())
        .then(a.unwrap_or(0.0).total_cmp(&b.unwrap_or(0.0)))
        .then((t.status != "Blocked").cmp(&(u.status != "Blocked"))));
    let wide = rows.iter().map(|(_, t, _)| t.id.len()).max().unwrap_or(0);
    for (n, (since, t, what)) in rows.iter().enumerate() {
        let head = format!(" {}. #{:<wide$} {:<9}  ", n + 1, t.id, t.status);
        let wait = since.map_or("waiting time unknown".to_string(), |at| format!("waiting {}", waited(now - at)));
        let what = clip_cells(what, DECIDE_CELLS - head.len() - wait.len() - 2);
        let end = if t.status == "Blocked" { ";" } else { "," };
        lines.push(if what.is_empty() { format!("{head}{wait}") } else { format!("{head}{what}{end} {wait}") });
    }
    if backlog > 0 {
        lines.push(format!("also: Backlog {backlog} (start them when you like)"));
    }
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The table that also holds bin/task, the mod and the Kiro extension to the same next steps.
    #[test]
    fn next_steps_are_bin_tasks() {
        let file = include_str!("../../claude/task-board/hooks/next-step.cases.ts");
        let cases: Vec<Value> = serde_json::from_str(file.split_once("CASES =\n").unwrap().1).unwrap();
        assert!(!cases.is_empty());
        for case in cases {
            assert_eq!(next_step(&text(&case, "reason")), text(&case, "en"), "{case}");
        }
    }

    /// Made with bin/task's clip_cells and waited on these very values.
    #[test]
    fn long_reasons_and_waits_are_cut_as_bin_task_cuts_them() {
        assert_eq!(clip_cells(" a\n b\tc ", 20), "a b c");
        assert_eq!(clip_cells("日本語の長い理由", 11), "日本語の...");
        assert_eq!(clip_cells("abc defgh", 7), "abc...");
        for (s, shown) in [(-5.0, "less than a min"), (60.0, "1 min"), (3600.0, "1 h"), (172799.0, "47 h"), (172800.0, "2 days")] {
            assert_eq!(waited(s), shown);
        }
    }

    #[test]
    fn a_line_still_being_written_and_other_events_are_left_out() {
        let newest = newest_of("{\"id\":\"1\",\"event\":\"Blocked\"}\n{\"id\":\"1\",\"event\":\"replan\"}\nbroken\n{\"id\":\"2\",\"event\":\"Done\"}");
        assert_eq!(newest.len(), 1);
        assert_eq!(text(&newest["1"], "event"), "Blocked");
    }
}
