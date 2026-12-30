// Blocked reasons, and the next step bin/task next_step() (en) and panel.ts nextStep() (ja) say for them; "" for a
// reason whose next step is not known (it is shown as it is). board.test.tsx holds the mod and the Kiro extension to
// it, and tests/test_task.py holds bin/task: the part after `CASES =` must stay plain JSON.
export const CASES =
[
  {
    "reason": "could not start: agent \"kiro\" is not ready: `kiro-cli whoami` exited 1: Not logged in",
    "en": "kiro is not logged in: log in, then start it again",
    "ja": "kiro がログインしていません。ログインしてから、もう一度始めてください"
  },
  {
    "reason": "could not start: agent \"claude\" is not ready: `claude auth status` exited 1: { |   \"loggedIn\": false, |   \"authMethod\": \"none\"; [runner] fallback codex: not ready either",
    "en": "claude is not logged in: log in, then start it again",
    "ja": "claude がログインしていません。ログインしてから、もう一度始めてください"
  },
  {
    "reason": "could not start: agent \"kiro\" is not ready: `[check] kiro` exited 1: not logged in; run that command yourself to see why; [runner] fallback codex: not ready either",
    "en": "kiro is not logged in: log in, then start it again",
    "ja": "kiro がログインしていません。ログインしてから、もう一度始めてください"
  },
  {
    "reason": "could not start: agent \"codex\" is not ready: `[check] codex` exited 127; run that command yourself to see why",
    "en": "",
    "ja": ""
  },
  {
    "reason": "not enough balance on openai ([balance] openai exited 1, see `task log 12`); add credit, then move the card to Ready again",
    "en": "not enough balance on openai: add credit, then start it again",
    "ja": "openai の残高が足りません。足してから、もう一度始めてください"
  },
  {
    "reason": "not enough balance on openai ([balance] openai exited 1: $0.12 left); add credit, then move the card to Ready again",
    "en": "not enough balance on openai: add credit, then start it again",
    "ja": "openai の残高が足りません。足してから、もう一度始めてください"
  },
  {
    "reason": "could not start: agent \"codex\" is not ready: `codex login status` exited 127: command not found",
    "en": "",
    "ja": ""
  },
  {
    "reason": "could not start: agent \"kiro\" is not ready: `kiro-cli whoami` failed: timed out after 60 seconds",
    "en": "",
    "ja": ""
  },
  {
    "reason": "The login page needs a design decision: is the user logged in at once?",
    "en": "",
    "ja": ""
  }
]
