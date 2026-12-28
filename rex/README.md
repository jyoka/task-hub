# task-hub's board as a Rex block (experiment)

The board beside the terminal you work in, as one block (a pane) of [Rex](https://www.superlogical.com/rex/docs):
list the cards, read one, approve it, send it back, or leave a note, without opening another app. It is a thin screen:
`init.lua` runs the installed `task` command and draws what it prints. It never talks to GitHub itself. Not part of
task-hub, and `task update` does not set it up.

![The board as a block](screenshots/list.png)

**Tried with Rex Server 1.1.0-preview.4 (2026-12-23) on macOS.** Block plugins need Rex Server 1.1, which has only
previews so far, and Rex has not documented them: a later version may break this block. It has run on a server of the
tests' own; it has not been opened in the Rex app yet. The pictures are the block's real screen from the tests' made-up
board (`rex block capture --format html`, drawn by Chrome), so the app's font and colors differ.

## Install

1. Get Rex Server 1.1. The app brings its own server: on 2026-12-27 the `stable` and `preview` channels of the Mac app
   had 1.0.1, and only `snapshot` (frequent, likely unstable builds) had 1.1.0-preview.4. In the command palette choose
   Change Update Channel, then Restart Server. **Finish what runs inside Rex first: a restart ends it.**
   `rex server status` shows the version that runs.
2. Link this folder into Rex's config, from the task-hub clone you want to use:

   ```sh
   ln -s "$PWD/rex" ~/.config/rex/task-hub
   ```

3. Add this to `~/.config/rex/init.lua`. **Keep the `if`:** a Rex older than 1.1 has no `rex.plugin`, and without it
   your whole config fails to load there.

   ```lua
   if rex.plugin then -- Rex Server 1.1 or later
     local home = os.getenv("HOME")
     rex.plugin{
       name = "task-hub",
       module = "task-hub",
       env = { PATH = home .. "/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" },
     }
   end
   ```

   `PATH` must find `task`, `gh`, `git` and your agents: a run that Send back starts inherits it. Compare it with
   `echo $PATH` in your terminal. `TASK_BLOCK_TASK = "/path/to/task"` in `env` runs another `task`.
4. Check it, load it, and open the block beside the focused pane:

   ```sh
   rex config check
   rex config reload
   rex block new jyoka.task-hub.board
   ```

### Remove

Close the block (`q`), delete the lines from `~/.config/rex/init.lua`, then:

```sh
rm ~/.config/rex/task-hub     # the link only
rex config reload
```

To go back to a stable Rex, change the update channel back. Nothing else is left: the block writes no files of its own
(Rex keeps the selected card in its saved session).

### Try it without touching your Rex

The server is also one program, which runs beside the app's. The tests look for it here:

```sh
curl -fsSL https://blob.superlogical.com/api/releases/rex/preview   # the newest preview: downloadUrl and sha256
mkdir -p ~/.local/share/rex-preview/1.1.0-preview.4                 # unzip rex-darwin-arm64.zip here
python3 tests/run.py test_rex
```

Do not put it on your `PATH` or in `~/.local/bin`: a Rex on another device that connects over SSH would pick it up.
Remove it with `rm -r ~/.local/share/rex-preview`.

## Keys

| Key | Does |
|---|---|
| j k, ↓ ↑ | Move between cards (lines, in a card) |
| Enter, Esc | Read the card; back to the list |
| space, b, g, G | Page down, page up, first, last |
| a | Approve: `task merge <id>` (In review or Blocked) |
| s | Send back: `task send-back <id> -` with your comment (In review or Blocked) |
| m | Note: `task comment <id> -` with your text (any card) |
| r | Read the board, or the open card, again |
| ? | The keys |
| q | Close the block |

a, s and m first show the card's number and title, and your text; only `y` runs the command. `n` or Esc does not.

![The question before a card is sent back](screenshots/confirm.png)

- What `y` runs is fixed when the question appears. A refresh that moves the selection does not change it.
- Rex's input takes one line: a pasted newline ends it, and the rest of the paste arrives as keys. Keys within 0.3 s of
  the question, or of each other after it, are ignored, so that the rest does not answer it. **Paste one line only:** a
  slow connection can pause longer than that inside a paste, and a `y` after the pause then runs the command.
- In a block too small to show the number and title, `y` does nothing. A long text is cut with `…` in the question; `y`
  sends all of it.
- One command at a time. The board still takes keys while it runs.
- When `task` fails, its `error:` and `help:` lines are shown and the board stays. Your text comes back when you press
  the key again.
- Do not run `rex config reload` after editing the block while a command runs: it stops the command. The block then
  says so, and you check the card.

![A failed command](screenshots/error.png)

## What it reads, and what GitHub is asked

- The list is `task list --max-age 86400` every 30 seconds: this machine's copy of the board, which `task watch` keeps.
  The top right shows how old the copy is. GitHub is read only when there is no copy for a day, or when a `task` command
  has just changed the board and nobody has read it again yet.
- `r` is `task list --max-age 90`, as `task list` itself: at most one read in 90 seconds.
- Enter is `task show <id> --json`, one read of the board and one of the Issue, only when you open a card.
- `Ready` and `wait for merge` cards are not shown.

## Methods, for agents and scripts

`rex block call -b <block> <method> '<json>'`. They only read, on purpose, so that the block offers an agent no way to
move a card: `cards`, `selected`, `select {id}`, `open {id?}`, `detail`, `scroll {lines}`, `back`, `refresh`, `help`,
`quit`. Approve, send back and note have no method.

**This is not a lock.** A program that can run `rex` can also press keys in any block (`rex block send-key`), `a` and
`y` included, and Rex does not tell the block who pressed them. It could run `task merge` just as well.

## Tests

`python3 tests/run.py test_rex` (about 25 s) runs this block in a real Rex server of its own, with the real `bin/task` on
the tests' fake GitHub. It is skipped where there is no Rex 1.1, as on CI.

## Compared with task-gpui

The decision view is in task-rs too, and it runs in an ordinary Rex pane, with no plugin: a comment of several lines,
the checklist, the folded parts, and approving a Backlog card. `rex split --ratio 40 -- task-rs tui` opens it beside
your terminal ([rust/README.md](../rust/README.md#open-it-beside-your-work)). This block stays as it is.

The decision view of [task-gpui](../gpui/README.md) is still the better place to decide from. This block has the list,
the report as plain text and the three actions, beside your terminal. It lacks:

| Missing here | Why |
|---|---|
| A comment of several lines | Rex's input takes one line |
| Approving a Backlog card (`task start`) | Not in this first version |
| Please review as a checklist, folded Details and comments, the PR's size and files, the review's verdict on the card | Not built; text only, but possible in a block |
| Links to click, the run's log | Not built |
| The next card to decide opens by itself | Not built: the list comes back |
