# task-rs (experiment)

A local-first Rust copy of three `task` commands, for comparing speed and memory with `bin/task`. It is not part
of task-hub and is not installed by `task update`.

| Command | What it does |
|---|---|
| `task-rs list` | The open cards from the local board, the same lines as `task list` (but see below). Never calls GitHub |
| `task-rs list --watch` | The same, redrawn every 60 seconds from the local board, like `task list --watch` |
| `task-rs fetch` | Copies the open cards from GitHub to the local board, once. Reads only |
| `task-rs list --fetch` | `fetch`, then `list`. If the fetch fails, it shows the local board |
| `task-rs events [--only "In review,Blocked"]` | The last 20 events, like `task events` |
| `task-rs tui` | A live terminal view: the board, the selected card's details, and the events. Enter shows what you need to decide on a card, `a`, `s` and `m` there approve it, send it back or leave a note, and `i`, `d` and `l` its Issue, diff or log, full screen. `g` opens Lazygit in a task's worktree |
| `task-rs tui --frames` | The same view for another program to draw, with no terminal ([below](#the-screen-for-another-program---frames)). Not for typing |

`task-rs list` leaves out three things `task list` can show: when `task watch` last checked the board, usage limits
(the `limit:` line and the cards they hold back), and the notice of a newer task-hub.

The local board is `~/.local/state/task-hub/board-cache.json`, the file `bin/task` also reads and writes. So:

- `task-rs list` shows it at any age, and prints its age on stderr.
- GitHub is read only when you ask: `task-rs fetch` or `list --fetch`, and in the TUI `f`, opening a card (for its
  Issue's comments and its PR's size), or the end of an approval, a send-back or a note. All of
  them only read. (`sync`, the 0.1 name, still works.)
- Nothing syncs to GitHub, and nothing needs to: the local board is only a copy. Change the board on GitHub or with
  `task new`, `task start` and `task done`.
- `task list` (when its copy is old) and `task` also refresh it, and a running `task watch` refreshes it every minute.
- `task-rs` itself never moves cards or changes anything on GitHub. Approving a card in the TUI runs `task merge` or
  `task start`, sending it back `task send-back`, and a note `task comment`, and those do.

## The TUI

`task-rs tui` (ratatui) has two screens:

- **The board**, for choosing a task: the cards with what needs you first, the selected card's details, and the
  newest events.
- **The reader**, for reading one task: its decision view (the report, to decide from), its Issue (the Goal and the
  comments), its diff, or its agent's log, over the whole terminal.
  Only a one-line header (the view, the task, where you are) and the keys at the bottom stay.

Both redraw when the local files change. The board is read only. The decision view can approve its card, send it back
or leave a note on it, through the `task` command and after you confirm (see [Approve, send back,
note](#approve-send-back-note)). `g` hands the terminal to Lazygit, which is not read only (see below).

### Keys on the board

| Key | What it does |
|---|---|
| ↑ ↓ (or j k) | Move between cards |
| Enter | On an In review, Blocked, wait for merge or Backlog card: the decision view (below). On any other card: the Issue |
| i | Read the Issue: its Goal from the local copy, then its comments from GitHub |
| d | Read the diff: all the task changed in its worktree since its base branch, committed or not (while the worktree exists) |
| l | Read the run's log |
| PgUp, PgDn (or Space) | Scroll the details |
| b | Open the PR in the browser (the Issue when there is no PR) |
| o | `task open <id>`: the worktree in your IDE (`[ide] open` in config.ini) |
| g | Lazygit in the task's worktree, in this terminal. It asks first; `g` or Enter opens it. Quit Lazygit to come back |
| f | Fetch from GitHub (reads only) |
| q, or Ctrl-C | Quit, from the reader too. In the comment box, `q` is text and Ctrl-C leaves the box as Esc does. At a question, Ctrl-C leaves it unanswered and quits |

`kill` and a closed session (the signals TERM and HUP) end the TUI too, without asking about a text that was not sent.
The terminal comes back as with `q`, also while Lazygit is open: task-rs ends Lazygit first.

In a terminal narrower than 110 columns, the details go under the board. In a short one, the events take fewer rows.

### The details: does this card move by itself?

The details show the card's status, repo and agent, then two lines on whether it moves without you, then its Issue, PR,
what it waits for and its last event.

| Line | What it says | Examples |
|---|---|---|
| `autopilot` | `on` when the card's Target repo is in `[autopilot] repos` of config.ini (in any case) and its Goal has no `Autopilot: off` line, read as `bin/task` reads it ([docs/autopilot.md](../docs/autopilot.md)). Else `off`, and why | `on（[autopilot] repos にある）`, `off（Goal に Autopilot: off）`, `off（repo が [autopilot] repos に無い）` |
| `pre-start check` | The gate's mode: the stricter of the Goal's `Pre-start check:` line and `[runner] pre_start_check` (a line only tightens the gate, as in `bin/task`; the earlier names, `Readiness:` and `readiness`, work too), else `off`. Then the verdict, and what it means for the card | `require・NO-GO（task check で GO が要る）`, `warn・not checked（GO がなくても始まる）`, `対象外（--research のカード）` |

- `autopilot` looks only at the repo and the Goal. An `on` card that has left Backlog also waits for you, as
  [docs/autopilot.md](../docs/autopilot.md) says.
- With neither a `Pre-start check:` line nor `[runner] pre_start_check`, this line says `off` and that nothing was set.
  `bin/task` itself treats a missing `[runner] pre_start_check` as `warn`: such a card starts without a GO all the same.
- The verdict comes from `~/.local/state/task-hub/readiness.json`, the last one `bin/task` read on this machine (`task
  list` shows the same one). It is `GO`, `NO-GO`, `blocked` (the last check was blocked), `goal changed` (given
  to an earlier Goal, so it counts as no GO), `not checked` or `unknown`: the words of the `pre_start_check` column of
  `task list` and `task-rs list`. The local board has no Pre-start check field: `bin/task` does not read that field or
  the Issue's labels with the board.
- `unknown` is a card this machine has not read yet: `bin/task` reads the verdicts of Ready cards and of the Backlog
  cards of autopilot's repos, and notes the result of a `task check` run here.
- A research card shows `対象外` once this machine knows it is one: from `readiness.json` or from a run here. Before
  that, it shows `unknown`.

These lines follow config.ini and `readiness.json` as they change, and never call GitHub.

Under them comes the digest of the card's newest event that has one. When a Blocked card's question has numbered
options, they are listed under the question (`reason`), one per line. The TUI only shows them: answer with
`task send-back <id> --choice <n>`.

At the bottom of the board, a small pixel art and a line to cheer you on, a different one each day (it changes at
local midnight). It shows only in the rows the cards leave free, so it never takes a card's row.

### Keys in the reader

The reader stays on the task you opened it on. No key in it selects another card.

| Key | What it does |
|---|---|
| ↑ ↓ (or j k), mouse wheel | Scroll one row (the wheel: three) |
| PgUp, PgDn (or Space) | Scroll one screen |
| Home, End | The beginning, the end |
| Left click | On a link: open it in the browser. On the Issue: open or close the comment or section whose heading you click. On the decision view, see [below](#the-decision-view) |
| ← → | Scroll the diff sideways. Its lines are not wrapped or cut: the header shows the column |
| i, d, l | Switch to the Issue, the diff, the log. Each keeps its place while the reader is open |
| Enter | On the diff or the log: the decision view, or the Issue of a card that has none, as on the board |
| n, p | On the Issue: the next, the previous heading: a comment's, or a section's in an open comment. A comment's rule or a section's heading goes to the top, and the heading gets the cursor |
| Enter, o | On the Issue, with the cursor on a comment's or a section's heading: open or close that comment or section. With no heading on screen, Enter does nothing and `o` is `task open` as on the board |
| a | On the Issue: open all the sections of the open comments, or close them all when all are open. The heading under the cursor stays where it is on screen |
| e, m | On the Issue: write a comment, leave it as a note ([below](#approve-send-back-note)) |
| g | Lazygit in this task's worktree, as on the board. Quitting it brings back the same view at the same place |
| b, o, f | As on the board, for this task (`o` on a heading opens or closes it instead). On the Issue, `f` also reads its comments again, and on the decision view also the PR's size |
| Esc | Back to the decision view when you came from it, else to the board, on the same card |
| q | Quit task-rs, as on the board. With a comment not sent yet, press it twice |

The Issue and the log wrap long lines, and every row of a long line can be scrolled to. The header shows the rows on
screen and how many there are. The Issue is at most 100 columns wide, so that its lines stay easy to read in a wide
terminal. task-rs wraps them itself: Japanese text fills each row and wraps between any two of its characters, words
of letters and digits wrap at spaces (only a word wider than a row, a long path say, is cut), and no row starts with
`、`, `。` or a closing bracket. The rows after the first of a list item start under its text, not under its mark.

The Issue's Markdown is drawn for reading: headings (`#` to `####`, and a line that is all `**bold**`) in bold after
a colored `■` instead of their `#` (`▸` or `▾` for a comment's sections, below; a `#` heading is also underlined),
with a blank row above, lists with even indents (`•`, `◦` from the third level, `1.`, `☐` and a green `☑` for
`- [ ]` and `- [x]`, the text of a done one dimmed), `**bold**` in bold, `*italic*` in italic, `~~struck~~` struck
through, quotes dimmed behind a gray bar (`▎`), code blocks in a frame (`┌─`, `│`, `└─`), and tables with their
columns lined up. `` `code` `` (paths, commands) is magenta, as in task-gpui; in a heading it keeps the heading's
look. A link is blue and underlined with its URL dimmed after it, and a URL written as it is (`https://...`) is a link
too. A click on either opens it in the browser, only for `http` and `https`: an Issue has other people's text. HTML comments
are not shown. The Markdown is read as task-gpui reads it (`pulldown-cmark`, `src/markdown.rs`), except that line
breaks stay where the text has them, emphasis right next to Japanese text needs no spaces around it (`**「引用」**です` is
bold, which CommonMark's rules do not allow), and a line without indent right under a list item is not part of the
item. Nothing in a table is cut: in one wider than the Issue the cells wrap within their columns, with a rule between
the rows. When its cells would get too tall to read across (over 6 rows, in a table of 3 columns or more), or it has too
many columns, each row becomes a list: every cell on rows of its own, after its column's name.

The reader turns on the terminal's mouse reports so that the wheel scrolls and clicks work. To select text with the mouse there, hold
Option (Terminal, iTerm2) or Shift (most other terminals). The board leaves the mouse to the terminal.

### The decision view

Enter on an In review, Blocked, wait for merge or Backlog card opens what you need to decide on it, in the order and
the look of task-gpui's decision view. `a` approves it, `s` sends it back and `m` leaves a note (see
[Approve, send back, note](#approve-send-back-note)).

From the top:

- the card's status, how many other cards wait for a decision (In review, Blocked, wait for merge), the automated
  review's verdict with its counts, the PR, and the PR's size (`3 files, +120 −40`)
- the PR's changed files (folded)
- on a Backlog card, its Goal: there is no report yet
- `## Blocked` in a red frame, the Summary, How to check it yourself in a cyan frame
- Please review as a checklist
- Details with the automated review, the Learning route, and the comments, oldest first (all folded)

Under the text are the comment box and the actions. An action that does not apply to this card is dimmed, and the row
says what `a` runs, or why the card cannot be approved.

| Key | What it does |
|---|---|
| a | Approve the card. Like `s` and `m`, it asks first, and only `y` runs it |
| e | Write in the comment box |
| s | Send the card back with the text in the box |
| m | Leave the text in the box as a note. With an empty box, it goes to the box |
| n, p | The next, the previous checklist item or folded section. A cyan `▌` marks the one the keys act on |
| x | Tick or untick the checklist item |
| Enter, o | Open or close the folded section. On a checklist item, Enter does nothing and `o` is `task open` |
| Left click | On a checklist item's first row (the one with its box): tick or untick it. On a folded section's title: open or close it. On the PR's size: open or close the changed files. On the PR's URL or a link: open it in the browser |
| i, d, l | The Issue, the diff, the log. Esc comes back to the decision view |
| b | Open the PR this view names |
| f | Fetch the board, and read the comments and the PR's size again |

A click never approves, sends back or leaves a note, and does not enter the comment box: those have keys only. Every
click has a key that does the same, for a terminal that sends no clicks.

The ticks are for you, on this machine: they are kept in `~/.local/state/task-hub/task-rs/checks.json` and sent
nowhere. They belong to one report, so a newer report starts with none. task-gpui keeps its own ticks.

Opening the view reads GitHub twice at most, in the background: the Issue's comments (as on the Issue, below) and one
`gh pr view` for the PR's size. When the report names another PR than the run on this machine did, that PR's size is
read too. The PR's size is not kept: without GitHub, the view says so in one line and shows the rest from the copy of
the comments.

### Approve, send back, note

Each key runs one `task` command, as you would type it:

| Key | Card | Command | What it does |
|---|---|---|---|
| a | In review or Blocked, with a PR | `task merge <id>` | The PR joins the merge queue ([docs/operations.md](../docs/operations.md)). With the queue off, `task` says how to turn it on |
| a | Backlog | `task start <id>` | The card moves to Ready, and starts on this machine when a slot is free |
| s | In review, Blocked or wait for merge | `task send-back <id> -` | The text goes on the Issue as your comment, and the agent runs again with it on the same PR |
| m | Any card, also from its Issue | `task comment <id> -` | The text goes on the Issue as your comment. Nothing else changes |

`e` puts you in the comment box. There, every key is text, but for the ones that move, leave or send:

- Enter starts a new line, and a paste goes in with its lines. The arrows, Home and End move; the box grows with the
  text, up to a third of the screen.
- Ctrl-S sends the card back with the text, and Ctrl-N leaves the text as a note, without leaving the box first. Both
  ask first, as `s` and `m` do. After `n` or Esc you are in the box again, with the text and the cursor as they were.
  With an empty box, on a card that cannot be sent back, or while another action runs, the bottom row says why, and you
  stay in the box. Outside the box, the two keys do nothing. (A note is not Ctrl-M: a terminal sends that as Enter.)
- Esc or Ctrl-C leaves the box, and the text stays. Then `s` or `m` sends it. Either way it goes to `task`'s standard input.
- While you write, the bottom row starts with how to send the text: `Ctrl-S sends the card back, Ctrl-N leaves a note
  (or Esc, then s or m)`. Where a send-back does not apply (a Backlog card, or any card's Issue), it names only Ctrl-N
  and `m`. In a narrow terminal, the keys that move are cut off first.
- Each card has its own text, in memory only: quitting loses it, so `q` and Ctrl-C ask for a second press while there is one.
- The terminal's cursor is where the next character goes, for a Japanese input method to show its text there. Outside the
  box, turn the input method off: the keys may not reach task-rs otherwise.

A yellow frame shows the card's number and title, the command, and the first lines of the text. Press `y` to run it,
`n` or Esc to leave it. No other key is an answer, Enter included. In a terminal too small for the whole title, `y`
does nothing: make it larger.

- **While it runs**, you can go on reading. A second action, `q` and Ctrl-C wait until it ends. After 5 minutes task-rs stops
  it and says so: check the card, since it may have taken effect. If the terminal closes, the command goes on to its end.
- **When it worked**, a green line says so, the board is fetched again, the sent text leaves the box, and the next card
  that needs a decision opens (In review, Blocked, wait for merge; below this one, then from the top). With none left,
  the board comes back. After a note, or while you are writing in the box, you stay on the card.
- **When it failed**, `task`'s own `error:` and `help:` lines are shown in red, and you stay on the card. The text is
  kept.

Pasted text is never a key: the terminal marks a paste (bracketed paste), and outside the comment box task-rs ignores
it, on the board too. In a terminal that does not mark pastes, the letters arrive as keys. Then only the timing
protects you: a `y` counts only 0.3 seconds after the frame came up and after any other key, and an Enter right after
`g` does not open Lazygit. Other letters still act as keys, so there, paste only while you are in the comment box.

task-rs runs the `task` on your PATH. Set `TASK_RS_TASK` to the path of another one, a clone's `bin/task` for example.
`o` uses the same one.

### Live updates in the reader

The reader reads its task again when the local files change, as the board does. By itself it calls GitHub only for the
Issue's comments (below), the PR's size and the board after an approval (above). Your place stays where it is: a reload does not move it.

- **The log** opens at its end and follows new output while you are at the bottom (the header says `following`).
  Scroll up and it stops following (`paused, End follows`): new output is added below without moving what you read.
  Go back to the bottom (End, or scroll down) and it follows again. It shows the log's last 1 MB, and up to 4 MB
  while you read older output. If the log grows past that, or is cut or replaced, the reader goes to its end.
- **The diff** is made again from the worktree on each reload (at least every 15 seconds). Git reads a copy of the
  worktree's index, so task-rs does not write the index or take its lock while an agent works there.
- **The Issue** is its Goal from the local copy of the board (`f` fetches a newer one), then its comments: task-hub's
  reports and replans, and people's comments. See below.
- When the terminal changes size, the reader keeps the line that was at the top, or stays at the end.
- If the task leaves the board (Done), the reader says `no longer on the local board` and keeps its last copy. It
  never shows another task instead. Esc goes back to the board, on a card that is still there. A missing worktree or
  log is said in the reader.

### The Issue's comments

The comments are not on the local board: `board-cache.json` is shared with `bin/task`, which reads the board every
minute, and comments would make that read heavier. task-rs reads them itself, from GitHub, with one call that only
reads (the newest 100):

- when the reader shows the Issue or the decision view for the first time, and
- when you press `f` on either, and when an approval failed.

Reloads and other keys do not read them again. The read runs in the background: the reader stays usable, and the
comments appear when it is done.

They come under the Goal, oldest first. Each starts with a rule and a heading with its kind, who wrote it and when,
in local time: `Report · jyoka · 2026-10-10 14:30` for a report task-hub wrote (and its Blocked part),
`Replan · …` for the replanner's answer, and `Comment · alice · 2026-10-09 13:09` for a person's comment. A line under
`Comments (n)` says when they were read.

An open comment does not repeat its own heading: a `## Report` it starts with is left out under
`▾ Report · …`. Only the newest Report is open (`▾`). The other comments, older Reports included, are closed (`▸`): one line with
their heading and the start of their text. The cursor (the heading drawn reversed) is on the first heading on screen,
or on the comment `n` or `p` went to. Enter or `o` opens or closes it, and the comments you opened or closed stay so
while the reader is open, across reloads and `f`.

An open comment's sections (from a heading to the next heading of the same level or above) are closed too: it shows
its first section, the text before its first heading (a Report's summary) or, with none, its first heading's section
with the sections inside it, and then only the headings of the others, one under the other, with `▸`. `n` and `p`
stop at those headings as well, and Enter or `o` opens (`▾`) or closes one where it is. A closed section hides the
sections inside it. `a` opens all the sections of the open comments at once, and when all are open, closes them all.
Sections you opened or closed stay so, as comments do. An open comment's long lines wrap and scroll as the Goal does,
and the header counts their rows too.

task-rs keeps the comments it read in its own file, `~/.local/state/task-hub/task-rs/comments-<owner>_<repo>-<number>.json`.
When GitHub cannot be reached (offline, `gh` not logged in, an error), the reader shows that copy with the reason and
when it was read: `could not read the comments: <reason>; the copy read at 13:05`. With no copy, it shows the Goal
and `could not read the comments: <reason>`.

## Open it beside your work

task-rs is an ordinary terminal program: it needs no plugin or setting for any of these. In a pane narrower than 110
columns the details go under the board.

- **Ghostty, herdr**: split the window or the pane, and type `task-rs tui` in the new one.
- **Rex**: from the pane you work in, one command opens it on the right, in 40% of the width:

  ```sh
  rex split --ratio 40 -- task-rs tui
  alias tb='rex split --ratio 40 -- task-rs tui'   # in ~/.zshrc, to type only tb
  ```

  It runs the `task-rs` on your login shell's `PATH` (`--env PATH=...` did not change which one). `q` quits it and
  closes the pane. An agent working in a Rex pane can run just `task-rs tui`: with no terminal of its own, it
  [opens beside the agent](#the-tui) by itself. The [Rex block](../rex/README.md), a separate plugin, shows this same
  screen and can tell an agent which card you are on.
- **iPad**: connect to the Mac that runs task-hub with SSH or mosh (Blink, for example) and type `task-rs tui`. The
  browser that `b` opens is the Mac's: tap the PR's URL instead, if your terminal opens links.

### What was tried in each terminal

"not tried" means nobody has checked it. A guess is marked as one. The tests drive task-rs in a terminal of their
own, not in these.

| Terminal | Several lines in the comment box | Japanese input method (IME) | Paste | Look | Clicks |
|---|---|---|---|---|---|
| Ghostty | not tried | not tried | not tried | not tried | not tried |
| herdr in Ghostty | not tried | not tried | not tried (nor whether herdr marks pastes) | not tried | not tried |
| Rex, a terminal pane (Rex Server 1.1.0-preview.4, macOS, 2026-12-28) | works (*) | not tried | works (*): in the box the lines stay lines, outside it the paste is ignored | frames, `☑`, colors, italic and strikethrough reach Rex (*); how the app draws them: not tried | works (*) |
| Blink on an iPad, with mosh | not tried | not tried | not tried (nor whether mosh marks pastes) | not tried | not tried (nor whether Blink sends them) |

(*) Tried with the `rex` command, which sent the keys, the paste and the click to the pane and read its screen back,
with a made-up board and a fake `task`. Typing, pasting and clicking in the Rex app itself: not tried.

- Where an input method does not work in the comment box, write the comment on the Issue in the browser, or with
  `task send-back <id> "<text>"` or `task comment <id> "<text>"` in a shell.
- On an iPad, Esc is on the row above Blink's on-screen keyboard, or Ctrl-[ (a guess, not tried).
- Where clicks or pastes do not work, the [keys](#the-decision-view) do everything, and
  [paste only in the comment box](#approve-send-back-note).

## The screen for another program (--frames)

`task-rs tui --frames` is `task-rs tui` without a terminal: another program (the [Rex block](../rex/README.md)) draws the
screen and passes on the keys. The screen, the keys and the question before an action are the same code, so both look
and act the same. It never opens a herdr pane or a Rex block. It is there from `task-rs-v0.4.3` on.

One JSON object per line, in UTF-8: what happened on its stdin, the screens on its stdout. Nothing else is on stdout.
Columns and rows are counted from 0, at the top left. A wide character (Japanese) takes two columns.

### What it reads

| Line | What it is |
|---|---|
| `{"type":"size","cols":100,"rows":40}` | The size, at the start and whenever it changes. Nothing is drawn before the first one, and keys before it do nothing. At most 1000 each |
| `{"type":"key","text":"a"}` | What a key typed, with Shift already in it. An input method can give several characters at once |
| `{"type":"key","name":"enter"}` | A key without a text: `enter`, `esc`, `tab`, `backspace`, `delete`, `up`, `down`, `left`, `right`, `home`, `end`, `pageup`, `pagedown`, `space` |
| `{"type":"key","text":"s","ctrl":true}` | `ctrl`, `alt` and `shift` go with any key or mouse line. Leave out a key pressed with another one (Command): it would count as the letter |
| `{"type":"paste","text":"two\nlines"}` | A paste, all of it in one line. Never send a paste as keys |
| `{"type":"mouse","action":"press","x":4,"y":7}` | A press of the left button |
| `{"type":"mouse","action":"wheel","x":4,"y":7,"dy":1}` | The wheel, in notches: `dy` above 0 is down, `dx` above 0 is right |
| `{"type":"select","id":"5"}` | Go to the board, on this card. Nothing happens while the comment box has the keys or a question is on the screen, or when the card is not on the board |
| `{"type":"open","id":"5"}` | The same, and into the card, as Enter does |
| `{"type":"cards"}`, `{"type":"detail"}` | A question, answered on stdout with a line of the same type |
| `{"type":"end"}` | The same as closing its stdin |

A broken line, and one of a kind it does not know, is skipped.

### What it prints

| Line | What it is |
|---|---|
| `{"type":"hello","version":1,"task_rs":"0.4.6"}` | The first line. `version` is the format's: it goes up when a change would break a reader. New fields and new kinds of lines do not raise it, so skip those you do not know |
| `{"type":"frame","cols":100,"rows":40,"lines":[...],"cursor":{"x":4,"y":35}}` | A whole screen, only when it changed. `cursor` is where the next character goes, only while the comment box has the keys. What the screen is of comes along, only the fields that apply: `card` (the number of the card the keys act on), `open` (`true` when that card is open), `busy` (`"writing"` in the comment box, `"question"` before an action) and `running` (the action under way, `"task merge 5"`) |
| `{"type":"cards","cards":[...]}` | The answer: the open cards in the board's order, each with `id`, `title`, `status`, `repo`, `agent`, `waits_for` and `review`. With `error` when the board could not be read |
| `{"type":"detail","id":"5","goal":"...","report":"...","loading":false}` | The answer: the open card's Goal and its latest report as they were written (`null` without one). `loading` is `true` while GitHub is asked. With `error` when that failed, and without `id` when no card is open |
| `{"type":"end"}` | The last line. With `error` and `help` when it could not start (exit code 1) |

`lines` has one list per row, and a row is a list of spans: `{"text":"#5 Alpha","fg":"green","bold":true}`. A span has
its text, and only the fields that apply: `fg` and `bg` (`black`, `red`, `green`, `yellow`, `blue`, `magenta`, `cyan`,
`white`, each also with `bright_` before it, or `#rrggbb`), `bold`, `dim`, `italic`, `underline`, `strikethrough` and
`reverse` (all `true`). Plain spaces at the end of a row are left out. When the reader is slow, it gets the newest
screen and not each one before it.

### What is different from a terminal

- `g` does not open Lazygit, which needs a terminal: the bottom row says so.
- A `y` that came before the question was printed is never an answer, however long nobody read stdout: until then, keys,
  clicks and pastes are left out. The 0.3 seconds start when it is printed, and again when a larger size shows a
  question whole that was cut off. Printed is not read: task-rs cannot know when you drew it, so read stdout all the time.
- When its stdin closes, it ends at once and stops the `gh`, `git` and `task open` it was waiting for. An approval, a
  send-back or a note under way goes on to its end first, as with `q` (at most about 5 minutes). A text that was not sent is lost
  without a question. (`q` as a key asks, as in a terminal.) Close its stdin rather than kill it: after a signal, what
  it was waiting for goes on.

To try it by hand:

```sh
(echo '{"type":"size","cols":80,"rows":24}'; sleep 1) | task-rs tui --frames
```

## Lazygit in a task's worktree (g)

`g` lends this terminal to [Lazygit](https://github.com/jesseduffield/lazygit) in the worktree that task-hub recorded
for the selected task (`runs/<id>.json`, read again when you press `g` and again when you confirm). It is for looking
at what an agent did: its commits, files and diffs. When you quit Lazygit, task-rs comes back, reloaded, on the same
card: the board, or the reader in the same view at the same place when you pressed `g` there. If the card is gone
(Done), the board selects another card, and the reader says the task is no longer on the board.

Before Lazygit opens, a box shows the task, repository, branch and worktree, and asks you to confirm. Press `g` or
Enter to open Lazygit. Any other key cancels, and so does an Enter within 0.3 seconds of the first `g`, as in a paste.

Lazygit is not read only. It can stage, commit, reset, check out, rebase and push, including to GitHub. task-rs
itself still changes nothing: opening and quitting Lazygit does not change the task's status, start or stop an
agent, fetch or push, write run files, or keep or delete the worktree.

**While an agent is running.** You can open Lazygit, and the box warns you that an agent is running. Only look.
Staging, committing, reset, checkout and rebase change the same worktree and index the agent is working in, and can
interfere with its run. The warning does not stop anything, and it cannot remove the chance that you and the
agent change Git at the same time.

**Committed changes.** Lazygit's Files panel shows uncommitted changes only. An agent that has committed can look
clean there. Use `d` in task-rs for everything the task changed since its base branch, committed or not. In
Lazygit, look at the Commits panel.

**When the worktree goes away.** `task watch` removes a task's worktree when the task is Done, even while Lazygit is
open in it. Quit Lazygit and look at the PR instead (`b`). task-rs never opens another checkout instead: when the
worktree is missing, is not a Git worktree, or is a main checkout or inside one, `g` only says so in the status line.

If Lazygit is not on your PATH or cannot start, the status line says so in yellow. If Lazygit exits with an error,
its message stays on the screen until you press Enter. The board takes the terminal back either way: raw mode, its
screen, and the terminal mode from before Lazygit.

### Install Lazygit (optional)

task-rs does not install Lazygit or change its configuration. To use `g`:

```sh
brew install lazygit
```

### Show diffs with delta in Lazygit (optional)

[delta](https://github.com/dandavison/delta) draws diffs with syntax highlighting. Lazygit runs it. It is not
another program for task-rs. If you want it, add this to Lazygit's own config file yourself: `config.yml` in the
folder `lazygit --print-config-dir` prints (on a Mac, usually `~/Library/Application Support/lazygit`).

```sh
brew install git-delta
```

```yaml
git:
  diffRenderers:
    - command: delta --{{colorScheme}} --paging=never
```

This is Lazygit 0.64 or newer (`lazygit --version`). Lazygit 0.56 to 0.63 use `git: pagers: [{pager: delta --dark
--paging=never}]`, and 0.55 and older use `git: paging: {colorArg: always, pager: delta --dark --paging=never}`. If your config already has `diffRenderers`, add the line to that list rather than
replacing it: `|` in Lazygit cycles through them. Settings you already have, such as `[core] pager` in your Git
config, are not changed. The example follows Lazygit's
[Custom_DiffRenderers.md](https://github.com/jesseduffield/lazygit/blob/master/docs/Custom_DiffRenderers.md).

Started inside [herdr](https://herdr.dev) but not on a terminal (by an agent such as Claude Code or Kiro),
`task-rs tui` opens a herdr pane to the right of the one it was started from and runs there. This includes output on a
terminal with no keys to read: stdin is not a terminal and there is no `/dev/tty`. Typed in a pane, it runs in that
pane. `TASK_HERDR=0` turns the new pane off.

Inside [Rex](https://superlogical.com/rex) it does the same with a Rex block, in 40% of the width, and prints one line:
`tui: opened in Rex <new block>, to the right of <block>`. In a herdr pane inside Rex, herdr is used. `TASK_REX=0` turns
the new block off. If Rex does not open it, `task-rs tui` stops with Rex's error, and it never starts a Rex server.

With no terminal and neither herdr nor Rex, it stops with an error.

## Install the binary (no Rust needed)

The binary is on a GitHub pre-release with a `task-rs-v*` tag, for Apple Silicon Macs and, after v0.4.4, for
[Linux on x86-64](#linux-x86-64). `task update` never
installs it: it follows only `v1.2.3` tags, so other task-hub users do not get task-rs.

### Mac (Apple Silicon)

```sh
uname -m    # must print arm64
gh release download task-rs-v0.4.6 -R jyoka/task-hub -p 'task-rs-aarch64-apple-darwin' \
  -O ~/.local/bin/task-rs.new --clobber &&
  chmod +x ~/.local/bin/task-rs.new &&
  mv ~/.local/bin/task-rs.new ~/.local/bin/task-rs
task-rs fetch && task-rs tui
```

To update, run the same steps with the newer tag. Do not download straight onto `~/.local/bin/task-rs`: if the old
version is still running (an open `task-rs tui`), macOS kills the new one at start (`Killed: 9`, exit code 137).
If that happened, run `cp ~/.local/bin/task-rs ~/.local/bin/task-rs.new && mv ~/.local/bin/task-rs.new ~/.local/bin/task-rs`.
An open `task-rs tui` stays on the old version until you restart it. If macOS refuses to open the new one, run
`xattr -d com.apple.quarantine ~/.local/bin/task-rs` once.

task-rs needs task-hub's config (`~/.config/task-hub/config.ini`) and `gh` logged in on that machine, a Mac or Linux.

### Linux (x86-64)

`task-rs-v0.4.4` and older have no Linux binary. Take a newer one that lists `task-rs-x86_64-unknown-linux-musl`:

```sh
uname -m    # must print x86_64
gh release list -R jyoka/task-hub | grep task-rs-v    # the newest first
tag=task-rs-vX.Y.Z                                    # put the one you want here
mkdir -p ~/.local/bin
gh release download "$tag" -R jyoka/task-hub -p 'task-rs-x86_64-unknown-linux-musl' \
  -O ~/.local/bin/task-rs.new --clobber &&
  chmod +x ~/.local/bin/task-rs.new &&
  mv ~/.local/bin/task-rs.new ~/.local/bin/task-rs
task-rs --version && task-rs fetch && task-rs tui
```

To update, run the same steps with the newer tag. Keep the `.new` and the `mv` here too: Linux does not let a program
that is running be written over (`Text file busy`). Right after a release is published the binary is still being built
and tested (`no assets match the file pattern`): try again later.

**Why musl and static.** A binary linked to glibc needs a glibc at least as new as the one it was built with, so one
built on GitHub's Ubuntu may not start on an older Linux (`version 'GLIBC_2.xx' not found`). This one is linked to musl,
statically: it uses no library of the machine, so glibc's version does not matter. The other way, building in an old
Linux with an old glibc, needs that image kept alive. What musl is worse at does not matter here: task-rs has no C code
to build, and never looks up a host name itself (`gh` does the talking to GitHub). `.github/workflows/task-rs-linux.yml`
builds the binary, starts it on a Linux with glibc 2.17 (CentOS 7), and runs the terminal tests with it.

**What is different on Linux:**

| What | On Linux |
|---|---|
| Open the browser (`b`, a click on a link) | With `xdg-open`, from the package `xdg-utils`. Without it, the bottom row says `cannot open <URL>` |
| The same with no desktop (over SSH) or no browser set | **Does not work, and task-rs says `opened <URL>` all the same**: it does not wait for `xdg-open` to say it failed. Open the URL shown in the bottom row yourself |
| The browser after you close the terminal | A browser that was not running yet is started from task-rs's terminal, so closing that terminal may close it too (a guess, not tried). Have the browser open first |
| Copy to the clipboard | task-rs has no key for it, on a Mac either. Select with the mouse in the terminal: in the reader, hold Shift. The terminal copies its own way |
| Paste into the comment box | The terminal's own paste, often Ctrl-Shift-V |
| Lazygit (`g`) | From your distribution, not `brew` as the message says (`sudo pacman -S lazygit` on Arch) |
| Other programs it runs | `git`, `gh`, `ps`, `date`, `stty` and `/bin/kill`. A minimal container may lack `ps` and `kill` (the package `procps`) |

The tests press the keys in a terminal of their own, with a fake `xdg-open`. A real Linux desktop, its browser, its
clipboard and its input method: not tried. Linux on ARM has no binary: [build it](#build-from-source).

## Build from source

```sh
brew install rust                  # once (or rustup; on Linux, rustup or your distribution's package)
cd rust && cargo build --release   # about 10 seconds
./target/release/task-rs list
```

## Compare

```sh
python3 rust/bench.py                      # 12, 100 and 1000 fake cards, 20 runs each
python3 rust/bench.py --cards 50 --runs 5
```

`bench.py` builds a throwaway HOME with fake cards. It checks that both versions print the same lines, then
measures time and peak memory. It never reads or writes your real board or state.

When you change the format of a local file (`board-cache.json`, `board-meta.json`, `readiness.json`, `events.jsonl`,
`runs/`), or what `task list` or `task events` prints, check that `bench.py` still runs to its end.

How task-rs fits with task-hub, the personal board and team boards: [docs/architecture/designs/local-board.md](../docs/architecture/designs/local-board.md).
