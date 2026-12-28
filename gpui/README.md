# task-gpui (experiment)

task-rs's board (`rust/`, ratatui) rebuilt with [GPUI](https://www.gpui.rs/), Zed's GPU UI framework, to learn it by
comparison. The board reads the same local files as task-rs and never calls GitHub; only the decision view (below)
reads an Issue's comments and its PR's changed files, and only when you open it. The app itself never writes to GitHub: its four
[actions](#actions-and-the-comment-box) run the `task` CLI, which does. Not part of task-hub, not installed by
`task update`, and `rust/` is untouched (the file reading in `src/data.rs` is a slimmed copy).

The decision view is in task-rs too, in the terminal, with the same order and actions:
[rust/README.md](../rust/README.md#the-decision-view). It is for deciding without leaving the terminal you work in.
task-gpui stays as it is, and each keeps its own ticks.

```sh
cargo run            # first build ~5 min (gpui is big); after that a few seconds
```

On an Apple Silicon Mac you can [install the binary](#install-the-binary-mac) instead.

Linux needs Vulkan (Wayland or X11). Linux has been tried in full; macOS only as far as building and opening the
window. For macOS and Windows see [below](#macos-and-windows).
The window shows the board, the selected card's details and the latest events,
and redraws within a second when task-hub changes the local files. The details leave out the rows without a value
(agent, base, worktree, PR, started, waits for); the status and repo always show. EVENTS lists the latest 50 (or the
latest 50 of one card, with f) with how long ago each was; hold the mouse over that for the exact time, in UTC.

| Key | Does |
|---|---|
| ? | [The list of this screen's keys](#the-list-of-keys), over the window; ? or Esc closes it |
| j k, ↑ ↓ | Move between cards (lines, in the reader) |
| Enter | In review, Blocked or wait for merge card: the [decision view](#the-decision-view). Backlog card: the same view, to [approve it](#approving-a-backlog-card). Other cards (Ready, In progress, Done): the same view, to [write a note](#a-note-on-any-card) |
| i | Read the selected card's Issue as a document (any status; markdown, in a reading column); j k and space scroll it |
| l | Read the run's log (a virtualized list: a log of any length scrolls the same) |
| f | EVENTS: only the selected card's events (the title says `EVENTS · #441`), following the selection; again: all of them |
| b | Open the PR (or the Issue) in the browser |
| space, PgUp, PgDn, g, G | Page, top, bottom |
| Esc | Back to the board |
| r | Reload now |
| q, Ctrl-Q, Cmd-Q (macOS) | Quit |
| Cmd-W (macOS), Ctrl-W (elsewhere) | Close the window; it is the only one, so the app ends too |

The mouse works too: click a card. Under 1000 px wide, the details go under the list. The list is then as
tall as its cards, up to 45% of the space the two share (more cards scroll), and the details get the rest.

### The list of keys

The bottom line shows only the screen's three or four most used keys and `? keys`. ? lists all the keys of the screen
you are on (the board, an Issue, a log, or the decision view; there, only what applies to the card). ?, Esc or a click
outside the list closes it. While it is open, no other key reaches the screen under it, so nothing is approved or sent
by accident; j k, space, g and G scroll the list when the window is too low for it, and q still quits. In the comment
box, ? is a letter.

Both the list and the bottom line are made from one table, `rows()` in `src/keys.rs`. It says what each action does on
each screen; the keys themselves come from `keymap()`. A new key needs a binding there and a row here (a test fails
without the row).

## The decision view

One screen to decide an In review, Blocked or wait for merge card from, for someone who does not read code (a Backlog
card opens it too, [to approve it](#approving-a-backlog-card), and any other card [for a note](#a-note-on-any-card)).
What matters comes first; the rest is folded away:

1. The header: status, how many other cards wait for a decision (`3 more to decide`), the automated review's verdict
   with its blocking / minor counts, and the PR link (click it)
2. The PR's size, one line in the header: `3 files, +120 −40`. Under it, folded like Details, the changed files, one
   row each with its path and `+` / `−` lines (f, or click the line). A card without a PR shows neither; when the PR
   cannot be read, one short line says why and the rest of the view goes on
3. `## Blocked`: what the run needs from you, in a red box, when there is one
4. Summary
5. How to check it yourself: the steps to see the result yourself. Older reports do not have it; then it is left out
6. Please review as a checklist. Ticks stay on this machine (`~/.local/state/task-hub/task-gpui/checks.json`), per
   task and per report: a newer report starts unticked. They are never written to GitHub
7. Folded: Details (with the automated review), Learning route, and all the comments (people's and task-hub's), oldest
   first

| Key | Does |
|---|---|
| n, shift-n | Next / previous checklist item (the one with the blue frame) |
| x | Tick or untick it (or click its box) |
| d | Open or close Details (or click the title) |
| shift-l | Open or close Learning route |
| c | Open or close the comments |
| f | Open or close the PR's changed files (or click the size line or the title) |
| i | The Issue (the Goal); i or Esc comes back |
| b | Open the PR in the browser (the Issue, when there is no PR) |
| r | Read the comments from GitHub again |
| j k, space, PgUp, g, G | Scroll |
| e, a, s, m | The comment box and the actions, [below](#actions-and-the-comment-box) |
| ? | The list of these keys |
| Esc | Back to the board |

### Approving a Backlog card

Enter on a Backlog card opens the same view, with the card's Goal at the top in place of the report (a Backlog card
has not run yet). The first button is **Approve (Ready)** (a) instead of Approve: it runs `task start <id>`, which
moves the card to Ready and then checks the board, as `task` does. So the run starts on this machine at once when a
slot is free (`[runner] parallel`) and the card waits for no other card; otherwise it stays Ready and `task watch`
or the next `task` starts it. It asks first, as Approve does. Note (m) works here too; Send back does not apply.
After it worked, the view moves on to the next In review, Blocked or wait for merge card, as after any action.

### A note on any card

Enter on any other card (Ready, In progress, Done) opens the same view for a Note only: to tell a running agent
something, or to leave a memo on a card. The card's Goal is at the top and its comments are open under it (an
earlier run's report is one of them, not a checklist). Under them are the comment box and one button, **Note** (m):
Approve and Send back do not apply to these cards, so they are not shown. After a Note worked, the view stays on the
card and reads the comments again, so the note shows at the bottom of the list. It does not move on to the next card
to decide.

The view reads the Issue's comments when it opens, on the background executor: first the copy saved last time
(`~/.local/state/task-hub/task-gpui/comments-<owner>_<repo>-<number>.json`, the same shape as task-rs's), then GitHub
through `gh api graphql` (a query, read only; the last 100 comments). The note at the top right says which you see:
`local copy from 3m ago · reading GitHub…`, then `updated: newer comments from GitHub` or `up to date with GitHub`, or
why GitHub could not be read. At the same time, also on the background executor, it reads the PR's size with
`gh pr view <PR> --json files,additions,deletions,changedFiles` (read only; gh lists at most the first 100 files, and
the list then says so), parsed by `report::parse_pr_diff` (plain Rust with tests). The PR is the card's, or the one the
report names once the comments are read. r reads it again too. The report is task-hub's latest `<!-- task-hub report -->` comment, split by
`src/report.rs` (plain Rust with tests, no GPUI; the format is docs/task-format.md's).

### Actions and the comment box

Under the decision view, always in sight: a comment box and three buttons (the first is Approve, or Approve (Ready)
on a Backlog card). A card not to decide or approve (Ready, In progress, Done) gets the same box with the Note
button only ([above](#a-note-on-any-card)). So you can write a note from any card. Each runs the installed `task` CLI as a
subprocess on the background executor (never the UI thread); all the logic stays in `bin/task`. A comment goes to
`task` on stdin (`-`), never through a shell, so quotes, newlines and Japanese arrive as typed.

| Action | Key | Runs | Applies to |
|---|---|---|---|
| Approve | a | `task merge <id>`: the PR joins the merge queue | In review or Blocked, with a PR |
| Approve (Ready) | a | `task start <id>`: the card moves to Ready, and its run starts on this machine now when a slot is free and it waits for no other card (else `task watch` or the next `task` starts it) | Backlog (the button shows in place of Approve) |
| Send back | s | `task send-back <id> -` with the box's text: the comment, then the card runs again with it | In review, wait for merge, Blocked |
| Note | m | `task comment <id> -` with the box's text; nothing else changes | Any card (the only button on Ready, In progress and Done) |

- Approve, Approve (Ready) and Send back ask first: y or Enter (or Yes) runs it, Esc (or No) does not. Note runs at
  once.
- Send back and Note need text in the box; with an empty box nothing runs. A button that does not apply is grey.
- While it runs, the panel shows the command. After it, the board files are read again.
- When it worked, the view moves on to the next card to decide: the next In review, Blocked or wait for merge card
  down the board, going round to the top after the last. Over that card, one green line says what the last one came
  to (`✓ #12 Note: done · ...`) for a few seconds. When no other card waits for a decision, the board opens, with the
  same line. A Note or Send back that worked empties the box. A Note on a Ready, In progress or Done card is the
  exception: the view stays on the card and reads the comments again, so the note shows there.
- When it failed, the view stays on the card and shows `task`'s `error:` and `help:` lines in red, then reads the
  comments again. The box keeps the text.
- One command at a time. It finishes even if you leave the view; a command that runs for 5 minutes is stopped.

The comment box is many lines; long lines wrap at its width.

| Key | Does |
|---|---|
| e (or click the box) | Into the box |
| Esc | Out of the box (the text stays): the board's keys work again |
| Enter, shift-Enter | New line |
| ← → ↑ ↓, Home, End | Move (by line for ↑ ↓ Home End); with shift, select |
| ctrl-a, ctrl-c, ctrl-x, ctrl-v | Select all, copy, cut, paste (cmd on macOS) |

While the box has focus, every plain key types into it: j, k, q, ?, space and the rest do not reach the board. The keys
that quit or close the window (Ctrl-Q, Cmd-Q, Cmd-W) still work there. The box is written for an input method (fcitx5,
ibus): the pre-edit text is underlined in place and the candidate window is placed at the caret.

`TASK_GPUI_TASK=<program>` runs another `task` program: a fake one in a test, or a checkout's `bin/task` for a
command the installed release does not have yet (`task comment` and `task send-back` are newer than v0.15.0).

`TASK_GPUI_OPEN=<card number>` starts with that card open, as Enter would. `TASK_GH` runs another program instead of
`gh`, as in task-rs.

## Where each GPUI idea is

`src/main.rs` opens with a numbered list. In short:

| Idea | In the code | task-rs (ratatui) does instead |
|---|---|---|
| State in an Entity | `struct Board`, made by `cx.new(Board::new)` | Plain struct in the main loop |
| Re-render on change | `cx.notify()`, then `render()` rebuilds the tree | Redraws every frame |
| Actions + keymap + focus | `actions!`, `keymap()`, `key_context` + `track_focus` + `on_action` | `match key.code` in the loop |
| One table for the key list and the bottom line | `src/keys.rs`: rows name actions, and their keys are looked up in `keymap()` | - |
| Async off the UI thread | `Board::watch`: `cx.spawn` + `background_executor().spawn` | Polling in the loop |
| Async on demand | `Board::open_decision`: the cached comments, then GitHub, each on the background executor; the view holds the `Task`, so Esc cancels it. `Board::read_diff` reads the PR's size the same way, beside them | `fetch_comments` on a thread |
| A subprocess per action | `Board::start_action`: `actions::run` on the background executor, the result back on the UI thread; detached, so leaving the view does not stop it. Then `Board::decide_next` opens the next card (`data::next_to_decide`, plain Rust with tests) | - |
| A text input | `src/comment_box.rs`: its own Entity, focus handle and key context (`CommentBox`); an `Element` that shapes and wraps the text, and `EntityInputHandler` for typing and the IME | - |
| Virtualized lists | `uniform_list` for cards, events, reader | Slices the visible range by hand |
| Layout | Flexbox via methods (`.flex().flex_col().w(relative(0.5))`) | `Layout::split` |
| Text | GPUI shapes and wraps (Japanese too) | `unicode-width` and wrapping by hand |
| Markdown | `src/markdown.rs`: parsed on the background thread, each paragraph one `StyledText` with highlight ranges | `src/markdown.rs`: the same parser (`pulldown-cmark`), drawn as styled terminal lines (bold, italic, colors, frames) |

## Things learned building it

- **A narrow window needs `min_w_0` and full-width list rows.** As in CSS, a flex item does not shrink below its
  content unless it has `min_w_0`, so a `flex_1()` title on one line pushed the row past the window, and a centered
  reading column wider than the window was cut on both sides. A `uniform_list` lays each row out on its own, so a row
  without `w_full()` is as wide as its text.
- **A title that does not fit ends with "…", but not through gpui's own styles (0.2.2).** `truncate()` only clips: a
  text element is first measured before its width is known (`MinContent`), and with `whitespace_nowrap` it keeps that
  measurement. `text_ellipsis().line_clamp(1)` does make a "…", but adds up the widths of single `char`s to place it:
  mixed Japanese and Latin text is shaped wider than that, so the "…" itself was sometimes clipped, and flag and family
  emoji were cut inside. `src/one_line.rs` is a small `Element` that shapes the text at its final width and cuts it
  between grapheme clusters, with tests. Every one-line text that may not fit goes through it: `one_line(text)`.
  gpui's "…" can also crash on Japanese text that is measured twice (`src/one_line.rs` says how), one more reason to
  keep to `one_line`.
- **Highlight ranges must be in order and must not overlap.** `StyledText::with_highlights` does not check it. Nested
  marks (`code` inside **bold**) gave it overlapping ranges, so the text runs came out longer than the text, and the app
  crashed when one ended inside a Japanese character (`end byte index … is not a char boundary`). `highlights()` in
  `src/markdown.rs` cuts the marks into separate pieces and merges the styles over each.
- **Optimize dependencies in debug builds.** With gpui unoptimized, a key press took about 1 s to show. With
  `[profile.dev.package."*"] opt-level = 2` in `Cargo.toml`, it takes about 70 ms, measured key to screen. Zed's own
  repo does the same.
- **gpui 0.2.2 does not build on current libc.** Its HTTP client pulls in `xattr` 0.2.3, which uses `libc::ENOATTR`,
  which newer libc dropped on Linux. `vendor/xattr-0.2.3` is a copy with the one-line fix, wired in with
  `[patch.crates-io]`. Drop it when gpui moves on.
- **GPUI has no markdown element.** Zed's is not published, so `src/markdown.rs` parses with pulldown-cmark and draws
  headings, lists, task lists, quotes, code blocks, tables and links itself, about 400 lines with tests
  (`cargo test`). Links are clickable (`InteractiveText`). Inline code is tinted, not monospace: a highlight range
  cannot change the font.
- **Bold needs a font with a bold face.** On Linux gpui asks for IBM Plex Sans; if it is not installed, the fallback
  had no bold, so `**bold**` rendered regular. The app sets Noto Sans on Linux.
- **Text in a flex row needs a definite width.** In the decision view, sections stacked in a flex column (or
  centered by a flex row) had their wrapped text measured at one-line width, and each overlapped the next. The view
  stacks them in a plain block scroll area, centers them with padding, and gives checklist text an explicit width.
- **GPUI has no text input.** `src/comment_box.rs` adapts gpui 0.2.2's `examples/input.rs` (one line) to many
  lines: `shape_text` wraps each line at the box's width, `request_measured_layout` makes the box as tall as its
  text, and ↑ ↓ move by the wrapped rows. Adapted rather than taken from a component crate: one file of about 600
  lines whose only new dependency (`unicode-segmentation`) is already in the tree through gpui, where a UI kit
  brings far more than one box and has to follow gpui's versions. The example's
  `replace_and_mark_text_in_range` mixed up the IME's offsets (counted inside the pre-edit) with the whole text's;
  fixed and tested here. For the IME's candidate window, `bounds_for_range` gives the caret's rectangle and every
  caret move calls `window.invalidate_character_coordinates()`.
- **A key context does not hide its parent's bindings.** GPUI matches a binding against every level of the focused
  element's context stack (`depth_of` in gpui's keymap), so a "Board" binding for `j` matches inside the box too. The board's keys are bound in
  `Board && !CommentBox` (`!` looks at the whole stack), so in the box they are typed instead.
- `TASK_GPUI_TICK_MS` changes how often the watcher looks at the files (default 1000).

## macOS and Windows

Windows has not been tried yet. On macOS it builds and the window opens; the board and the decision view have not
been checked there.

**Building on macOS:** a plain `cargo run` fails with `xcrun: error: unable to find utility "metal"` unless Xcode's
Metal Toolchain is installed: gpui compiles its Metal shaders at build time, and the Command Line Tools have no
`metal`. Either let gpui compile them when the app starts instead (nothing to install):

```sh
cargo run --features gpui/runtime_shaders
```

or install the toolchain once with full Xcode (a large download; what the error from `xcrun metal` asks for, not
tried here), so a plain `cargo run` can compile them:

```sh
sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
xcodebuild -downloadComponent MetalToolchain
```

### Install the binary (Mac)

Each task-hub release after v0.16.0 carries `task-gpui-aarch64-apple-darwin`, built at the release's tag for Apple
Silicon Macs (`.github/workflows/release.yml`), so no Rust or Xcode is needed. `task update` does not install it.

```sh
uname -m    # must print arm64
gh release download -R jyoka/task-hub -p 'task-gpui-aarch64-apple-darwin' \
  -O ~/.local/bin/task-gpui --clobber    # the latest release
chmod +x ~/.local/bin/task-gpui
task-gpui
```

To update, run the same `gh release download` again. Right after a release is published the binary is still being
built for a while (`no assets match the file pattern`); try again later. If macOS refuses to open it (a file downloaded in
a browser), run `xattr -d com.apple.quarantine ~/.local/bin/task-gpui` once.

What the code already does for macOS and Windows:

- **The home folder** (where task-hub's files are): `HOME`, and on Windows `USERPROFILE`, as `bin/task` does. Windows
  sets no `HOME`, and Git Bash sets one of its own.
- **Finding `task` and `gh`**: an app started from the Dock, Login Items or a desktop launcher gets no login shell's
  PATH. The app looks on its PATH, then `~/.local/bin` (where the installers put `task`, and on Windows `gh.exe`), and
  on a Mac Homebrew's `/opt/homebrew/bin` and `/usr/local/bin`. `task` and `gh` run with that PATH too. On Windows it
  runs `task.cmd`, which `windows/install.ps1` writes (Rust finds only a `.exe` by its bare name).
  `TASK_GPUI_TASK` still overrides it.

Starting it at login is the system's own setting, not the app's: Login Items on a Mac, the Startup folder on Windows,
the compositor's autostart on Linux (for example Hyprland's `exec-once`).
