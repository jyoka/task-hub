//! Whether a card moves by itself, for the TUI's details and `list`'s pre_start_check column: autopilot and the
//! pre-start check, read as bin/task reads them (docs/autopilot.md, docs/task-format.md). Only local files: config.ini,
//! the Goal on the local board, and readiness.json, where bin/task keeps the last verdict it read of each card. The
//! board's copy has no Pre-start check field and no labels: bin/task's ITEMS_QUERY, which writes it every minute, does
//! not ask for them. As in bin/task, the code and that file keep the earlier name, readiness.

use super::{config_values, read_json, state, text, try_board_config, Task};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const READINESS_MODES: [&str; 3] = ["off", "warn", "require"];
// bin/task's READINESS_KEYS and READINESS_LINES: the name, then the earlier one that still works. In [runner] the first
// that is set counts, on lines of the Goal the stricter
const READINESS_KEYS: [&str; 2] = ["pre_start_check", "readiness"];
const READINESS_LINES: [&str; 2] = ["pre-start check", "readiness"];
// [runner] pre_start_check left out, as the task asks. bin/task's own default is warn (READINESS_DEFAULT), so the line
// says that nothing was set rather than only `off`
const READINESS_UNSET: &str = "off";
const READINESS_DEFAULT: &str = "warn"; // bin/task's, for `list`, which prints what `task list` prints

/// One letter, as Python's re.IGNORECASE compares it in bin/task's patterns.
fn fold(c: char) -> char {
    match c {
        'İ' | 'ı' => 'i',
        'ſ' => 's',
        'K' => 'k',
        c => c.to_ascii_lowercase(),
    }
}

fn after_word<'a>(s: &'a str, word: &str) -> Option<&'a str> {
    let mut chars = s.chars();
    word.chars().all(|w| chars.next().map(fold) == Some(w)).then(|| chars.as_str())
}

/// The value of one line of the Goal if it is `<key>: <value>`: bin/task's AUTOPILOT_OFF (wide false) and
/// GOAL_SETTING (wide true: a full-width colon, and a full-width space after the colon, count too).
/// `^[ \t]*(?:[-*+][ \t]+)?[*_`]*key[*_`]*[:：][*_`]*[ \t\u3000]*[*_`]*(values)[*_`]*\.?[*_`]*[ \t]*$`
fn line_value(line: &str, key: &str, values: &[&'static str], wide: bool) -> Option<&'static str> {
    let marks = |s: &'_ str| -> usize { s.len() - s.trim_start_matches(['*', '_', '`']).len() };
    let blank = |s: &'_ str| -> usize { s.len() - s.trim_start_matches([' ', '\t']).len() };
    let gap = |s: &'_ str| -> usize {
        s.len() - if wide { s.trim_start_matches([' ', '\t', '\u{3000}']) } else { s.trim_start_matches([' ', '\t']) }.len()
    };
    let mut rest = &line[blank(line)..];
    if let Some(after) = rest.strip_prefix(['-', '*', '+']) {
        if blank(after) > 0 { // `* x` is a list item, `*x*` is emphasis
            rest = &after[blank(after)..];
        }
    }
    rest = after_word(&rest[marks(rest)..], key)?;
    rest = &rest[marks(rest)..];
    rest = rest.strip_prefix(':').or_else(|| if wide { rest.strip_prefix('：') } else { None })?;
    rest = &rest[marks(rest)..];
    rest = &rest[gap(rest)..];
    rest = &rest[marks(rest)..];
    values.iter().copied().find(|value| {
        after_word(rest, value).is_some_and(|end| {
            let end = &end[marks(end)..];
            let end = end.strip_prefix('.').unwrap_or(end);
            let end = &end[marks(end)..];
            blank(end) == end.len()
        })
    })
}

/// The Goal's first `<key>: <value>` line outside fenced code (bin/task's goal_setting and without_fences). Split at
/// \n only, as `^` and `$` do in bin/task: a line that ends in \r (CRLF) is no such line there, so it is none here
/// either.
fn goal_setting(body: &str, key: &str, values: &[&'static str]) -> Option<&'static str> {
    without_fences(body).into_iter().find_map(|line| line_value(line, key, values, true))
}

fn rank(mode: &str) -> Option<usize> {
    READINESS_MODES.iter().position(|m| *m == mode)
}

/// The mode the Goal asks for itself, the stricter of its lines: bin/task's goal_readiness.
fn goal_readiness(body: &str) -> Option<&'static str> {
    READINESS_LINES.iter().filter_map(|key| goal_setting(body, key, &READINESS_MODES)).max_by_key(|m| rank(m))
}

/// The Goal's `Autopilot: off` line: bin/task's AUTOPILOT_OFF, which reads fenced code too (stopping is the safe way).
fn autopilot_off(body: &str) -> bool {
    body.split('\n').any(|line| line_value(line, "autopilot", &["off"], false).is_some())
}

/// A fence line: at most 3 spaces, then 3 or more ` or ~. Its character, its length, and what follows.
fn fence(line: &str) -> Option<(char, usize, &str)> {
    let rest = line.trim_start_matches(' ');
    if line.len() - rest.len() > 3 {
        return None;
    }
    let c = rest.chars().next().filter(|c| *c == '`' || *c == '~')?;
    let n = rest.len() - rest.trim_start_matches(c).len();
    (n >= 3).then(|| (c, n, &rest[n..]))
}

/// The lines of text outside its fenced code blocks, as bin/task's without_fences (CommonMark): a fence closes at a
/// line of at least as many of its character and nothing else, or at the end of the text.
fn without_fences(text: &str) -> Vec<&str> {
    let (mut kept, mut open) = (Vec::new(), None::<(char, usize)>);
    for line in text.split('\n') {
        match (open, fence(line)) {
            (Some((c, n)), Some((d, m, rest))) if d == c && m >= n && rest.trim().is_empty() => open = None,
            (Some(_), _) => {}
            (None, Some((c, n, rest))) if !(c == '`' && rest.contains('`')) => open = Some((c, n)),
            (None, _) => kept.push(line),
        }
    }
    kept
}

/// FIPS 180-4. By hand because the only use is goal_hash, and task-rs adds no dependency for it.
fn sha256(data: &[u8]) -> [u8; 32] {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2];
    let mut h: [u32; 8] = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    let mut message = data.to_vec();
    message.push(0x80);
    message.resize(message.len() + (64 - (message.len() + 8) % 64) % 64, 0);
    message.extend_from_slice(&(data.len() as u64 * 8).to_be_bytes());
    for block in message.chunks_exact(64) {
        let mut w = [0u32; 64];
        for (i, word) in block.chunks_exact(4).enumerate() {
            w[i] = u32::from_be_bytes([word[0], word[1], word[2], word[3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let mut v = h;
        for i in 0..64 {
            let s1 = v[4].rotate_right(6) ^ v[4].rotate_right(11) ^ v[4].rotate_right(25);
            let ch = (v[4] & v[5]) ^ (!v[4] & v[6]);
            let t1 = v[7].wrapping_add(s1).wrapping_add(ch).wrapping_add(K[i]).wrapping_add(w[i]);
            let s0 = v[0].rotate_right(2) ^ v[0].rotate_right(13) ^ v[0].rotate_right(22);
            let maj = (v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]);
            let t2 = s0.wrapping_add(maj);
            v = [t1.wrapping_add(t2), v[0], v[1], v[2], v[3].wrapping_add(t1), v[4], v[5], v[6]];
        }
        for (a, b) in h.iter_mut().zip(v) {
            *a = a.wrapping_add(b);
        }
    }
    let mut out = [0u8; 32];
    for (bytes, word) in out.chunks_exact_mut(4).zip(h) {
        bytes.copy_from_slice(&word.to_be_bytes());
    }
    out
}

/// bin/task's goal_hash: which Goal a verdict was given for. Python's strip() also takes \x1c to \x1f as blank.
fn goal_hash(body: &str) -> String {
    let body = body.replace("\r\n", "\n");
    let body = body.trim_matches(|c: char| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c));
    sha256(body.as_bytes())[..8].iter().map(|b| format!("{b:02x}")).collect()
}

/// What the Details pane says of each card: the config and the verdicts, read again with the board.
pub struct Gate {
    repos: HashSet<String>,
    runner: String,
    runner_key: &'static str, // the name config.ini gives it, for a value that is none of the modes
    cards: Value,
}

impl Gate {
    pub fn load() -> Gate {
        let saved = read_json(&state("readiness.json"));
        let same_board = try_board_config().is_ok_and(|(owner, number, issues)| saved.get("key") == Some(&json!([owner, number, issues])));
        Gate::new(&config_values(), if same_board { saved["cards"].clone() } else { Value::Null })
    }

    fn new(config: &HashMap<(String, String), String>, cards: Value) -> Gate {
        let value = |section: &str, key: &str| config.get(&(section.to_string(), key.to_string())).cloned().unwrap_or_default();
        let mode = |key: &str| value("runner", key).trim().to_lowercase();
        let runner_key = READINESS_KEYS.into_iter().find(|key| !mode(key).is_empty()).unwrap_or(READINESS_KEYS[0]);
        Gate {
            repos: value("autopilot", "repos").split(|c: char| c == ',' || c.is_whitespace())
                .filter(|r| !r.is_empty()).map(str::to_lowercase).collect(),
            runner: mode(runner_key),
            runner_key,
            cards,
        }
    }

    /// The `autopilot` line: on or off, and why. Only what the Goal asks of the repo and the Goal: a card that has
    /// left Backlog also stays with the human (docs/autopilot.md).
    pub fn autopilot(&self, t: &Task) -> String {
        if autopilot_off(&t.body) {
            "off（Goal に Autopilot: off）".into()
        } else if self.repos.contains(&t.repo.to_lowercase()) {
            "on（[autopilot] repos にある）".into()
        } else {
            "off（repo が [autopilot] repos に無い）".into()
        }
    }

    /// bin/task's readiness_gate, read only: fills the readiness of each Ready card and of the Backlog cards of
    /// autopilot's repos, and with require says in waits_for why one waits. Whether `list` shows the column.
    pub fn list(&self, board: &mut [Task]) -> Result<bool, String> {
        let runner = if self.runner.is_empty() { READINESS_DEFAULT } else { self.runner.as_str() };
        let least = rank(runner).ok_or(format!("[runner] {} must be off, warn or require; got '{runner}'", self.runner_key))?;
        let mut shown = false;
        for t in board {
            let mode = goal_readiness(&t.body).and_then(rank).unwrap_or(least).max(least);
            shown |= READINESS_MODES[mode] != "off";
            let gated = t.status == "Ready" || (t.status == "Backlog" && self.repos.contains(&t.repo.to_lowercase()));
            if !gated || READINESS_MODES[mode] == "off" {
                continue;
            }
            t.readiness = self.readiness_of(t);
            let why = match t.readiness.as_str() {
                "GO" | "research" => continue,
                "NO-GO" => "its Goal got NO-GO",
                "blocked" => "its last check was blocked",
                "goal changed" => "its Goal changed since its last check",
                "not checked" => "its Goal was never checked",
                _ => "its pre-start check was not read on this machine yet",
            };
            if READINESS_MODES[mode] == "require" {
                let sep = if t.waits_for.is_empty() { "" } else { ", " };
                t.waits_for += &format!("{sep}pre-start check: {why} (`task check {}`)", t.id);
            }
        }
        Ok(shown)
    }

    /// bin/task's readiness_of, in the words `task list` shows (READINESS_SHOWN).
    fn readiness_of(&self, t: &Task) -> String {
        let entry = &self.cards[t.id.as_str()];
        let verdict = text(entry, "verdict");
        if entry.as_object().map_or(true, |e| e.is_empty()) {
            "unknown".into()
        } else if entry["research"].as_bool().unwrap_or(false) {
            "research".into()
        } else if verdict.is_empty() {
            "not checked".into()
        } else if text(entry, "hash") == goal_hash(&t.body) {
            verdict
        } else {
            "goal changed".into()
        }
    }

    /// The `pre-start check` line: the mode (the stricter of the Goal's lines and [runner] pre_start_check, else off:
    /// bin/task's card_readiness, where a line only tightens the gate) and the verdict, in `list`'s words.
    pub fn readiness(&self, t: &Task) -> String {
        let verdict = self.readiness_of(t);
        if t.research || verdict == "research" {
            return "対象外（--research のカード）".into();
        }
        let goal = goal_readiness(&t.body);
        let runner = if self.runner.is_empty() { READINESS_UNSET } else { self.runner.as_str() };
        let mode = match (goal, rank(runner)) {
            (Some(g), Some(r)) => READINESS_MODES[rank(g).unwrap_or(0).max(r)],
            (Some(g), None) => g,
            (None, _) => runner,
        };
        let why = match mode {
            "require" | "warn" if verdict == "GO" => "GO があるので始められる",
            "require" => "task check で GO が要る",
            "warn" => "GO がなくても始まる",
            "off" if goal.is_none() && self.runner.is_empty() => "Goal にも [runner] にも指定なし",
            "off" => "門を使わない",
            _ => return format!("{mode}・{verdict}（[runner] {} は off、warn、require のどれか）", self.runner_key),
        };
        format!("{mode}・{verdict}（{why}）")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ini_values;

    fn card(id: &str, repo: &str, body: &str) -> Task {
        let s = String::new;
        Task { id: id.into(), url: s(), body: body.into(), base: s(), worktree: s(), pr: s(), log: s(), started: s(),
               num: 5, title: s(), updated: s(), status: s(), repo: repo.into(), agent: s(), stage: s(), running: false,
               research: false, waits_for: s(), readiness: s(), review: s() }
    }

    fn gate(config: &str, cards: Value) -> Gate {
        Gate::new(&ini_values(config), cards)
    }

    const REPOS: &str = "[autopilot]\nrepos = you/app, Other/Thing\n";

    #[test]
    fn autopilot_is_on_when_the_repo_is_listed_and_the_goal_has_no_off_line() {
        let g = gate(REPOS, Value::Null);
        assert_eq!(g.autopilot(&card("5", "you/app", "### Goal\nsomething")), "on（[autopilot] repos にある）");
        // the repo, in any case, either side
        assert_eq!(g.autopilot(&card("5", "YOU/APP", "")), "on（[autopilot] repos にある）");
        assert_eq!(g.autopilot(&card("5", "other/thing", "")), "on（[autopilot] repos にある）");
    }

    #[test]
    fn autopilot_is_off_by_a_line_of_the_goal() {
        let g = gate(REPOS, Value::Null);
        assert_eq!(g.autopilot(&card("5", "you/app", "### Goal\n- **Autopilot: off**\nmore")), "off（Goal に Autopilot: off）");
    }

    #[test]
    fn autopilot_is_off_when_the_repo_is_not_listed() {
        for config in [REPOS, "[autopilot]\nrepos =\n", "[board]\nproject = a/1\n", ""] {
            let g = gate(config, Value::Null);
            assert_eq!(g.autopilot(&card("5", "you/elsewhere", "")), "off（repo が [autopilot] repos に無い）");
            assert_eq!(g.autopilot(&card("5", "", "")), "off（repo が [autopilot] repos に無い）");
        }
    }

    #[test]
    fn repos_are_read_as_bin_task_reads_them() {
        // separated by spaces, on the next line, with a comment: configparser's multi-line value, and `[,\s]+`
        let g = gate("[autopilot]\nrepos = a/one b/two, ; the rest\n  ; a comment\n\n  c/three,d/four\nother = x/y\n", Value::Null);
        for repo in ["a/one", "b/two", "c/three", "D/Four"] {
            assert!(g.autopilot(&card("5", repo, "")).starts_with("on"), "{repo}");
        }
        assert!(g.autopilot(&card("5", "x/y", "")).starts_with("off"));
        // the same name in another section is not [autopilot]'s
        assert!(gate("[share]\nrepos = a/one\n", Value::Null).autopilot(&card("5", "a/one", "")).starts_with("off"));
    }

    #[test]
    fn the_config_is_read_by_section_with_comments_and_more_lines() {
        let values = ini_values("\u{feff}[board]\nrepos = not/this\n[autopilot]\nRepos = a/b, C/d ; a note\n  e/f # another\n  ; only a note\n\nother = 1\n[runner]\nreadiness=Require\n");
        let value = |section: &str, name: &str| values[&(section.to_string(), name.to_string())].as_str();
        assert_eq!(value("autopilot", "repos"), "a/b, C/d\ne/f");
        assert_eq!(value("autopilot", "other"), "1");
        assert_eq!(value("board", "repos"), "not/this");
        assert_eq!(value("runner", "readiness"), "Require");
    }

    /// What bin/task's AUTOPILOT_OFF says of each: made with `re.search` on these very strings.
    #[test]
    fn the_autopilot_off_line_is_seen_as_bin_task_sees_it() {
        for body in ["Autopilot: off", "autopilot: OFF", "  \tAutopilot: off \t", "- Autopilot: off", "* Autopilot: off",
                     "+ Autopilot: off", "-   **Autopilot: off**", "- **Autopilot: off**", "**Autopilot: off**",
                     "**Autopilot**: off", "*Autopilot*: *off*", "_Autopilot: off_", "`Autopilot: off`", "Autopilot: off.",
                     "**Autopilot: off.**", "**Autopilot: off**.", "Autopilot:off", "Autopilot:   off",
                     "* *Autopilot: off*", "text\nAutopilot: off\nmore", "autop\u{131}lot: off", "AUTOP\u{130}LOT: OFF",
                     "  AUTOPILOT:OFF\t", "**Autopilot**: **off**.", "\tAUTOPILOT:\t_off_ ", "- `Autopilot: off`."] {
            assert!(autopilot_off(body), "{body:?} should be the line");
        }
        for body in ["Autopilot: on", "Autopilot off", "Autopilot : off", "Autopilot: off now", "Autopilot: off..",
                     "Autopilot: off\r\nmore", "x\rAutopilot: off", "-Autopilot: off", "** Autopilot: off",
                     "1. Autopilot: off", "> Autopilot: off", "Autopilot:\u{3000}off", "see Autopilot: off",
                     "Autopilot: off is the line", "Autopilot: off please", "x\r\nAutopilot: off\r\ny",
                     "オートパイロット: off", ""] {
            assert!(!autopilot_off(body), "{body:?} should not be the line");
        }
    }

    /// What bin/task's GOAL_SETTING says of each: made with `re.search` on these very strings.
    #[test]
    fn the_readiness_line_is_seen_as_bin_task_sees_it() {
        for (body, value) in [("Readiness: require", Some("require")), ("- **Readiness: REQUIRE**.", Some("require")),
                              ("readiness: warn", Some("warn")), ("Readiness: off", Some("off")),
                              ("Readiness: maybe", None), ("Readiness: maybe\nReadiness: warn", Some("warn")),
                              ("Readiness: warn\nReadiness: require", Some("warn")), ("Readiness:require", Some("require")),
                              ("Readiness: required", None), ("Readiness: require\r\n", None), ("", None),
                              ("Readiness：require", Some("require")), ("Readiness:\u{3000}warn", Some("warn")),
                              ("```\nReadiness: off\n```\nReadiness: warn", Some("warn")),
                              ("```x``` is inline code\nReadiness: require", Some("require")),
                              ("````md\n```\nReadiness: off\n```\n````\nReadiness: require", Some("require")),
                              ("~~~\nReadiness: require\n~~~\nok", None), ("```\nnever closed\nReadiness: require", None),
                              ("    ```\nReadiness: require", Some("require")),
                              ("- a\n  ```\n  Readiness: off\n  ```\nReadiness: warn", Some("warn"))] {
            assert_eq!(goal_setting(body, "readiness", &READINESS_MODES), value, "{body:?}");
        }
        // Autopilot: off is read as before: an ASCII colon, and inside fenced code too
        assert!(autopilot_off("```\nAutopilot: off\n```"));
        assert!(!autopilot_off("Autopilot：off"));
    }

    /// What bin/task's goal_hash says of each: made with Python's hashlib on these very strings.
    #[test]
    fn goal_hash_is_bin_tasks() {
        let long = "x".repeat(119); // the padding runs over into a second block
        for (body, hash) in [("", "e3b0c44298fc1c14"), ("abc", "ba7816bf8f01cfea"), ("### Goal\nsomething", "9fea2957df599de3"),
                             ("### Goal\r\nsomething\r\n  ", "9fea2957df599de3"),
                             ("\u{3000}\n### Goal\nsomething\u{1f}\n", "9fea2957df599de3"),
                             ("日本語の Goal", "8dcb8a580feb581e"), (long.as_str(), "000b48d4edf0fa7b")] {
            assert_eq!(goal_hash(body), hash, "{body:?}");
        }
    }

    /// Either name of the line, and the stricter one when the Goal has both: bin/task's goal_readiness.
    #[test]
    fn the_pre_start_check_line_and_the_readiness_line_both_count() {
        for (body, value) in [("Pre-start check: require", Some("require")), ("- **pre-start check: WARN**.", Some("warn")),
                              ("Pre-start check：require", Some("require")), ("Pre-start checks: require", None),
                              ("Prestart check: require", None), ("```\nPre-start check: require\n```", None),
                              ("Readiness: require", Some("require")), ("", None),
                              ("Pre-start check: warn\nReadiness: require", Some("require")),
                              ("Readiness: off\nPre-start check: require", Some("require")),
                              ("Readiness: warn\nPre-start check: off", Some("warn"))] {
            assert_eq!(goal_readiness(body), value, "{body:?}");
        }
    }

    #[test]
    fn the_config_takes_either_name_and_the_new_one_first() {
        for (config, mode) in [("pre_start_check = require", "require"), ("readiness = require", "require"),
                               ("readiness = require\npre_start_check = warn", "warn"),
                               ("pre_start_check = require\nreadiness = nonsense", "require"),
                               ("pre_start_check =\nreadiness = require", "require")] {
            let g = gate(&format!("[runner]\n{config}\n"), Value::Null);
            assert!(g.readiness(&card("5", "", "plain")).starts_with(&format!("{mode}・")), "{config}");
        }
        for (config, name) in [("pre_start_check = maybe\nreadiness = warn", "pre_start_check"), ("readiness = maybe", "readiness")] {
            let error = gate(&format!("[runner]\n{config}\n"), Value::Null).list(&mut []).unwrap_err();
            assert_eq!(error, format!("[runner] {name} must be off, warn or require; got 'maybe'"));
        }
    }

    const GOAL: &str = "### Goal\nsomething\nReadiness: require";

    fn verdict(verdict: &str, body: &str) -> Value {
        json!({"5": {"read": "", "research": false, "verdict": verdict, "hash": goal_hash(body)}})
    }

    #[test]
    fn readiness_shows_the_goals_line_and_the_verdict() {
        let g = gate("", verdict("NO-GO", GOAL));
        assert_eq!(g.readiness(&card("5", "you/app", GOAL)), "require・NO-GO（task check で GO が要る）");
        let g = gate("", verdict("GO", GOAL));
        assert_eq!(g.readiness(&card("5", "you/app", GOAL)), "require・GO（GO があるので始められる）");
    }

    #[test]
    fn the_goals_line_goes_over_the_runners_and_the_runners_over_off() {
        let (plain, warn) = ("### Goal\nsomething", "[runner]\nreadiness = warn\n");
        assert_eq!(gate(warn, Value::Null).readiness(&card("5", "", GOAL)), "require・unknown（task check で GO が要る）");
        assert_eq!(gate("[runner]\nreadiness = REQUIRE\n", Value::Null).readiness(&card("5", "", plain)),
                   "require・unknown（task check で GO が要る）");
        assert_eq!(gate(warn, Value::Null).readiness(&card("5", "", plain)), "warn・unknown（GO がなくても始まる）");
        // a line only tightens the gate (bin/task's card_readiness)
        assert_eq!(gate(warn, Value::Null).readiness(&card("5", "", "Readiness: off")), "warn・unknown（GO がなくても始まる）");
        assert_eq!(gate("[runner]\nreadiness = require\n", Value::Null).readiness(&card("5", "", "Readiness: off")),
                   "require・unknown（task check で GO が要る）");
        assert_eq!(gate("", Value::Null).readiness(&card("5", "", "Readiness: off")), "off・unknown（門を使わない）");
        assert_eq!(gate("", Value::Null).readiness(&card("5", "", plain)), "off・unknown（Goal にも [runner] にも指定なし）");
        assert_eq!(gate("[runner]\nreadiness =\n", Value::Null).readiness(&card("5", "", plain)),
                   "off・unknown（Goal にも [runner] にも指定なし）");
        assert_eq!(gate(warn, verdict("NO-GO", plain)).readiness(&card("5", "", plain)), "warn・NO-GO（GO がなくても始まる）");
        assert_eq!(gate("[runner]\nreadiness = off\n", verdict("NO-GO", plain)).readiness(&card("5", "", plain)),
                   "off・NO-GO（門を使わない）");
        assert_eq!(gate("[runner]\nreadiness = off\n", Value::Null).readiness(&card("5", "", plain)), "off・unknown（門を使わない）");
        assert_eq!(gate("[runner]\nreadiness = maybe\n", Value::Null).readiness(&card("5", "", plain)),
                   "maybe・unknown（[runner] readiness は off、warn、require のどれか）");
    }

    #[test]
    fn a_verdict_counts_only_for_the_goal_it_was_given_to() {
        // a GO for an earlier Goal is no GO: bin/task's gate holds this card
        let g = gate("", verdict("GO", "### Goal\nthe Goal before an edit"));
        assert_eq!(g.readiness(&card("5", "", GOAL)), "require・goal changed（task check で GO が要る）");
        // line ends and outer blanks are not an edit
        let g = gate("", verdict("GO", GOAL));
        assert_eq!(g.readiness(&card("5", "", &format!("\n{}\n", GOAL))), "require・GO（GO があるので始められる）");
        // a check that was blocked, and a card read but never checked
        let g = gate("", verdict("blocked", GOAL));
        assert_eq!(g.readiness(&card("5", "", GOAL)), "require・blocked（task check で GO が要る）");
        let g = gate("", json!({"5": {"read": "x", "research": false, "verdict": "", "hash": ""}}));
        assert_eq!(g.readiness(&card("5", "", GOAL)), "require・not checked（task check で GO が要る）");
        // another card's verdict is not this one's
        let g = gate("", verdict("GO", GOAL));
        assert_eq!(g.readiness(&card("6", "", GOAL)), "require・unknown（task check で GO が要る）");
    }

    #[test]
    fn list_fills_readiness_and_holds_back_as_bin_task_does() {
        let ready = |body: &str| Task { status: "Ready".into(), waits_for: "#1 (Ready)".into(), ..card("5", "", body) };
        // nothing set is bin/task's warn: shown, never held back
        let mut board = [ready("plain"), Task { status: "Backlog".into(), ..card("6", "a/b", "plain") }];
        assert_eq!(gate("", Value::Null).list(&mut board), Ok(true));
        assert_eq!((board[0].readiness.as_str(), board[0].waits_for.as_str()), ("unknown", "#1 (Ready)"));
        assert_eq!(board[1].readiness, "");
        // require, by the Goal's line; a Backlog card only in autopilot's repos
        let mut board = [ready(GOAL), Task { status: "Backlog".into(), ..card("6", "You/App", "plain") }];
        assert_eq!(gate(REPOS, verdict("NO-GO", GOAL)).list(&mut board), Ok(true));
        assert_eq!(board[0].waits_for, "#1 (Ready), pre-start check: its Goal got NO-GO (`task check 5`)");
        assert_eq!((board[1].readiness.as_str(), board[1].waits_for.as_str()), ("unknown", ""));
        let mut board = [ready("plain")];
        assert_eq!(gate("[runner]\nreadiness = off\n", Value::Null).list(&mut board), Ok(false));
        assert!(gate("[runner]\nreadiness = maybe\n", Value::Null).list(&mut board).is_err());
    }

    #[test]
    fn a_research_card_is_outside_the_gate() {
        let g = gate("[runner]\nreadiness = require\n", json!({"5": {"research": true, "verdict": "NO-GO", "hash": ""}}));
        assert_eq!(g.readiness(&card("5", "", GOAL)), "対象外（--research のカード）");
        // known from its run on this machine, with nothing read yet
        let mut ran = card("6", "", GOAL);
        ran.research = true;
        assert_eq!(g.readiness(&ran), "対象外（--research のカード）");
    }
}
