# task-gpui (experiment)

task-rs's board (`rust/`, ratatui) rebuilt with [GPUI](https://www.gpui.rs/), Zed's GPU UI framework, to learn it by
comparison. Read only, like task-rs: the board reads the same local files and never calls GitHub; only the decision
view (below) reads an Issue's comments, and only when you open it. Nothing is ever written to GitHub. Not part of
task-hub, not installed by `task update`, and `rust/` is untouched (the file reading in `src/data.rs` is a slimmed
copy).

```sh
cargo run            # first build ~5 min (gpui is big); after that a few seconds
```

Linux needs Vulkan (Wayland or X11). The window shows the board, the selected card's details and the latest events,
and redraws within a second when task-hub changes the local files.

| Key | Does |
|---|---|
| j k, ↑ ↓ | Move between cards (lines, in the reader) |
| Enter | In review or Blocked card: the [decision view](#the-decision-view). Other cards: the Issue as a document (markdown, in a reading column); j k and space scroll it |
| i | Read the selected card's Issue (any status) |
| l | Read the run's log (a virtualized list: a log of any length scrolls the same) |
| b | Open the PR (or the Issue) in the browser |
| space, PgUp, PgDn, g, G | Page, top, bottom |
| Esc | Back to the board |
| r | Reload now |
| q, Ctrl-Q | Quit |

The mouse works too: click a card. Under 1000 px wide, the details go under the list.

## The decision view

One screen to decide an In review or Blocked card from, for someone who does not read code. What matters comes first;
the rest is folded away:

1. The header: status, the automated review's verdict with its blocking / minor counts, and the PR link (click it)
2. `## Blocked`: what the run needs from you, in a red box, when there is one
3. Summary
4. How to check it yourself: the steps to see the result yourself. Older reports do not have it; then it is left out
5. Please review as a checklist. Ticks stay on this machine (`~/.local/state/task-hub/task-gpui/checks.json`), per
   task and per report: a newer report starts unticked. They are never written to GitHub
6. Folded: Details (with the automated review), Learning route, and all the comments (people's and task-hub's), oldest
   first

| Key | Does |
|---|---|
| n, shift-n | Next / previous checklist item (the one with the blue frame) |
| x | Tick or untick it (or click its box) |
| d | Open or close Details (or click the title) |
| shift-l | Open or close Learning route |
| c | Open or close the comments |
| i | The Issue (the Goal); i or Esc comes back |
| b | Open the PR in the browser (the Issue, when there is no PR) |
| r | Read the comments from GitHub again |
| j k, space, PgUp, g, G | Scroll |
| Esc | Back to the board |

The view reads the Issue's comments when it opens, on the background executor: first the copy saved last time
(`~/.local/state/task-hub/task-gpui/comments-<owner>_<repo>-<number>.json`, the same shape as task-rs's), then GitHub
through `gh api graphql` (a query, read only; the last 100 comments). The note at the top right says which you see:
`local copy from 3m ago · reading GitHub…`, then `updated: newer comments from GitHub` or `up to date with GitHub`, or
why GitHub could not be read. The report is task-hub's latest `<!-- task-hub report -->` comment, split by
`src/report.rs` (plain Rust with tests, no GPUI; the format is docs/task-format.md's).

`TASK_GPUI_OPEN=<card number>` starts with that card open, as Enter would. `TASK_GH` runs another program instead of
`gh`, as in task-rs.

## Where each GPUI idea is

`src/main.rs` opens with a numbered list. In short:

| Idea | In the code | task-rs (ratatui) does instead |
|---|---|---|
| State in an Entity | `struct Board`, made by `cx.new(Board::new)` | Plain struct in the main loop |
| Re-render on change | `cx.notify()`, then `render()` rebuilds the tree | Redraws every frame |
| Actions + keymap + focus | `actions!`, `keymap()`, `key_context` + `track_focus` + `on_action` | `match key.code` in the loop |
| Async off the UI thread | `Board::watch`: `cx.spawn` + `background_executor().spawn` | Polling in the loop |
| Async on demand | `Board::open_decision`: the cached comments, then GitHub, each on the background executor; the view holds the `Task`, so Esc cancels it | `fetch_comments` on a thread |
| Virtualized lists | `uniform_list` for cards, events, reader | Slices the visible range by hand |
| Layout | Flexbox via methods (`.flex().flex_col().w(relative(0.5))`) | `Layout::split` |
| Text | GPUI shapes and wraps (Japanese too) | `unicode-width` and wrapping by hand |
| Markdown | `src/markdown.rs`: parsed on the background thread, each paragraph one `StyledText` with highlight ranges | Shown as raw text |

## Things learned building it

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
- `TASK_GPUI_TICK_MS` changes how often the watcher looks at the files (default 1000).
