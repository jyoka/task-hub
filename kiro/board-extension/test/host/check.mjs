// The packaged extension in a real VS Code or Kiro: node test/host/check.mjs <the IDE's CLI>
// e.g. "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code" or /Applications/Kiro.app/Contents/Resources/app/bin/code
// Builds the VSIX, installs it into a throwaway extensions folder and profiles (never the usual ones), and starts the IDE
// with HOME set to a throwaway task-hub (a stand-in `task` that prints a board, a run with a git worktree, its log and
// board-cache.json), twice: suite.cjs drives Goal, Changes, Log and the decision view's command in the extension host, then
// decide.mjs opens cards from the board, presses keys and answers confirmations in a window as a user has it, and prints how
// long the pages took. A last argument, `editors` or `decide`, runs only that part. TASKHUB_HOST_SHOTS=<folder> keeps
// pictures of the second one. Nothing reads the real board, and its actions only reach the stand-in `task`.
import { execFileSync, spawn } from 'node:child_process'
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { until } from './cdp.mjs'
import { decide, writeCards } from './decide.mjs'

const HERE = dirname(fileURLToPath(import.meta.url))
const ROOT = join(HERE, '..', '..')
const DEADLINE_MS = 180_000
const [cli, part] = process.argv.slice(2)
if (!cli || !existsSync(cli) || ![undefined, 'editors', 'decide'].includes(part)) {
  console.error('usage: node test/host/check.mjs <path to the IDE CLI, e.g. .../Contents/Resources/app/bin/code> [editors | decide]')
  process.exit(2)
}

const root = mkdtempSync(join(tmpdir(), 'task-hub-host-'))
const home = join(root, 'home')
const env = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1', GIT_AUTHOR_NAME: 't',
  GIT_AUTHOR_EMAIL: 't@example.com', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.com' }
const g = (cwd, ...args) => execFileSync('git', args, { cwd, env, encoding: 'utf8' })

try {
  // the task: a repo, task-hub's clone of it, the worktree of task 900 with committed and uncommitted work
  const origin = join(root, 'origin')
  mkdirSync(origin)
  g(origin, 'init', '-q', '-b', 'main')
  writeFileSync(join(origin, 'a.txt'), 'one\ntwo\n')
  g(origin, 'add', '-A')
  g(origin, 'commit', '-q', '-m', 'base')
  const clone = join(home, '.local', 'share', 'task-hub', 'repos', 'jyoka', 'demo')
  mkdirSync(dirname(clone), { recursive: true })
  g(root, 'clone', '-q', origin, clone)
  const wt = join(home, '.local', 'share', 'task-hub', 'worktrees', '900')
  g(clone, 'worktree', 'add', '-q', '-b', 'task/900', wt, 'origin/main')
  writeFileSync(join(wt, 'a.txt'), 'one\nTWO\n')
  g(wt, 'commit', '-q', '-am', 'work')
  writeFileSync(join(wt, 'b.txt'), 'untracked\n')
  const state = join(home, '.local', 'state', 'task-hub')
  mkdirSync(join(state, 'runs'), { recursive: true })
  mkdirSync(join(state, 'logs'), { recursive: true })
  const log = join(state, 'logs', '900.log')
  writeFileSync(log, Array.from({ length: 200 }, (_, i) => `· Bash: step ${i}`).join('\n') + '\n')
  writeFileSync(join(state, 'runs', '900.json'), JSON.stringify({ repo: 'jyoka/demo', title: 'Demo task', base: '',
    branch: 'task/900', worktree: wt, log }))
  writeFileSync(join(state, 'board-cache.json'), JSON.stringify({ key: ['jyoka', '2', 'jyoka/tasks'],
    fetched_at: Date.now() / 1000, items: [{ id: 'I1', content: { number: 900, title: 'Demo task',
      url: 'https://github.com/jyoka/tasks/issues/900', body: '### Goal\nMake **demo** work.\n', state: 'OPEN',
      repository: { nameWithOwner: 'jyoka/tasks' } }, status: { name: 'In progress' }, repo: { text: 'jyoka/demo' } }] }))
  // The stand-in `task`: prints the board and the cards of $HOME/fake (decide.mjs writes them), starts nothing. An action
  // only notes that it was asked for, puts the board it leads to (`after`) in place, and marks it changed as bin/task does.
  mkdirSync(join(home, '.local', 'bin'), { recursive: true })
  writeCards(join(home, 'fake'))
  writeFileSync(join(home, '.local', 'bin', 'task'), `#!/bin/sh
cd "$HOME/fake" || exit 1
echo "$*" >> calls
case "$1" in
  list) cat list ;;
  show) sleep "$(cat show-delay)"; cat "show-$2.json"; echo "$2" >> shown ;;
  merge | start | send-back | comment | done)
    cat > text
    [ ! -f after ] || mv after list
    date > "$HOME/.local/state/task-hub/board-cache.stale"
    echo "ok: $1 $2"
    echo "$*" >> acts ;;
  *) exit 2 ;;
esac
`)
  chmodSync(join(home, '.local', 'bin', 'task'), 0o755)

  // the runner extension (just a folder VS Code accepts as extensionDevelopmentPath) and the profile
  const runner = join(root, 'runner')
  mkdirSync(runner)
  writeFileSync(join(runner, 'package.json'), JSON.stringify({ name: 'task-hub-host-check', publisher: 'test',
    version: '0.0.0', engines: { vscode: '^1.90.0' } }))
  // A throwaway profile for each part: no welcome page or onboarding over the editors, and confirmations drawn by the IDE
  // in its window (not by macOS), where decide.mjs can see and answer them. The keychain is a stand-in too: with this HOME
  // there is none, and VS Code would stop at macOS's question about it.
  const extensions = ['--extensions-dir', join(root, 'extensions')]
  const profile = name => {
    mkdirSync(join(root, name, 'User'), { recursive: true })
    writeFileSync(join(root, name, 'User', 'settings.json'), JSON.stringify({ 'workbench.startupEditor': 'none',
      'workbench.welcomePage.experimentalOnboarding': false, 'workbench.welcomePage.walkthroughs.openOnInstall': false,
      'kiro.welcome.showWhatsNew': false, 'window.dialogStyle': 'custom' }))
    return ['--user-data-dir', join(root, name), ...extensions, '--use-mock-keychain', '--skip-welcome', '--skip-release-notes',
      '--disable-telemetry', '--disable-workspace-trust', '--new-window']
  }
  // The IDE started by the CLI stays open: stop every process of this throwaway profile, and wait until they are gone.
  const stop = async name => {
    const running = () => { try { return execFileSync('pgrep', ['-f', `${join(root, name)} `], { encoding: 'utf8' }) !== '' } catch { return false } }
    for (const signal of ['TERM', 'KILL']) {
      try { execFileSync('pkill', [`-${signal}`, '-f', `${join(root, name)} `]) } catch { /* none left */ }
      if (await until(() => !running(), 3000, 100)) return
    }
  }
  const vsix = execFileSync(process.execPath, ['--disable-warning=ExperimentalWarning', join(ROOT, 'scripts', 'package.mjs')],
    { cwd: ROOT, encoding: 'utf8' }).trim().replace(/^wrote /, '')
  execFileSync(cli, [...profile('install'), '--install-extension', vsix, '--force'], { env: { ...env, HOME: home }, stdio: 'inherit',
    timeout: 60_000 })

  let [passed, failed] = [0, 0]
  const check = (name, ok, detail = '') => {
    if (ok) passed++
    else failed++
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail && !ok ? `: ${detail}` : ''}`)
  }

  // Part 1, suite.cjs in the extension host: the commands, and the Goal, Changes and Log tabs
  if (part !== 'decide') {
    const result = join(root, 'result.json')
    // The CLI may return before the IDE does: wait for suite.cjs's result, at most DEADLINE_MS.
    let code = null
    const child = spawn(cli, [...profile('editors'), '--extensionDevelopmentPath', runner, '--extensionTestsPath', join(HERE, 'suite.cjs')],
      { env: { ...env, HOME: home, TASKHUB_HOST_HOME: home, TASKHUB_HOST_WT: wt, TASKHUB_HOST_LOG: log,
        TASKHUB_HOST_RESULT: result }, stdio: 'inherit' })
    child.on('exit', c => { code = c })
    try {
      await until(() => JSON.parse(readFileSync(result, 'utf8')).done, DEADLINE_MS, 200)
    } finally {
      if (code === null) child.kill('SIGKILL')
      await stop('editors')
    }
    if (!existsSync(result)) check('the extension host answers', false, `no result from it (exit ${code})`)
    else {
      const r = JSON.parse(readFileSync(result, 'utf8'))
      console.log(`host: ${r.app} (VS Code API ${r.version})`)
      for (const c of r.results) check(c.name, c.ok, c.detail)
      if (!r.done) check(`the suite finished within ${DEADLINE_MS / 1000} s`, false, 'it stopped after the last line above')
    }
  }

  // Part 2, decide.mjs from outside: the board and the decision view in a window as a user has it
  if (part !== 'editors') {
    writeCards(join(home, 'fake'))
    const child = spawn(cli, [...profile('decide'), '--remote-debugging-port=0', '--disable-background-timer-throttling',
      '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows'], { env: { ...env, HOME: home }, stdio: 'ignore' })
    try {
      await decide({ user: join(root, 'decide'), home, check, shots: process.env.TASKHUB_HOST_SHOTS })
    } catch (e) {
      check('decision view: no exception', false, e.stack)
    } finally {
      child.kill('SIGKILL')
      await stop('decide')
    }
  }
  console.log(failed ? `${failed} failed` : `all ${passed} passed`)
  process.exitCode = failed ? 1 : 0
} finally {
  if (process.env.TASKHUB_HOST_KEEP) console.log(`kept ${root}`)
  else rmSync(root, { recursive: true, force: true })
}
