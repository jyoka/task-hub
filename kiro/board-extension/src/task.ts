// Runs the installed `task` CLI, the only program this extension starts besides the read-only git of src/inspect.ts.
// No `vscode` here, so tests run it as is. The arguments are fixed words and a card's number (checked by the caller);
// a comment's text goes on stdin (`-`), never as an argument, so no shell ever reads it (Windows runs task.cmd through
// cmd.exe, which would).
import { execFile } from 'node:child_process'
import { existsSync } from 'node:fs'
import { homedir } from 'node:os'
import { delimiter, join } from 'node:path'

export type Outcome = { exitCode: number; stdout: string; stderr: string }
export type Ran = Outcome | { reason: string }

// An absolute path, since Kiro started from the Dock may not have the login shell's PATH. On Windows it is
// windows\install.ps1's task.cmd (~\.local\bin\task there is the one for Git Bash, a sh script).
const WINDOWS = process.platform === 'win32'
export const taskPath = (): string => join(homedir(), '.local', 'bin', WINDOWS ? 'task.cmd' : 'task')

// `task` calls gh, which the installer puts in ~/.local/bin: add the usual places after the PATH Kiro has.
const childPath = (): string => {
  const have = (process.env.PATH ?? '').split(delimiter).filter(p => p !== '')
  const more = [join(homedir(), '.local', 'bin'), '/opt/homebrew/bin', '/usr/local/bin'].filter(p => !have.includes(p))
  return [...have, ...more].join(delimiter)
}

// `task show --json` of an Issue with many long comments is more than Node's default 1 MB.
const MAX_BUFFER = 32 * 1024 * 1024

// Node runs a .cmd only through cmd.exe (shell), its path quoted, as it may have spaces. cmd.exe says nothing Node can
// tell from an exit code when the file is not there, so that is looked at first.
export const execTask = (args: string[], timeoutMs: number, stdin?: string): Promise<Ran> => new Promise(resolve => {
  const task = taskPath()
  if (WINDOWS && !existsSync(task)) return resolve({ reason: `${task} がありません` })
  const child = execFile(WINDOWS ? `"${task}"` : task, args, {
    timeout: timeoutMs, maxBuffer: MAX_BUFFER, env: { ...process.env, PATH: childPath() }, shell: WINDOWS,
  }, (err, stdout, stderr) => {
    if (!err) resolve({ exitCode: 0, stdout, stderr })
    else if (err.killed) resolve({ reason: `${Math.round(timeoutMs / 1000)} 秒で終わらなかったので止めました` })
    else if (typeof err.code === 'number') resolve({ exitCode: err.code, stdout, stderr })
    else if (err.code === 'ENOENT') resolve({ reason: `${task} がありません` })
    else resolve({ reason: err.message.split('\n')[0] ?? '' })
  })
  child.stdin?.on('error', () => {}) // a `task` that exits before reading: its exit code tells
  child.stdin?.end(stdin ?? '')
})
