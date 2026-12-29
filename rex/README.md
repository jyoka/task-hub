# task-hub's board as a Rex block (experiment)

The board beside the terminal you work in, as one block (a pane) of [Rex](https://www.superlogical.com/rex/docs).
It has the screen and the keys of [task-rs](../rust/README.md#the-tui): the list, the decision view, a comment of
several lines, and the question before anything runs. task-rs makes the screen (`task-rs tui --frames`), and `init.lua`
only draws it and passes on keys, pastes, clicks and sizes. So the block changes when you update task-rs. Not part of
task-hub, and `task update` does not set it up.

![task-rs in a terminal, and the block, with the same card](screenshots/side-by-side.png)

**Tried with Rex Server 1.1.0-preview.4 (2026-12-29) on macOS.** Block plugins need Rex Server 1.1, which has only
previews so far, and Rex has not documented them: a later version may break this block. The tests run it on a server of
their own; [what nobody has tried in the Rex app](#not-tried-in-the-rex-app) is listed below. The pictures are the real
screens of a made-up board, drawn by Chrome (the left one from what `task-rs tui` writes to a terminal, the others from
`rex block capture --format html`), so the app's font and colors differ.

## Install

1. Get Rex Server 1.1. The app brings its own server: on 2026-12-27 the `stable` and `preview` channels of the Mac app
   had 1.0.1, and only `snapshot` (frequent, likely unstable builds) had 1.1.0-preview.4. In the command palette choose
   Change Update Channel, then Restart Server. **Finish what runs inside Rex first: a restart ends it.**
   `rex server status` shows the version that runs.
2. Install task-rs, a version with `tui --frames`. **`task-rs-v0.4.2` does not have it yet:** use a newer release
   ([how to install it](../rust/README.md#install-the-binary-no-rust-needed)), or, until there is one,
   [build it](../rust/README.md#build-from-source) and give its path in step 4. With one
   that is too old, the block says so.
3. Link this folder into Rex's config, from the task-hub clone you want to use:

   ```sh
   ln -s "$PWD/rex" ~/.config/rex/task-hub
   ```

4. Add this to `~/.config/rex/init.lua`. **Keep the `if`:** a Rex older than 1.1 has no `rex.plugin`, and without it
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

   `PATH` must find `task-rs`, `task`, `gh`, `git` and your agents: a run that Send back starts inherits it. Compare it
   with `echo $PATH` in your terminal. Two more settings for `env`, each a command or a path:

   | Setting | Default | What it is |
   |---|---|---|
   | `TASK_BLOCK_TASK_RS` | `task-rs` | The program that makes the screen, such as `/path/to/task-hub/rust/target/release/task-rs` |
   | `TASK_BLOCK_TASK` | `task` | The `task` that an approval, a send-back and a note run |

5. Check it, load it, and open the block beside the focused pane, in 40% of the width:

   ```sh
   rex config check
   rex config reload
   rex block new --ratio 40 jyoka.task-hub.board
   ```

After an update of task-rs, close the block and open it again: one that is open stays on the old version.

### Remove

Close the block (`q`), delete the lines from `~/.config/rex/init.lua`, then:

```sh
rm ~/.config/rex/task-hub     # the link only
rex config reload
```

To go back to a stable Rex, change the update channel back. The block writes no files of its own (Rex keeps the selected
card in its saved session). task-rs stays, with its own folder `~/.local/state/task-hub/task-rs/`.

### Try it without touching your Rex

The server is also one program, which runs beside the app's. The tests look for it here:

```sh
curl -fsSL https://blob.superlogical.com/api/releases/rex/preview   # the newest preview: downloadUrl and sha256
mkdir -p ~/.local/share/rex-preview/1.1.0-preview.4                 # unzip rex-darwin-arm64.zip here
python3 tests/run.py test_rex                                       # needs cargo too
```

Do not put it on your `PATH` or in `~/.local/bin`: a Rex on another device that connects over SSH would pick it up.
Remove it with `rm -r ~/.local/share/rex-preview`.

## Keys

They are task-rs's, and the bottom rows of the screen show them: [on the board](../rust/README.md#keys-on-the-board),
[in the decision view](../rust/README.md#the-decision-view), and [to approve, send back or
note](../rust/README.md#approve-send-back-note). `q` closes the block. A click ticks an item of the checklist or folds a
part, and the wheel scrolls.

![The board](screenshots/list.png)

![A comment of two lines](screenshots/comment.png)

An action first shows the card, the command and your text. Only `y` runs it, `n` or Esc goes back to the text.

![The question before a card is sent back](screenshots/confirm.png)

What is different from `task-rs tui` in a terminal:

- **`g` does not open Lazygit**, which needs a terminal. The bottom row says so.
- **Keys sent faster than Rex passes them on are lost.** Rex holds 64 for a block. Typing does not get there; a program
  that sends 200 at once does. A paste is one event, so a long one arrives whole.
- **A text you have not sent is lost** when the block is closed (`q` asks first), when task-rs ends, and when `rex config reload` restarts
  the plugin (it does only after a file of the plugin changed). The block comes back on the same card.
- **An action goes on to its end** when the block closes or the plugin restarts. After a restart the block says which
  one ran: check the card before you run it again.
- The cursor is a reversed cell, because Rex gives a block no cursor.

## When task-rs is missing, too old, or ends

The block says why and what to do. `r` starts it again, `q` closes the block. Nothing starts it again by itself, so a
task-rs that cannot run does not run in circles.

![A task-rs that is too old](screenshots/error.png)

## What it reads, and what GitHub is asked

The same as `task-rs tui`: the list is this machine's copy of the board, and GitHub is read only when you open a card,
press `f`, or finish an action ([rust/README.md](../rust/README.md)). The block itself reads no file and calls no command
but `task-rs`, and one `/bin/cat` that waits without doing anything: Rex ends a program when the code that started it
is done, so one piece of code stays, asleep on that `cat`, for all blocks.

Left alone at 120x40, a block, its task-rs and the server's part took 0.75% of one core (40 seconds on an Apple Silicon
Mac, a debug build of task-rs, nobody looking at it).

## Methods, for agents and scripts

`rex block call -b <block> <method> '<json>'`. They only read, on purpose, so that the block offers an agent no way to
move a card. Approve, send back and note have no method.

| Method | Does |
|---|---|
| `cards`, `selected`, `detail` | The open cards; the card the person is on; the open card's Goal and latest report |
| `select {id}`, `open {id?}`, `back` | Go to a card on the board, into it, or back to the board |
| `scroll {lines}`, `refresh`, `help`, `quit` | As the arrow keys, `f`, and `q` do; where the keys are written |

The ones that move the screen say `not now` while the person writes a comment or is asked to confirm something.

**This is not a lock.** A program that can run `rex` can also press keys in any block (`rex block send-key`), `a` and
`y` included, and Rex does not tell the block who pressed them. It could run `task merge` just as well.

## Tests

`python3 tests/run.py -j 4 test_rex` (about 50 s) runs this block in a real Rex server of its own, on made-up boards. It
compares every character and its look with `task-rs tui` in a terminal of the same size, and sends a Japanese comment
back with the real `bin/task` on the tests' fake GitHub. It is skipped where there is no Rex 1.1, as on CI, or no cargo.

### Not tried in the Rex app

The tests send keys, pastes and clicks through the `rex` command, not the app.

| What | How to try it |
|---|---|
| Japanese input: where the text is shown before Enter fixes it. The block cannot tell Rex where its cursor is | Open a card, press `e`, type a Japanese sentence. The fixed text must come into the box as it is |
| How fast the screen follows the keys, near and over SSH | Hold `j` on a long list, then let go: it must stop at once |
| Colors in a light theme, and the font | Look at the board and a card |

## Compared with the others

| | This block | `task-rs tui` in a Rex pane | [task-gpui](../gpui/README.md) |
|---|---|---|---|
| Screen and keys | task-rs's | task-rs's | A window of its own, with a mouse and the system's text input |
| Needs | Rex Server 1.1, task-rs | task-rs ([how to open it](../rust/README.md#open-it-beside-your-work)) | A build of its own |
| Lazygit (`g`) | No | Yes | No |
| Methods for agents | Yes, reading only | No | No |
