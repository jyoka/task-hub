# task-gpui (experiment)

task-rs's board (`rust/`, ratatui) rebuilt with [GPUI](https://www.gpui.rs/), Zed's GPU UI framework, to learn it by
comparison. Read only, like task-rs: it reads the same local files and never calls GitHub. Not part of task-hub, not
installed by `task update`, and `rust/` is untouched (the file reading in `src/data.rs` is a slimmed copy).

```sh
cargo run            # first build ~5 min (gpui is big); after that a few seconds
```

Linux needs Vulkan (Wayland or X11). The window shows the board, the selected card's details and the latest events,
and redraws within a second when task-hub changes the local files.

| Key | Does |
|---|---|
| j k, ↑ ↓ | Move between cards (lines, in the reader) |
| Enter | Read the Issue as a document (markdown, in a reading column); j k and space scroll it |
| l | Read the run's log (a virtualized list: a log of any length scrolls the same) |
| b | Open the PR (or the Issue) in the browser |
| space, PgUp, PgDn, g, G | Page, top, bottom |
| Esc | Back to the board |
| r | Reload now |
| q, Ctrl-Q | Quit |

The mouse works too: click a card. Under 1000 px wide, the details go under the list.

## Where each GPUI idea is

`src/main.rs` opens with a numbered list. In short:

| Idea | In the code | task-rs (ratatui) does instead |
|---|---|---|
| State in an Entity | `struct Board`, made by `cx.new(Board::new)` | Plain struct in the main loop |
| Re-render on change | `cx.notify()`, then `render()` rebuilds the tree | Redraws every frame |
| Actions + keymap + focus | `actions!`, `keymap()`, `key_context` + `track_focus` + `on_action` | `match key.code` in the loop |
| Async off the UI thread | `Board::watch`: `cx.spawn` + `background_executor().spawn` | Polling in the loop |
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
- `TASK_GPUI_TICK_MS` changes how often the watcher looks at the files (default 1000).
