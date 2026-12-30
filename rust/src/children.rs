//! The programs task-rs runs and reads the output of: `gh`, `git`, and `task open`. In a terminal this is no more than
//! Command::output. Under another program (`task-rs tui --frames`), none of them may outlive task-rs, nor keep it: once
//! `keep` was called each has a process group of its own, and `stop` ends them all. The actions' `task` is not here: it
//! is never stopped half way (actions.rs).

use std::io::{self, Read};
use std::process::{Command, Output, Stdio};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

/// What a child gets to end by itself, between the TERM and the KILL: git removes its lock files then.
const GRACE: Duration = Duration::from_millis(500);
const STEP: Duration = Duration::from_millis(5);

#[derive(Default)]
struct Kept {
    groups: Vec<u32>, // each one's first process, not waited for yet: its number is still its own
    ending: bool,     // nothing new starts
}

static KEPT: Mutex<Option<Kept>> = Mutex::new(None);

fn kept() -> MutexGuard<'static, Option<Kept>> {
    KEPT.lock().unwrap_or_else(PoisonError::into_inner)
}

/// From here on `stop` can end the children.
pub fn keep() {
    kept().get_or_insert_with(Kept::default);
}

/// Command::output, for a child that `stop` ends.
pub fn output(command: &mut Command) -> io::Result<Output> {
    let mut child = {
        let mut kept = kept();
        let Some(k) = kept.as_mut() else {
            drop(kept);
            return command.output();
        };
        if k.ending {
            return Err(io::Error::other("task-rs is ending"));
        }
        #[cfg(unix)]
        std::os::unix::process::CommandExt::process_group(command, 0);
        let child = command.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
        k.groups.push(child.id());
        child
    };
    let (mut stdout, mut stderr) = (vec![], vec![]);
    let (out, err) = (child.stdout.take(), child.stderr.take());
    thread::scope(|s| {
        s.spawn(|| err.map(|mut e| e.read_to_end(&mut stderr)));
        out.map(|mut o| o.read_to_end(&mut stdout))
    });
    loop {
        // waited for with the lock held: `stop` never signals a number that is another group's by now
        if let Some(k) = kept().as_mut() {
            let ended = child.try_wait();
            if !matches!(ended, Ok(None)) {
                k.groups.retain(|g| *g != child.id());
                return ended.map(|status| Output { status: status.unwrap_or_default(), stdout, stderr });
            }
        }
        thread::sleep(STEP);
    }
}

/// Ends the children and what they started, and lets no new one start. Only on Unix: elsewhere they end by themselves.
pub fn stop() {
    for signal in ["-TERM", "-KILL"] {
        if let Some(k) = kept().as_mut() {
            k.ending = true;
            if cfg!(unix) && !k.groups.is_empty() {
                let groups = k.groups.iter().map(|g| format!("-{g}"));
                let _ = Command::new("/bin/kill").args([signal, "--"]).args(groups).stdin(Stdio::null())
                    .stdout(Stdio::null()).stderr(Stdio::null()).status();
            }
        }
        let since = Instant::now();
        while since.elapsed() < GRACE && kept().as_ref().is_some_and(|k| !k.groups.is_empty()) {
            thread::sleep(STEP);
        }
    }
}
