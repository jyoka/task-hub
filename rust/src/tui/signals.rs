//! TERM and HUP while the TUI has the terminal: `kill`, or a session that closes. Left alone they end task-rs at once,
//! and the shell after it gets a terminal that shows nothing of what is typed. main_loop ends itself when one came; a
//! thread here gives the terminal back in its place when it cannot, and task-rs then dies of that same signal, as
//! whoever sent it expects. Windows has neither signal. `tui --frames` has no terminal to give back: not used there.

#[cfg(unix)]
mod unix {
    use signal_hook::consts::{SIGHUP, SIGTERM};
    use signal_hook::iterator::Signals;
    use signal_hook::low_level::emulate_default_handler;
    use std::fs::File;
    use std::io::{self, Write};
    use std::os::fd::AsFd;
    use std::sync::atomic::{AtomicI32, Ordering};
    use std::sync::mpsc::{self, Receiver};
    use std::thread;
    use std::time::Duration;

    /// For main_loop to end: it looks every half second, and may have to end Lazygit first.
    const PATIENCE: Duration = Duration::from_secs(3);
    /// For giving the terminal back in its place: a terminal that takes no output could hold that too.
    const LAST_WORDS: Duration = Duration::from_secs(1);

    static CAUGHT: AtomicI32 = AtomicI32::new(0); // the first signal that came; 0 is none

    pub fn watch(give_back: fn()) {
        let Ok(mut signals) = Signals::new([SIGTERM, SIGHUP]) else { return }; // they end it at once, then
        thread::spawn(move || {
            let Some(signal) = signals.forever().next() else { return };
            CAUGHT.store(signal, Ordering::SeqCst);
            // a terminal that is gone has nothing to give back, and main may read keys from it for ever, on a full CPU
            let gone = on_a_thread(|| while !terminal_gone() {
                thread::sleep(Duration::from_millis(50));
            });
            if gone.recv_timeout(PATIENCE).is_err() {
                // main waits for a command, say
                let _ = on_a_thread(give_back).recv_timeout(LAST_WORDS);
            }
            die(signal);
        });
    }

    /// Does it on a thread of its own, as a terminal that takes no output can hold it: the receiver hears when it is done.
    fn on_a_thread(work: impl FnOnce() + Send + 'static) -> Receiver<()> {
        let (done, ended) = mpsc::channel();
        thread::spawn(move || {
            work();
            let _ = done.send(());
        });
        ended
    }

    /// Whether the terminal was closed. On a Mac stdout is still one then, by its name and its size, but writing to it
    /// fails, even nothing. Past io::stdout(), which would not write nothing and which main may hold.
    fn terminal_gone() -> bool {
        let written = io::stdout().as_fd().try_clone_to_owned().and_then(|tty| File::from(tty).write(b""));
        written.is_err_and(|e| !matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted))
    }

    pub fn caught() -> bool {
        CAUGHT.load(Ordering::SeqCst) != 0
    }

    pub fn die_if_caught() {
        if caught() {
            die(CAUGHT.load(Ordering::SeqCst));
        }
    }

    fn die(signal: i32) -> ! {
        let _ = emulate_default_handler(signal);
        std::process::exit(128 + signal)
    }
}

#[cfg(unix)]
pub use unix::{caught, die_if_caught, watch};

#[cfg(not(unix))]
mod none {
    pub fn watch(_give_back: fn()) {}

    pub fn caught() -> bool {
        false
    }

    pub fn die_if_caught() {}
}

#[cfg(not(unix))]
pub use none::{caught, die_if_caught, watch};
