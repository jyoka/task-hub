// Runs the built out/extension.js (what goes in the VSIX) against a stand-in for the `vscode` module.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import {
  appendFileSync, chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, statSync, symlinkSync,
  utimesSync, writeFileSync,
} from 'node:fs'
import Module, { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, mock, test } from 'node:test'
import { runInNewContext } from 'node:vm'

import { NONE, pixels, scene } from '../../../claude/task-board/hooks/ship.ts'
import { ROOT, build } from '../scripts/build.mjs'
import { parseList } from '../../../claude/task-board/hooks/parse.ts'
import * as pages from '../src/page.ts'
import { CONFIG, EVENTS, LIST, METRICS, NOW } from './fixtures.ts'

const temps: string[] = []
const temp = (): string => {
  const dir = mkdtempSync(join(tmpdir(), 'task-hub-board-test-'))
  temps.push(dir)
  return dir
}
afterEach(() => {
  for (const dir of temps.splice(0)) rmSync(dir, { recursive: true, force: true })
})

// Just what the extension uses of the VS Code API, recording what it was given. Text document content providers work
// as in VS Code: a document is read once when opened and again when its provider fires onDidChange.
const fakeVscode = () => {
  const seen = { trees: [] as any[], bars: [] as any[], commands: new Map<string, (...args: any[]) => unknown>(),
    opened: [] as string[], webviews: new Map<string, any>(), messages: [] as string[], warnings: [] as string[],
    executed: [] as any[][], shown: [] as any[], pickers: [] as any[], providers: new Map<string, any>(),
    docs: new Map<string, any>(), provided: [] as string[], pending: [] as Promise<unknown>[],
    onChange: [] as Array<(e: any) => void>, editors: [] as any[],
    onTabs: [] as Array<() => void>, onVisible: [] as Array<(eds: any[]) => void>,
    context: new Map<string, unknown>(),
    // the decision view: its panels, what a modal question is answered (one each, in order), the Markdown renderer
    panels: [] as any[], answers: [] as Array<string | undefined>, asked: [] as any[],
    render: undefined as undefined | ((md: string) => string) }
  class EventEmitter {
    listeners: Array<(v?: unknown) => void> = []
    event = (l: (v?: unknown) => void) => (this.listeners.push(l), { dispose: () => {
      this.listeners = this.listeners.filter(x => x !== l)
    } })
    fire(v?: unknown) { for (const l of this.listeners) l(v) }
    dispose() { this.listeners = [] }
  }
  class TreeItem {
    label: string
    collapsibleState: number
    constructor(label: string, collapsibleState = 0) { this.label = label; this.collapsibleState = collapsibleState }
  }
  class ThemeColor {
    id: string
    constructor(id: string) { this.id = id }
  }
  class ThemeIcon {
    id: string
    color?: ThemeColor
    constructor(id: string, color?: ThemeColor) { this.id = id; this.color = color }
  }
  class MarkdownString {
    value: string
    constructor(value: string) { this.value = value }
  }
  class Range {
    start: { line: number; character: number }
    constructor(line: number, character: number) { this.start = { line, character } }
  }
  class TabInputText {
    uri: any
    constructor(uri: any) { this.uri = uri }
  }
  const uri = ({ scheme, path, query = '' }: { scheme: string; path: string; query?: string }) =>
    ({ scheme, path, query, toString: () => `${scheme}:${path}${query ? `?${query}` : ''}` })
  const provide = async (u: any): Promise<string> => {
    seen.provided.push(u.toString())
    return seen.providers.get(u.scheme).provideTextDocumentContent(u)
  }
  const openDoc = async (u: any) => {
    const key = u.toString()
    if (!seen.docs.has(key)) {
      const text = await provide(u)
      seen.docs.set(key, { uri: u, text, languageId: u.path.endsWith('.md') ? 'markdown' : 'plaintext',
        getText() { return this.text }, get lineCount() { return this.text.split('\n').length } })
    }
    return seen.docs.get(key)
  }
  const window = {
    activeTextEditor: undefined as any,
    visibleTextEditors: [] as any[],
    createTreeView: (id: string, { treeDataProvider }: any) => {
      const tree = { id, provider: treeDataProvider, description: '', message: undefined as string | undefined, visible: true,
        badge: undefined as unknown, dispose() {} }
      seen.trees.push(tree)
      return tree
    },
    createStatusBarItem: () => {
      const bar = { text: '', tooltip: '', command: '', backgroundColor: undefined, shown: false,
        show() { this.shown = true }, dispose() {} }
      seen.bars.push(bar)
      return bar
    },
    registerWebviewViewProvider: (id: string, provider: unknown) => (seen.webviews.set(id, provider), { dispose() {} }),
    showInformationMessage: async (text: string) => (seen.messages.push(text), undefined),
    showWarningMessage: async (text: string, ...rest: any[]) => {
      if (rest[0]?.modal) {
        seen.asked.push({ text, detail: rest[0].detail, choices: rest.slice(1) })
        return seen.answers.shift()
      }
      seen.warnings.push(text)
      return undefined
    },
    // A WebviewPanel: what the extension posts is kept in `posted`; `send` is the page's script posting a message.
    createWebviewPanel: (viewType: string, title: string, column: unknown, options: any) => {
      const on = { message: [] as Array<(m: unknown) => void>, dispose: [] as Array<() => void> }
      const panel = {
        viewType, title, column, options, revealed: 0, disposed: false, visible: true, posted: [] as any[],
        webview: {
          html: '', cspSource: 'vscode-webview://x',
          asWebviewUri: (u: { path: string }) => ({ toString: () => `vscode-webview://x${u.path}` }),
          postMessage: async (m: unknown) => (panel.posted.push(m), true),
          onDidReceiveMessage: (l: (m: unknown) => void) => (on.message.push(l), { dispose() {
            on.message = on.message.filter(x => x !== l)
          } }),
        },
        reveal() { this.revealed++ },
        onDidDispose: (l: () => void) => (on.dispose.push(l), { dispose() {} }),
        dispose() { if (!this.disposed) { this.disposed = true; for (const l of on.dispose) l() } },
        // as media/decide.js: each message names the card of the page it comes from, a draft also how often it was sent
        send: (m: any) => {
          const card = panel.webview.html.match(/<body data-card="(\d+)"/)?.[1]
          const sent = panel.webview.html.match(/data-sent="(\d+)"/)?.[1]
          for (const l of on.message) l({ card, ...(m.type === 'draft' ? { sent } : {}), ...m })
        },
      }
      seen.panels.push(panel)
      return panel
    },
    showTextDocument: async (document: any, options: unknown) => {
      seen.shown.push({ uri: document.uri.toString(), options })
      const editor = { document, revealed: [] as number[], revealRange(r: Range) { this.revealed.push(r.start.line) } }
      seen.editors.push(editor)
      window.visibleTextEditors.push(editor)
      window.activeTextEditor = editor
      for (const l of seen.onTabs) l()
      return editor
    },
    createQuickPick: () => {
      const on = { accept: [] as Array<() => void>, hide: [] as Array<() => void> }
      const p = { title: '', placeholder: '', items: [] as any[], activeItems: [] as any[], matchOnDescription: false,
        ignoreFocusOut: false, visible: false, disposed: false,
        show() { this.visible = true; seen.pickers.push(this) },
        hide() { if (this.visible) { this.visible = false; for (const l of on.hide) l() } },
        dispose() { this.disposed = true },
        onDidAccept: (l: () => void) => (on.accept.push(l), { dispose() {} }),
        onDidHide: (l: () => void) => (on.hide.push(l), { dispose() {} }),
        accept(label: string) { this.activeItems = this.items.filter((i: any) => i.label === label); for (const l of on.accept) l() } }
      return p
    },
    showQuickPick: async () => undefined,
    showInputBox: async () => undefined,
    onDidChangeActiveTextEditor: () => ({ dispose() {} }),
    onDidChangeVisibleTextEditors: (l: (eds: any[]) => void) => (seen.onVisible.push(l), { dispose() {} }),
    // one tab per editor shown
    tabGroups: {
      get all() { return [{ tabs: window.visibleTextEditors.map(e => ({ input: new TabInputText(e.document.uri) })) }] },
      onDidChangeTabs: (l: () => void) => (seen.onTabs.push(l), { dispose() {} }),
    },
  }
  const vscode = {
    EventEmitter, TreeItem, ThemeIcon, ThemeColor, MarkdownString, Range, TabInputText, StatusBarAlignment: { Left: 1, Right: 2 },
    TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 }, TextEditorRevealType: { Default: 0 },
    QuickPickItemKind: { Separator: -1 }, ViewColumn: { Active: -1 },
    Uri: {
      parse: (url: string) => ({ url }),
      joinPath: (base: { path: string }, ...parts: string[]) => ({ path: [base.path, ...parts].join('/') }),
      from: uri,
    },
    env: { openExternal: async (uri: { url: string }) => (seen.opened.push(uri.url), true) },
    window,
    workspace: {
      isTrusted: true,
      registerTextDocumentContentProvider: (scheme: string, provider: any) => {
        seen.providers.set(scheme, provider)
        const sub = provider.onDidChange((u: any) => {
          const doc = seen.docs.get(u.toString())
          if (doc) seen.pending.push(provide(u).then(text => {
            if (text === doc.text) return
            doc.text = text
            for (const l of seen.onChange) l({ document: doc })
          }))
        })
        return { dispose: () => { sub.dispose(); seen.providers.delete(scheme) } }
      },
      openTextDocument: openDoc,
      onDidChangeTextDocument: (l: (e: any) => void) => (seen.onChange.push(l), { dispose() {
        seen.onChange.splice(seen.onChange.indexOf(l), 1)
      } }),
    },
    languages: { setTextDocumentLanguage: async (doc: any, id: string) => (doc.languageId = id, doc) },
    commands: {
      registerCommand: (id: string, fn: (...args: any[]) => unknown) => (seen.commands.set(id, fn), { dispose() {} }),
      executeCommand: async (id: string, ...args: any[]) => {
        seen.executed.push([id, ...args])
        if (id === 'setContext') seen.context.set(args[0], args[1])
        if (id === 'vscode.diff') await Promise.all([openDoc(args[0]), openDoc(args[1])])
        if (id === 'markdown.api.render') return seen.render?.(args[0])
      },
    },
  }
  // The tab of `key` closed. The document stays, as VS Code may keep it for minutes after the tab closes.
  const close = (key: string) => {
    window.visibleTextEditors = window.visibleTextEditors.filter(e => e.document.uri.toString() !== key)
    for (const l of seen.onTabs) l()
  }
  return { vscode, seen, close }
}

// context.globalState, kept in `kept` (shared between activations to stand for the next window), recording each write.
const memento = (kept = new Map<string, unknown>()) => {
  const writes: [string, unknown][] = []
  return { kept, writes, fail: false, keys: () => [...kept.keys()], get: (key: string) => kept.get(key),
    async update(key: string, value: unknown) {
      if (this.fail) throw new Error('cannot write')
      writes.push([key, value])
      kept.set(key, value)
    } }
}
const fakeContext = (globalState = memento()) =>
  ({ subscriptions: [] as Array<{ dispose(): void }>, extensionUri: { path: '/ext' }, globalState })

// A WebviewView as Kiro hands it to resolveWebviewView: what the extension posts is kept in `posted`.
const fakeWebviewView = () => {
  const posted: any[] = []
  const on = { message: (_: unknown) => {}, visibility: () => {}, dispose: () => {} }
  const view = {
    visible: true,
    webview: {
      options: {} as any, html: '', cspSource: 'vscode-webview://x',
      asWebviewUri: (uri: { path: string }) => ({ toString: () => `vscode-webview://x${uri.path}` }),
      postMessage: async (m: unknown) => (posted.push(m), true),
      onDidReceiveMessage: (l: (m: unknown) => void) => (on.message = l, { dispose() {} }),
    },
    onDidChangeVisibility: (l: () => void) => (on.visibility = l, { dispose() {} }),
    onDidDispose: (l: () => void) => (on.dispose = l, { dispose() {} }),
  }
  return { view, posted, send: (m: unknown) => on.message(m),
    setVisible: (v: boolean) => { view.visible = v; on.visibility() }, dispose: () => on.dispose() }
}

// A fresh build each time, so each test gets its own module.
const load = (vscode: unknown): any => {
  const dir = build(temp())
  const original = (Module as any)._load
  ;(Module as any)._load = function (request: string, ...rest: unknown[]) {
    return request === 'vscode' ? vscode : original.call(this, request, ...rest)
  }
  try {
    return createRequire(import.meta.url)(join(dir, 'extension.js'))
  } finally {
    ;(Module as any)._load = original
  }
}

// The fixture's events, moved so that NOW is now: the extension takes the time from the clock.
const eventsNow = (): string => {
  const shift = Date.now() - NOW
  return EVENTS.replace(/"(2026-10-04T[\d:]+Z)"/g, (_, t) => JSON.stringify(new Date(Date.parse(t) + shift).toISOString()))
}
const FILES = async () => ({ events: eventsNow(), metrics: METRICS, ini: CONFIG })
const NO_FILES = async () => ({ events: '', metrics: '', ini: '' })

type Exec = (args: string[], timeoutMs: number, stdin?: string) => Promise<unknown>
const NO_EXEC: Exec = async args => { throw new Error(`task ${args.join(' ')} was not expected`) }
// `watchMs`: how often it looks at task-hub's files. By default never within a test: HOME may be the real one there.
const start = (run: (fresh?: boolean) => Promise<unknown>, read: () => Promise<unknown> = NO_FILES, globalState = memento(),
  exec: Exec = NO_EXEC, watchMs = 3_600_000) => {
  const { vscode, seen, close } = fakeVscode()
  const ext = load(vscode)
  const context = fakeContext(globalState)
  ext.activate(context, run, read, exec, watchMs)
  const provider = () => seen.trees[0].provider
  // The top level, or the children of the node `path` names (labels, from the top).
  const view = (...path: string[]) => {
    let nodes = provider().getChildren()
    for (const label of path) {
      nodes = provider().getChildren(nodes.find((n: any) => provider().getTreeItem(n).label === label))
    }
    return nodes.map((n: unknown) => provider().getTreeItem(n))
  }
  const stop = () => { for (const d of context.subscriptions) d.dispose() }
  // The ship view, opened as Kiro opens it, and told its width as media/ship.js tells it.
  const ship = (columns = 40) => {
    const w = fakeWebviewView()
    seen.webviews.get('taskHub.ship').resolveWebviewView(w.view)
    if (columns > 0) w.send({ type: 'size', columns })
    return w
  }
  return { seen, view, stop, ship, globalState, vscode, close, provider,
    refresh: () => seen.commands.get('taskHub.board.refresh')!() as Promise<void> }
}

test('ビューに並べ、ステータスバーに数を出し、更新ボタンで task list を読み直す', async () => {
  let runs = 0
  const fresh: boolean[] = []
  const { seen, view, stop, refresh } = start(async f => (runs++, fresh.push(f === true), { exitCode: 0, stdout: LIST, stderr: '' }))
  try {
    assert.equal(seen.trees[0].id, 'taskHub.board')
    await refresh() // during the run started by activate: one more after it
    assert.equal(runs, 2)
    assert.deepEqual(fresh, [false, true]) // activate and the minute's look: the shared cache; the button asks GitHub
    const groups = view()
    assert.deepEqual(groups.map((i: any) => [i.label, i.collapsibleState, i.iconPath]), [
      ['要対応 2', 2, undefined], ['実行中 2', 2, undefined], ['待ち 2', 2, undefined], ['Backlog 1', 1, undefined],
      ['その他 1', 1, undefined]])
    const needs = view('要対応 2')
    assert.deepEqual(needs.map((i: any) => i.label), ['#110 画面, 検索', '#75 Test kiro automation workflow'])
    assert.equal(view('待ち 2')[0].description, 'task-hub · wait for merge')
    assert.equal(needs[0].description, 'aica · Blocked · 待ち時間 不明 · 待ち: #109')
    assert.equal(needs[0].iconPath.id, 'error')
    assert.equal(needs[0].iconPath.color.id, 'charts.red')
    assert.equal(needs[0].collapsibleState, 0) // no events.jsonl: nothing under it
    assert.equal(needs[0].tooltip.value, '**#110 画面, 検索**\n\nBlocked · jyoka/aica · 待ち時間 不明 · 待ち: \\#109')
    assert.equal(needs[0].id, 'card/110')
    const running = view('実行中 2')
    assert.deepEqual(running.map((i: any) => i.description), ['aica', 'task-hub · review'])
    assert.equal(running[1].iconPath.color.id, 'terminal.ansiCyan')
    assert.match(seen.trees[0].description, /^\d\d:\d\d 時点$/)
    assert.deepEqual(seen.trees[0].badge, { value: 2, tooltip: '要対応 2 件' })
    const bar = seen.bars[0]
    assert.equal(bar.shown, true)
    assert.equal(bar.text, '$(checklist) task: 実行中2 レビュー待ち1 止まり1')
    assert.equal(bar.command, 'taskHub.board.focus')
    assert.equal(bar.backgroundColor, undefined)
    await refresh()
    assert.equal(runs, 3)
    assert.deepEqual(fresh, [false, true, true])
  } finally {
    stop()
  }
})

test('task list が失敗したら、ビューとステータスバーに読めないことと理由を出す', async () => {
  const stdout = 'error: the board is not configured in ~/.config/task-hub/config.ini\nhelp: add:  [board]  project = <owner>/<project number>\n'
  const { seen, view, stop, refresh } = start(async () => ({ exitCode: 1, stdout, stderr: '' }))
  try {
    await refresh()
    assert.deepEqual(view().map((i: any) => i.label), ['読めませんでした: the board is not configured in ~/.config/task-hub/config.ini'])
    assert.equal(seen.trees[0].badge, undefined)
    assert.match(seen.bars[0].text, /^\$\(warning\) task: 読めない \(the board is not configured/)
    assert.match(seen.bars[0].tooltip, /the board is not configured in ~\/\.config\/task-hub\/config\.ini$/)
    assert.equal(seen.bars[0].backgroundColor.id, 'statusBarItem.warningBackground')
  } finally {
    stop()
  }
})

test('見張りが止まっているかもしれない間だけ、ステータスバーが警告になり、次の確認で消える', async () => {
  let line = 'watch: last check 22:49 (6 min ago); it may have stopped\nhelp: run `task watch` again\n'
  const { seen, view, stop, refresh } = start(async () => ({ exitCode: 0, stdout: LIST + line, stderr: '' }))
  try {
    await refresh()
    assert.match(seen.bars[0].text, /^\$\(warning\) 見張りが止まっているかもしれません \(最後の確認 22:49\) · task: 実行中2/)
    assert.equal(seen.bars[0].backgroundColor.id, 'statusBarItem.warningBackground')
    assert.equal(view()[0].label, '要対応 2')
    line = 'watch: last check 22:56 (less than a min ago)\n'
    await refresh()
    assert.equal(seen.bars[0].text, '$(checklist) task: 実行中2 レビュー待ち1 止まり1')
    assert.equal(seen.bars[0].backgroundColor, undefined)
  } finally {
    stop()
  }
})

test('run がその場で投げても読めないと出し、次の更新でまた実行する', async () => {
  let runs = 0
  const { seen, stop, refresh } = start(() => { runs++; throw new Error('sync') })
  try {
    await refresh()
    assert.equal(runs, 2) // the one activate started, then the button's
    await refresh()
    assert.equal(runs, 3)
    assert.match(seen.bars[0].text, /読めない \(Error: sync\)/)
  } finally {
    stop()
  }
})

test('実行そのものが投げても、読めないと出す', async () => {
  const { seen, view, stop, refresh } = start(async () => { throw new Error('boom') })
  try {
    await refresh()
    assert.deepEqual(view().map((i: any) => i.label), ['読めませんでした: Error: boom'])
    assert.match(seen.bars[0].text, /読めない \(Error: boom\)/)
  } finally {
    stop()
  }
})

test('events と metrics から経過時間・判定・理由・PR を出し、PR の子ノードを押すと既定のブラウザで開く', async () => {
  const { seen, view, stop, refresh } = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }), FILES)
  try {
    await refresh()
    const running = view('実行中 2')
    assert.deepEqual(running.map((i: any) => i.description), ['aica · 12分 / 普段9分', 'task-hub · review · 5分 / 普段 不明'])
    assert.equal(running[0].iconPath.color.id, 'list.warningForeground')
    const needs = view('要対応 2')
    assert.deepEqual(needs.map((i: any) => i.collapsibleState), [2, 2])
    assert.deepEqual(view('要対応 2', '#110 画面, 検索').map((i: any) => i.label), ['理由: 前提の PR #26 が まだマージされていない'])
    const review = view('要対応 2', '#75 Test kiro automation workflow')
    assert.deepEqual(review.map((i: any) => [i.label, i.iconPath.id, i.iconPath.color?.id, i.command]), [
      ['判定: needs changes', 'request-changes', 'charts.yellow', undefined],
      ['PR #36', 'git-pull-request', undefined,
        { command: 'taskHub.board.openPr', title: 'PR を開く', arguments: ['https://github.com/jyoka/task-hub/pull/36'] }],
    ])
    const { command, arguments: args } = review[1].command
    await seen.commands.get(command)!(...args)
    assert.deepEqual(seen.opened, ['https://github.com/jyoka/task-hub/pull/36'])
  } finally {
    stop()
  }
})

test('ファイルを読むところが投げても、一覧は出す', async () => {
  const { seen, view, stop, refresh } = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }),
    async () => { throw new Error('EACCES') })
  try {
    await refresh()
    assert.deepEqual(view().map((i: any) => i.label), ['要対応 2', '実行中 2', '待ち 2', 'Backlog 1', 'その他 1'])
    assert.equal(seen.bars[0].text, '$(checklist) task: 実行中2 レビュー待ち1 止まり1')
  } finally {
    stop()
  }
})

// The real child_process call, with HOME pointing at a stand-in ~/.local/bin/task that records its arguments.
const withHome = async (script: string | null, body: (home: string) => Promise<void>) => {
  const home = temp()
  if (script !== null) {
    mkdirSync(join(home, '.local', 'bin'), { recursive: true })
    writeFileSync(join(home, '.local', 'bin', 'task'), script)
    chmodSync(join(home, '.local', 'bin', 'task'), 0o755)
  }
  const saved = process.env.HOME
  process.env.HOME = home
  try {
    await body(home)
  } finally {
    process.env.HOME = saved
  }
}

test('実行するのは ~/.local/bin/task list だけ(ホームを展開した絶対パス)', async () => {
  const { vscode } = fakeVscode()
  const ext = load(vscode)
  await withHome(`#!/bin/sh\nprintf '%s\\n' "$0" "$@" > "$HOME/argv"\necho 'counts: Blocked=1'\n`, async home => {
    const out = await ext.runTaskList()
    assert.deepEqual(out, { exitCode: 0, stdout: 'counts: Blocked=1\n', stderr: '' })
    assert.equal(readFileSync(join(home, 'argv'), 'utf8'), `${home}/.local/bin/task\nlist\n`)
  })
  await withHome(`#!/bin/sh\necho 'error: no board'\nexit 1\n`, async () => {
    assert.deepEqual(await ext.runTaskList(), { exitCode: 1, stdout: 'error: no board\n', stderr: '' })
  })
  await withHome(null, async home => {
    assert.deepEqual(await ext.runTaskList(), { reason: `${home}/.local/bin/task がありません` })
  })
  // the refresh button: --max-age 0, and without it on a bin/task from before the flag
  await withHome(`#!/bin/sh\nprintf '%s\\n' "$@" >> "$HOME/argv"\necho 'counts: Blocked=1'\n`, async home => {
    assert.deepEqual(await ext.runTaskList(true), { exitCode: 0, stdout: 'counts: Blocked=1\n', stderr: '' })
    assert.equal(readFileSync(join(home, 'argv'), 'utf8'), 'list\n--max-age\n0\n')
  })
  const old = `#!/bin/sh\nprintf '%s\\n' "$*" >> "$HOME/argv"\n[ "$2" = --max-age ] && { echo 'error: unknown flag --max-age for \`list\`'; exit 2; }\necho 'counts: Blocked=1'\n`
  await withHome(old, async home => {
    assert.deepEqual(await ext.runTaskList(true), { exitCode: 0, stdout: 'counts: Blocked=1\n', stderr: '' })
    assert.equal(readFileSync(join(home, 'argv'), 'utf8'), 'list --max-age 0\nlist\n')
  })
})

// Windows: windows\install.ps1's ~\.local\bin\task.cmd, which Node runs only through cmd.exe, from a home with a space
// and Japanese in its name (as C:\Users\<名前>). Run by .github/workflows/windows.yml.
// The stand-in writes its arguments by (echo %*)>>: `echo list --max-age 0>>` would redirect stream 0.
test('Windows: ~\\.local\\bin\\task.cmd list を cmd.exe で動かす', { skip: process.platform !== 'win32' && 'Windows only' }, async () => {
  const { vscode } = fakeVscode()
  const ext = load(vscode)
  const saved = process.env.USERPROFILE
  const home = join(temp(), 'ユー ザー')
  const bin = join(home, '.local', 'bin')
  process.env.USERPROFILE = home
  try {
    mkdirSync(bin, { recursive: true })
    assert.deepEqual(await ext.runTaskList(), { reason: `${join(bin, 'task.cmd')} がありません` })
    writeFileSync(join(bin, 'task'), '#!/bin/sh\necho wrong\n')  // Git Bash's, not run
    writeFileSync(join(bin, 'task.cmd'), '@echo off\r\n(echo %*)>> "%USERPROFILE%\\argv"\r\necho counts: Blocked=1\r\n')
    assert.deepEqual(await ext.runTaskList(), { exitCode: 0, stdout: 'counts: Blocked=1\r\n', stderr: '' })
    assert.deepEqual(await ext.runTaskList(true), { exitCode: 0, stdout: 'counts: Blocked=1\r\n', stderr: '' })
    assert.equal(readFileSync(join(home, 'argv'), 'utf8'), 'list\r\nlist --max-age 0\r\n')
    writeFileSync(join(bin, 'task.cmd'), '@echo off\r\necho error: no board\r\nexit /b 1\r\n')
    assert.deepEqual(await ext.runTaskList(), { exitCode: 1, stdout: 'error: no board\r\n', stderr: '' })
  } finally {
    process.env.USERPROFILE = saved
  }
})

test('読むファイルは ~/.local/state/task-hub/ の events.jsonl と metrics.jsonl と config.ini、ないものは空', async () => {
  const { vscode } = fakeVscode()
  const ext = load(vscode)
  await withHome(null, async home => {
    assert.deepEqual(await ext.readFiles(), { events: '', metrics: '', ini: '' })
    mkdirSync(join(home, '.local', 'state', 'task-hub'), { recursive: true })
    writeFileSync(join(home, '.local', 'state', 'task-hub', 'events.jsonl'), '{"broken\n')
    mkdirSync(join(home, '.local', 'state', 'task-hub', 'metrics.jsonl')) // a directory: readFile fails
    mkdirSync(join(home, '.config', 'task-hub'), { recursive: true })
    writeFileSync(join(home, '.config', 'task-hub', 'config.ini'), CONFIG)
    assert.deepEqual(await ext.readFiles(), { events: '{"broken\n', metrics: '', ini: CONFIG })
  })
})

test('ステータスバーは位置を変えず(左、優先度 100)いつも出し、Blocked があれば「止まり」を出す', async () => {
  const { vscode, seen } = fakeVscode()
  const made: unknown[][] = []
  const create = vscode.window.createStatusBarItem
  vscode.window.createStatusBarItem = (...args: unknown[]) => (made.push(args), create())
  const ext = load(vscode)
  const context = fakeContext()
  const blocked = 'counts: Backlog=0, Ready=0, In progress=0, In review=0, wait for merge=0, Blocked=1\n' +
    'tasks[1]{id,title,status,repo,agent,waits_for}:\n  "109",計測,Blocked,jyoka/aica,"",""\n'
  ext.activate(context, async () => ({ exitCode: 0, stdout: blocked, stderr: '' }), NO_FILES)
  try {
    await (seen.commands.get('taskHub.board.refresh')!() as Promise<void>)
    assert.deepEqual(made, [[1, 100]])
    assert.equal(seen.bars[0].shown, true)
    assert.equal(seen.bars[0].text, '$(checklist) task: 止まり1')
    assert.deepEqual(seen.trees[0].badge, { value: 1, tooltip: '要対応 1 件' })
  } finally {
    for (const d of context.subscriptions) d.dispose()
  }
})

test('素の task を呼ぶコードがない: プロセスを起動するのは task(決まった語だけ)と、読むだけの git の 2 か所だけ', async () => {
  const dir = build(temp())
  const sources = [...readdirSync(join(ROOT, 'src')).map(f => join(ROOT, 'src', f)),
    ...readdirSync(dir).map(f => join(dir, f))]
  const calls = sources.flatMap(f => readFileSync(f, 'utf8').match(/\b(execFile|execFileSync|exec|execSync|spawn|spawnSync|fork)\(.*/g) ?? [])
  assert.equal(calls.length, 4) // src/task.ts, src/inspect.ts and their out/*.js
  // the shell only on Windows, for task.cmd (cmd.exe); the arguments are what execTask is given
  assert.deepEqual(calls.filter(c => /^execFile\(WINDOWS \? `"\$\{task\}"` : task, args, \{$/.test(c)).length, 2)
  // and execTask (or the decision view's taskCli, which is execTask) is given only these: list [--max-age 0],
  // show <id> --json [--files], and argsOf()'s merge <id>, send-back <id> -, comment <id> -, start <id>, done <id>
  const given = sources.filter(f => f.endsWith('.ts')).flatMap(f =>
    readFileSync(f, 'utf8').match(/\b(?:execTask|taskCli)\((?!args:).*?(?=, (?:TIMEOUT_MS|SHOW_MS|ACTION_MS)\b)/g) ?? [])
  assert.deepEqual(given.sort(), ["execTask(['list', ...(fresh ? ['--max-age', '0'] : [])]",
    "taskCli(['show', id, '--json', ...(files ? ['--files'] : [])]", 'taskCli(argsOf(action, given)', 'taskCli(argsOf(action, t.id)'])
  const report = createRequire(import.meta.url)(join(dir, 'report.js'))
  assert.deepEqual([...report.ACTIONS, ...report.ROW_ACTIONS].map((a: string) => report.argsOf(a, '12')),
    [['start', '12'], ['merge', '12'], ['send-back', '12', '-'], ['comment', '12', '-'], ['start', '12'], ['done', '12'],
      ['start', '12'], ['done', '12']])
  assert.deepEqual(calls.filter(c => /^execFile\('git', \[\.\.\.SAFE, '-C', wt, \.\.\.args\], \{$/.test(c)).length, 2)
  for (const f of sources) {
    const text = readFileSync(f, 'utf8')
    if (/const task = /.test(text)) assert.match(text, /const task = taskPath\(\)/)
    assert.doesNotMatch(text, /shell: true/)
    assert.equal((text.match(/shell:/g) ?? []).length, /const task = /.test(text) ? 1 : 0)
    if (/shell:/.test(text)) assert.match(text, /shell: WINDOWS,/)
  }
  // git: only subcommands that read, and never one that writes
  const { vscode } = fakeVscode()
  load(vscode)
  const inspect = createRequire(import.meta.url)(join(dir, 'inspect.js'))
  assert.deepEqual(inspect.READ_ONLY, ['rev-parse', 'merge-base', 'symbolic-ref', 'diff', 'ls-files', 'cat-file'])
  for (const sub of ['add', 'update-index', 'checkout', 'stash', 'reset', 'commit', 'fetch']) {
    await assert.rejects(inspect.git(temp(), [sub]), /は使いません/)
  }
})

test('package.json: 信頼していないワークスペースでは一部だけ動く、engines は Kiro 1.2.4 の 1.131.0 以下', () => {
  const p = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  assert.equal(p.capabilities.untrustedWorkspaces.supported, 'limited')
  assert.match(p.capabilities.untrustedWorkspaces.description, /変更/)
  const [major, minor] = p.engines.vscode.replace(/^\^/, '').split('.').map(Number)
  assert.ok(major === 1 && minor <= 131)
  assert.equal(p.main, './out/extension.js')
  assert.deepEqual(p.dependencies ?? {}, {})
  assert.ok(p.contributes.menus['view/title'].some((m: any) => m.command === 'taskHub.board.refresh' && m.when === 'view == taskHub.board'))
})

const settle = () => new Promise(resolve => setImmediate(resolve))

test('船のビュー: ボードの上の Webview、CSP つきで同梱のスクリプトだけ、場面は mod の ship.ts から', async () => {
  const p = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  assert.deepEqual(p.contributes.views.taskHub.map((v: any) => [v.id, v.type]), [['taskHub.ship', 'webview'], ['taskHub.board', undefined],
    ['taskHub.events', undefined]])
  const { stop, ship, refresh } = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }))
  try {
    await refresh()
    const w = ship(0)
    assert.deepEqual(w.posted, []) // nothing until the script tells the width
    assert.equal(w.view.webview.options.enableScripts, true)
    assert.deepEqual(w.view.webview.options.localResourceRoots, [{ path: '/ext/media' }])
    const html = w.view.webview.html
    const nonce = html.match(/script-src 'nonce-([0-9a-f]{32})'/)?.[1]
    assert.ok(nonce)
    assert.deepEqual(html.match(/<script[^>]*>/g), [`<script nonce="${nonce}" src="vscode-webview://x/ext/media/ship.js">`])
    assert.match(html, /<link rel="stylesheet" href="vscode-webview:\/\/x\/ext\/media\/ship.css">/)
    assert.doesNotMatch(html, /https?:/)

    w.send({ type: 'size', columns: 48 })
    assert.equal(w.posted.length, 1)
    const state = w.posted[0]
    const c = pixels(scene(parseList(LIST, '11:00').cards), 48, 0)
    assert.equal(state.picture.columns, 48)
    assert.deepEqual(state.picture.px, Array.from(c.px, v => v === NONE ? -1 : v))
    assert.deepEqual(state.aboard.map((a: any) => a.label), ['乗組員', '荷', 'SOS', '桟橋'])
    assert.equal(state.hidden, false)
    // the files and messages the script and page need ship in the VSIX's media/
    for (const f of ['ship.js', 'ship.css']) assert.ok(readdirSync(join(ROOT, 'media')).includes(f))
  } finally {
    stop()
  }
})

test('船は毎秒数コマ動き、ビューが見えていないときは描き直さず、見えたら最新を送る', async () => {
  mock.timers.enable({ apis: ['setInterval'] })
  const { stop, ship, refresh } = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }))
  try {
    await refresh()
    const w = ship()
    assert.equal(w.posted.length, 1)
    mock.timers.tick(300)
    mock.timers.tick(300)
    assert.equal(w.posted.length, 3)
    assert.notDeepEqual(w.posted[1].picture.px, w.posted[0].picture.px)
    w.setVisible(false)
    mock.timers.tick(3000)
    await refresh()
    w.send({ type: 'size', columns: 50 })
    assert.equal(w.posted.length, 3)
    w.setVisible(true)
    assert.equal(w.posted.length, 4)
    assert.equal(w.posted[3].picture.columns, 50)
    // the view goes away: nothing more is posted to it
    w.dispose()
    mock.timers.tick(3000)
    assert.equal(w.posted.length, 4)
  } finally {
    stop()
    mock.timers.reset()
  }
})

test('船を隠すボタン: globalState に覚え、隠している間は絵を送らず、次に開いても隠れたまま', async () => {
  mock.timers.enable({ apis: ['setInterval'] })
  const kept = new Map<string, unknown>()
  const first = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }), NO_FILES, memento(kept))
  try {
    await first.refresh()
    const w = first.ship()
    w.send({ type: 'toggle' })
    await settle()
    assert.deepEqual(first.globalState.writes, [['taskHub.shipHidden', true]])
    const last = w.posted.at(-1)
    assert.deepEqual([last.hidden, last.picture, last.aboard], [true, null, []])
    const n = w.posted.length
    mock.timers.tick(3000) // no frames while hidden
    assert.equal(w.posted.length, n)
  } finally {
    first.stop()
  }
  const next = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }), NO_FILES, memento(kept))
  try {
    await next.refresh()
    const w = next.ship()
    assert.deepEqual([w.posted[0].hidden, w.posted[0].picture], [true, null])
    w.send({ type: 'toggle' })
    await settle()
    assert.equal(kept.get('taskHub.shipHidden'), false)
    assert.equal(w.posted.at(-1).picture.columns, 40)
  } finally {
    next.stop()
    mock.timers.reset()
  }
})

test('実績: 解除したら showInformationMessage で 1 回だけ知らせ、globalState に覚え、船の下に並べる', async () => {
  const kept = new Map<string, unknown>()
  const metrics = async () => ({ events: '', metrics: METRICS, ini: '' })
  const first = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }), metrics, memento(kept))
  try {
    await first.refresh()
    const w = first.ship()
    await first.refresh()
    await first.refresh()
    assert.deepEqual(first.seen.messages, ['実績解除: 初航海 claude、初航海 kiro'])
    assert.deepEqual(first.globalState.writes, [['taskHub.badges', ['first-claude', 'first-kiro']]])
    assert.deepEqual(w.posted.at(-1).badges.map((b: any) => b.name), ['初航海 claude', '初航海 kiro'])
  } finally {
    first.stop()
  }
  // the next window: already told, so not again
  const next = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }), metrics, memento(kept))
  try {
    await next.refresh()
    assert.deepEqual(next.seen.messages, [])
    assert.deepEqual(next.globalState.writes, [])
  } finally {
    next.stop()
  }
})

test('実績を globalState に覚えられないときは知らせない(次の更新でまた試す)', async () => {
  const state = memento()
  state.fail = true
  const { seen, stop, refresh } = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }),
    async () => ({ events: '', metrics: METRICS, ini: '' }), state)
  try {
    await refresh()
    assert.deepEqual(seen.messages, [])
    state.fail = false
    await refresh()
    assert.deepEqual(seen.messages, ['実績解除: 初航海 claude、初航海 kiro'])
  } finally {
    stop()
  }
})

// ---------- a card's Goal, Changes and Log ----------

// The board `task list` prints with card 900 (whose run is on this machine) and card 901 (never run here).
const INSPECT_LIST = 'counts: In progress=1, Blocked=1\ntasks[2]{id,title,status,repo,agent,waits_for}:\n' +
  '  "900",Demo task,In progress,jyoka/demo,claude,""\n  "901",Other task,Blocked,jyoka/demo,claude,""\n'
const inspectRun = async () => ({ exitCode: 0, stdout: INSPECT_LIST, stderr: '' })

// git with no global or system config (no signing, no hooks of the user's), as task-hub's own clone would be.
const GIT_ENV = { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1', GIT_AUTHOR_NAME: 't',
  GIT_AUTHOR_EMAIL: 't@example.com', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@example.com' }
const g = (cwd: string, ...args: string[]): string => execFileSync('git', args, { cwd, env: GIT_ENV, encoding: 'utf8' })

// A HOME as task-hub leaves it for task 900: its repo cloned under share/repos, its worktree on task/900 from
// origin/main, runs/900.json, logs/900.log and board-cache.json. origin/main moved on after the task branched.
const taskHome = (home: string, { base = '' } = {}) => {
  const origin = join(home, 'origin')
  mkdirSync(origin)
  g(origin, 'init', '-q', '-b', 'main')
  writeFileSync(join(origin, 'a.txt'), 'one\ntwo\n')
  writeFileSync(join(origin, 'b.txt'), 'gone soon\n')
  writeFileSync(join(origin, 'd.txt'), 'dee\n')
  writeFileSync(join(origin, 'same.txt'), 'unchanged\n')
  g(origin, 'add', '-A')
  g(origin, 'commit', '-q', '-m', 'base')
  const clone = join(home, '.local', 'share', 'task-hub', 'repos', 'jyoka', 'demo')
  mkdirSync(join(clone, '..'), { recursive: true })
  g(home, 'clone', '-q', origin, clone)
  const wt = join(home, '.local', 'share', 'task-hub', 'worktrees', '900')
  g(clone, 'worktree', 'add', '-q', '-b', 'task/900', wt, 'origin/main')
  writeFileSync(join(origin, 'upstream.txt'), 'not the task\n')
  g(origin, 'add', '-A')
  g(origin, 'commit', '-q', '-m', 'upstream')
  g(clone, 'fetch', '-q')
  const state = join(home, '.local', 'state', 'task-hub')
  mkdirSync(join(state, 'runs'), { recursive: true })
  mkdirSync(join(state, 'logs'), { recursive: true })
  const log = join(state, 'logs', '900.log')
  writeFileSync(join(state, 'runs', '900.json'), JSON.stringify({ repo: 'jyoka/demo', title: 'Demo task', agent: 'claude',
    base, branch: 'task/900', worktree: wt, log, pr: '', stage: 'agent' }))
  const item = (repo: string, n: number, body: string) => ({ id: `I${n}${repo}`, content: { number: n, title: 'Demo task',
    url: `https://github.com/${repo}/issues/${n}`, body, state: 'OPEN', repository: { nameWithOwner: repo } },
    status: { name: 'In progress' }, repo: { text: 'jyoka/demo' } })
  writeFileSync(join(state, 'board-cache.json'), JSON.stringify({ key: ['jyoka', '2', 'jyoka/tasks'],
    fetched_at: Date.now() / 1000 - 300,
    items: [item('jyoka/other', 900, 'NOT THIS ONE'), item('jyoka/tasks', 900, '### Goal\nMake **demo** work.\n')] }))
  return { wt, clone, origin, state, log }
}

// The task's committed and uncommitted work, in every kind git has.
const work = (wt: string) => {
  writeFileSync(join(wt, 'a.txt'), 'one\nTWO\n')
  rmSync(join(wt, 'b.txt'))
  writeFileSync(join(wt, 'c.txt'), 'new file\n')
  writeFileSync(join(wt, 'bin.dat'), Buffer.from([0, 1, 2, 3, 0, 255]))
  writeFileSync(join(wt, 'big.txt'), 'x'.repeat(1024 * 1024 + 10))
  g(wt, 'add', '-A')
  g(wt, 'commit', '-q', '-m', 'task work')
  writeFileSync(join(wt, 'd.txt'), 'dee changed, not staged\n')
  writeFileSync(join(wt, 'e.txt'), 'staged, not committed\n')
  g(wt, 'add', 'e.txt')
  writeFileSync(join(wt, 'f.txt'), 'untracked\n')
  writeFileSync(join(wt, '.task-report.md'), '## Report\n')
}

// What inspection must leave as it found it: the index (bytes and time), HEAD, every ref, and what git status says.
const gitState = (wt: string) => {
  const index = g(wt, 'rev-parse', '--git-path', 'index').trim()
  const path = index.startsWith('/') ? index : join(wt, index)
  return { index: createHash('sha256').update(readFileSync(path)).digest('hex'), mtime: statSync(path).mtimeMs,
    head: g(wt, 'rev-parse', 'HEAD'), refs: g(wt, 'for-each-ref'),
    status: execFileSync('git', ['status', '--porcelain', '-uall'], { cwd: wt, env: { ...GIT_ENV, GIT_OPTIONAL_LOCKS: '0' },
      encoding: 'utf8' }) }
}

// Waits for `cond` at most `ms`: a log tab is updated by fs.watchFile, which looks once a second.
const until = async (cond: () => boolean, ms = 5000) => {
  const end = Date.now() + ms
  while (!cond()) {
    if (Date.now() > end) throw new Error(`not within ${ms} ms`)
    await new Promise(r => setTimeout(r, 25))
  }
}
// Waits for both sides of a diff: they are read at the same time, and either one may be open first.
const bothOpen = (b: ReturnType<typeof start>, left: any, right: any) =>
  until(() => [left, right].every(u => b.seen.docs.has(u.toString())))
const cardNode = (b: ReturnType<typeof start>, id: string) => {
  const groups = b.provider().getChildren()
  return groups.flatMap((gr: any) => b.provider().getChildren(gr)).find((n: any) => n.task === id)
}

// task-hub's folder in a HOME of its own, with the files the extension looks at: every 20 ms here, every second in Kiro.
const WATCH_MS = 20
const watched = async (body: (state: string) => Promise<void>, files = true) => withHome(null, async home => {
  const state = join(home, '.local', 'state', 'task-hub')
  if (files) {
    mkdirSync(join(state, 'runs'), { recursive: true })
    for (const f of ['board-cache.json', 'board-cache.stale', 'events.jsonl']) writeFileSync(join(state, f), '')
  }
  await body(state)
})
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms))
let later = 0
// A new modification time, as a write gives it; each one differs from those before.
const touch = (path: string) => utimesSync(path, new Date(), new Date(Date.now() + ++later * 1000))

test('手元のファイル: どれか 1 つの更新時刻が変わると、見張りの 3 回以内に task list を呼ぶ(--max-age 0 なし)', async () => {
  for (const name of ['board-cache.json', 'board-cache.stale', 'events.jsonl', 'runs']) {
    await watched(async state => {
      // The looks are counted, not timed: a CI machine may be slow. setInterval is the extension's only use of WATCH_MS.
      let looks = 0
      const set = globalThis.setInterval
      const spy = mock.method(globalThis, 'setInterval', (fn: () => void, ms: number) =>
        set(ms === WATCH_MS ? () => { looks++; fn() } : fn, ms))
      const fresh: Array<[boolean, number]> = []
      const b = start(async f => (fresh.push([f === true, looks]), listRun()), NO_FILES, memento(), NO_EXEC, WATCH_MS)
      try {
        await until(() => fresh.length === 1 && looks >= 2)
        const before = looks
        touch(join(state, name))
        await until(() => fresh.length === 2)
        assert.equal(fresh[1][0], false, name)
        assert.ok(fresh[1][1] - before <= 3, `${name}: ${fresh[1][1] - before} looks`)
        await sleep(WATCH_MS * 8)
        assert.equal(fresh.length, 2, `${name}: once for one change`)
      } finally {
        b.stop()
        spy.mock.restore()
      }
    })
  }
})

test('手元のファイル: runs/ の中のファイルが置き換わっても(task の書き方)task list を呼ぶ', async () => {
  await watched(async state => {
    writeFileSync(join(state, 'runs', '900.json'), '{"stage": "agent"}')
    let runs = 0
    const b = start(async () => (runs++, listRun()), NO_FILES, memento(), NO_EXEC, WATCH_MS)
    try {
      await sleep(WATCH_MS * 4)
      assert.equal(runs, 1)
      writeFileSync(join(state, 'runs', '.900.json.1.tmp'), '{"stage": "review"}') // write_atomic in bin/task_hub.py
      renameSync(join(state, 'runs', '.900.json.1.tmp'), join(state, 'runs', '900.json'))
      await until(() => runs >= 2)
    } finally {
      b.stop()
    }
  })
})

test('手元のファイル: 何も変わらなければ task list を呼ばない。ファイルもフォルダもなければ変化なし、できたら呼ぶ', async () => {
  await watched(async () => {
    let runs = 0
    const b = start(async () => (runs++, listRun()), NO_FILES, memento(), NO_EXEC, WATCH_MS)
    try {
      await sleep(WATCH_MS * 15)
      assert.equal(runs, 1) // only the one when it starts
    } finally {
      b.stop()
    }
  })
  await watched(async state => {
    let runs = 0
    const b = start(async () => (runs++, listRun()), NO_FILES, memento(), NO_EXEC, WATCH_MS)
    try {
      await sleep(WATCH_MS * 15)
      assert.equal(runs, 1)
      mkdirSync(state, { recursive: true })
      writeFileSync(join(state, 'board-cache.json'), '{}')
      await until(() => runs === 2)
      rmSync(join(state, 'board-cache.json')) // gone: no change
      await sleep(WATCH_MS * 8)
      assert.equal(runs, 2)
    } finally {
      b.stop()
    }
  }, false)
})

test('手元のファイル: task list が動いている間の変化は何度でも、終わったあとの 1 回にまとまる。同時に 2 つ動かない', async () => {
  await watched(async state => {
    let runs = 0
    let now = 0
    let most = 0
    const ends: Array<() => void> = []
    const b = start(async () => {
      runs++
      most = Math.max(most, ++now)
      await new Promise<void>(r => ends.push(r))
      now--
      return listRun()
    }, NO_FILES, memento(), NO_EXEC, WATCH_MS)
    try {
      await until(() => runs === 1)
      await sleep(WATCH_MS * 3)
      for (const f of ['board-cache.stale', 'events.jsonl', 'board-cache.json', 'runs']) {
        touch(join(state, f))
        await sleep(WATCH_MS * 3)
      }
      assert.equal(runs, 1) // it waits for the one that runs
      ends[0]()
      await until(() => runs === 2)
      await sleep(WATCH_MS * 3)
      ends[1]()
      await sleep(WATCH_MS * 8)
      assert.equal(runs, 2)
      assert.equal(most, 1)
    } finally {
      b.stop()
      for (const end of ends) end()
    }
  })
})

test('手元のファイル: 拡張を閉じると見るのをやめ、タイマーが残らない。待っていた読み直しもしない', async () => {
  await watched(async state => {
    const on = new Set<unknown>()
    const [set, clear] = [globalThis.setInterval, globalThis.clearInterval]
    const spies = [mock.method(globalThis, 'setInterval', (fn: () => void, ms: number) => {
      const t = set(fn, ms)
      on.add(t)
      return t
    }), mock.method(globalThis, 'clearInterval', (t: any) => { on.delete(t); clear(t) })]
    let runs = 0
    let end = () => {}
    const b = start(async () => {
      runs++
      await new Promise<void>(r => { end = r })
      return listRun()
    }, NO_FILES, memento(), NO_EXEC, WATCH_MS)
    try {
      await until(() => runs === 1)
      assert.equal(on.size, 3) // the files, the minute's look, the ship's frames
      await sleep(WATCH_MS * 3)
      touch(join(state, 'board-cache.stale'))
      await sleep(WATCH_MS * 4) // seen, and waiting for the run to end
      b.stop()
      assert.equal(on.size, 0)
      end()
      touch(join(state, 'events.jsonl'))
      await sleep(WATCH_MS * 8)
      assert.equal(runs, 1)
    } finally {
      b.stop()
      end()
      for (const s of spies) s.mock.restore()
    }
  })
})

// ---------- the events, under the board ----------

// events.jsonl as task-hub appends to it: line n (from 1) is of card `id`, one minute after the line before.
const eventLine = (n: number, id: string, event = 'Ready', more = {}): string => JSON.stringify({
  time: new Date(Date.now() - (1000 - n) * 60_000).toISOString().replace(/\.\d+Z$/, 'Z'), id, title: `card ${id} line ${n}`,
  repo: 'jyoka/task-hub', event, ...more }) + '\n'
const readOf = (events: string) => async () => ({ events, metrics: '', ini: '' })
const eventsView = (b: ReturnType<typeof start>) => {
  const tree = b.seen.trees.find((t: any) => t.id === 'taskHub.events')
  assert.ok(tree, 'the events view')
  const items = (): any[] => tree.provider.getChildren().map((n: unknown) => tree.provider.getTreeItem(n))
  return { tree, items, lines: (): number[] => items().map(i => Number(i.tooltip.match(/ line (\d+)/)[1])) }
}
const down = (from: number, to: number): number[] => Array.from({ length: from - to + 1 }, (_, i) => from - i)

test('出来事のビュー: ボードの下に、最新 50 を新しい順に出す', async () => {
  const p = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  assert.deepEqual(p.contributes.views.taskHub.map((v: any) => v.id), ['taskHub.ship', 'taskHub.board', 'taskHub.events'])
  const text = down(60, 1).reverse().map(n => eventLine(n, String(n % 2 ? 75 : 110))).join('') +
    eventLine(998, '110', 'Blocked', { reason: 'needs a key\nfrom you', pr: 'https://github.com/jyoka/task-hub/pull/26' })
  const b = start(listRun, readOf(text))
  try {
    await b.refresh()
    const { items, lines, tree } = eventsView(b)
    assert.deepEqual(lines(), [998, ...down(60, 12)]) // 50 of them
    const [first, second] = items()
    assert.equal(first.label, '#110 Blocked')
    assert.equal(first.description, '2分前 · card 110 line 998 · needs a key from you · PR #26')
    assert.match(first.tooltip, /^#110 card 110 line 998\nBlocked · \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\nneeds a key\nfrom you\nhttps:\/\/github\.com\/jyoka\/task-hub\/pull\/26$/)
    assert.deepEqual([first.iconPath.id, first.iconPath.color.id, first.collapsibleState], ['error', 'charts.red', 0])
    assert.deepEqual([second.label, second.description], ['#110 Ready', '15時間前 · card 110 line 60'])
    assert.equal(new Set(items().map(i => i.id)).size, 50)
    assert.deepEqual([tree.description, tree.message], ['', undefined])
  } finally {
    b.stop()
  }
})

test('出来事のビュー: カードで絞ると、そのカードのものだけを 50 より古くても出し、戻すと全部のカードに戻る', async () => {
  const p = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  const { menus, commands } = p.contributes
  assert.deepEqual(menus['view/item/context'].filter((m: any) => m.command === 'taskHub.events.only').map((m: any) => [m.when, m.group]),
    [['view == taskHub.board && viewItem =~ /^taskHub\\.card/', 'task@5']]) // the right-click menu, on every card
  assert.deepEqual(menus['view/title'].filter((m: any) => m.command === 'taskHub.events.all').map((m: any) => [m.when, m.group]),
    [['view == taskHub.events && taskHub.eventsFiltered', 'navigation']])
  assert.ok(commands.find((c: any) => c.command === 'taskHub.events.all').icon) // a button
  // card 11 is not card 110; card 75 has 60 events, all older than the newest 50
  const text = eventLine(1, '110') + down(61, 2).reverse().map(n => eventLine(n, '75')).join('') +
    down(121, 62).reverse().map(n => eventLine(n, '11')).join('') + eventLine(122, '110')
  const b = start(listRun, readOf(text))
  try {
    await b.refresh()
    const { items, lines, tree } = eventsView(b)
    const all = [122, ...down(121, 73)]
    assert.deepEqual(lines(), all)
    assert.equal(b.seen.context.get('taskHub.eventsFiltered'), false)
    let drawn = 0
    tree.provider.onDidChangeTreeData(() => { drawn++ })
    await b.seen.commands.get('taskHub.events.only')!(cardNode(b, '110'))
    assert.equal(drawn, 1)
    assert.deepEqual(lines(), [122, 1])
    assert.equal(items()[0].description, '14時間前') // the title is the card's own: not on every row
    assert.equal(tree.description, '#110 だけ')
    assert.equal(b.seen.context.get('taskHub.eventsFiltered'), true)
    await b.refresh() // the filter stays
    assert.deepEqual(lines(), [122, 1])
    await b.seen.commands.get('taskHub.events.only')!(cardNode(b, '75')) // another card, without going back first
    assert.deepEqual(lines(), down(61, 2)) // all 60 of them
    await b.seen.commands.get('taskHub.events.only')!(cardNode(b, '111'))
    assert.deepEqual([lines(), tree.message], [[], '#111 の出来事は、このマシンにはまだありません。'])
    await b.seen.commands.get('taskHub.events.all')!()
    assert.deepEqual(lines(), all)
    assert.deepEqual([tree.description, tree.message], ['', undefined])
    assert.equal(b.seen.context.get('taskHub.eventsFiltered'), false)
  } finally {
    b.stop()
  }
})

test('出来事のビュー: 畳んであるときに絞ると、開いて見せる。見えていればフォーカスを動かさない', async () => {
  const b = start(listRun, readOf(eventLine(1, '110')))
  try {
    await b.refresh()
    const { tree } = eventsView(b)
    const focused = () => b.seen.executed.filter(([id]) => id === 'taskHub.events.focus').length
    await b.seen.commands.get('taskHub.events.only')!(cardNode(b, '110'))
    assert.equal(focused(), 0)
    tree.visible = false
    await b.seen.commands.get('taskHub.events.only')!(cardNode(b, '110'))
    assert.equal(focused(), 1)
  } finally {
    b.stop()
  }
})

test('出来事のビュー: 壊れた行、出来事でない行は飛ばし、残りを出す。読めない時刻はそのまま出す', async () => {
  const text = eventLine(1, '75') + '{"time": "2026-10-04T10:1\n1\n[]\nnull\n\n{}\n{"id": 5, "event": ["Ready"]}\n' +
    eventLine(2, '75', 'merged', { time: 'soon', title: null, reason: { a: 1 }, pr: 7 }) + eventLine(3, '110') + '{"time": "2026-1'
  const b = start(listRun, readOf(text))
  try {
    await b.refresh()
    const { items } = eventsView(b)
    assert.deepEqual(items().map(i => i.label), ['#110 Ready', '#75 merged', '#75 Ready'])
    assert.deepEqual([items()[1].description, items()[1].tooltip], ['soon', '#75\nmerged · soon'])
  } finally {
    b.stop()
  }
})

test('出来事のビュー: ファイルがなければ空。できて、行が足されると、見張りが描き直す', async () => {
  await watched(async state => {
    const { readFiles } = load(fakeVscode().vscode) // the real one: it reads this HOME
    const b = start(listRun, readFiles, memento(), NO_EXEC, WATCH_MS)
    try {
      const { tree, items, lines } = eventsView(b)
      await until(() => tree.message !== undefined)
      assert.deepEqual([items(), tree.message], [[], '出来事はまだありません。'])
      await sleep(WATCH_MS * 3)
      mkdirSync(state, { recursive: true })
      writeFileSync(join(state, 'events.jsonl'), eventLine(1, '75'))
      await until(() => lines().length === 1)
      assert.equal(tree.message, undefined)
      let drawn = 0
      tree.provider.onDidChangeTreeData(() => { drawn++ })
      appendFileSync(join(state, 'events.jsonl'), eventLine(2, '110'))
      touch(join(state, 'events.jsonl')) // a file system may keep a time too coarse for two writes in a row
      await until(() => drawn > 0)
      assert.deepEqual(lines(), [2, 1])
    } finally {
      b.stop()
    }
  }, false)
})

test('出来事のビュー: task list が失敗しても出す', async () => {
  const b = start(async () => ({ exitCode: 1, stdout: 'error: no\n', stderr: '' }), readOf(eventLine(1, '75')))
  try {
    await b.refresh()
    assert.deepEqual(eventsView(b).lines(), [1])
  } finally {
    b.stop()
  }
})

test('カードの行に Goal・変更・ログの操作が出て、PR の行はこれまでどおりブラウザで開く', async () => {
  const p = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  const items = p.contributes.menus['view/item/context']
  for (const c of ['taskHub.task.goal', 'taskHub.task.changes', 'taskHub.task.log']) {
    assert.ok(p.contributes.commands.some((x: any) => x.command === c && x.category === 'task-hub'), c)
    assert.deepEqual(items.filter((m: any) => m.command === c).map((m: any) => m.when),
      ['view == taskHub.board && viewItem =~ /^taskHub\\.card/', 'view == taskHub.board && viewItem =~ /^taskHub\\.card/'])
  }
  const titles = p.contributes.menus['editor/title'].map((m: any) => [m.command, m.when])
  assert.deepEqual(titles, [
    ['taskHub.log.pause', 'resourceScheme == taskhub-log && taskHub.logFollowing'],
    ['taskHub.log.follow', 'resourceScheme == taskhub-log && !taskHub.logFollowing'],
    ['taskHub.board.show', 'resourceScheme =~ /^taskhub-(goal|diff|log)$/']])
  const b = start(async () => ({ exitCode: 0, stdout: LIST, stderr: '' }), FILES)
  try {
    await b.refresh()
    const review = b.view('要対応 2')
    // the cards waiting on you also have Decide; the others only Goal, Changes and Log
    assert.deepEqual(review.map((i: any) => i.contextValue), ['taskHub.card.decide', 'taskHub.card.decide.blocked'])
    assert.deepEqual(b.view('待ち 2').map((i: any) => i.contextValue), ['taskHub.card.decide', 'taskHub.card'])
    assert.deepEqual(b.view('Backlog 1').map((i: any) => i.contextValue), ['taskHub.card.backlog'])
    assert.deepEqual(b.view('実行中 2').map((i: any) => i.contextValue), ['taskHub.card', 'taskHub.card'])
    assert.deepEqual(items.filter((m: any) => m.command === 'taskHub.task.decide').map((m: any) => [m.when, m.group]), [
      ['view == taskHub.board && viewItem =~ /^taskHub\\.card\\.decide/', 'inline@0'],
      ['view == taskHub.board && viewItem =~ /^taskHub\\.card\\.decide/', 'task@0']])
    // Start on Backlog; Cancel on Backlog and Blocked; neither on the command palette (they need a card)
    const when = (c: string) => items.filter((m: any) => m.command === c).map((m: any) => m.when)
    assert.deepEqual(when('taskHub.task.start'), Array(2).fill('view == taskHub.board && viewItem == taskHub.card.backlog'))
    assert.deepEqual(when('taskHub.task.cancel'),
      Array(2).fill('view == taskHub.board && viewItem =~ /^taskHub\\.card\\.(backlog|decide\\.blocked)$/'))
    assert.deepEqual(p.contributes.menus.commandPalette.filter((m: any) => m.when === 'false').map((m: any) => m.command),
      ['taskHub.task.start', 'taskHub.task.cancel'])
    // a card's row, of any column, opens the decision view (a click, or Enter)
    for (const group of ['要対応 2', '実行中 2', '待ち 2', 'Backlog 1', 'その他 1']) {
      for (const row of b.view(group)) {
        assert.deepEqual([row.command?.command, row.command?.arguments], ['taskHub.task.decide', [row.id.slice('card/'.length)]], row.label)
      }
    }
    assert.ok(b.seen.commands.has('taskHub.task.decide'))
    const children = b.view('要対応 2', '#75 Test kiro automation workflow')
    assert.deepEqual(children.map((i: any) => i.contextValue), [undefined, undefined]) // verdict and PR rows: no actions
    assert.equal(children[1].command.command, 'taskHub.board.openPr')
    await b.seen.commands.get('taskHub.board.show')!()
    assert.deepEqual(b.seen.executed.at(-1), ['taskHub.board.focus'])
  } finally {
    b.stop()
  }
})

test('Goal: カードの Issue 本文を、番号と repo の付いた読み取り専用の Markdown のタブで開く', async () => {
  await withHome(null, async home => {
    const { state } = taskHome(home)
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.goal')!(cardNode(b, '900'))
      assert.deepEqual(b.seen.warnings, [])
      const [shown] = b.seen.shown
      assert.equal(shown.uri, 'taskhub-goal:/900/#900 Goal · demo.md')
      const doc = b.seen.docs.get(shown.uri)
      assert.equal(doc.languageId, 'markdown')
      assert.match(doc.text, /^<!-- task-hub #900: 読み取り専用/)
      assert.match(doc.text, /> \*\*#900 Demo task\*\* · jyoka\/demo · https:\/\/github\.com\/jyoka\/tasks\/issues\/900/)
      assert.match(doc.text, /\(5 分前\)/)
      assert.match(doc.text, /---\n\n### Goal\nMake \*\*demo\*\* work\.\n$/)
      assert.doesNotMatch(doc.text, /NOT THIS ONE/) // the same number in another repo of the Project
      assert.doesNotMatch(doc.text, /ボードを変えています/)

      // a board change after the read is said; the open tab reads the cache again when opened again
      writeFileSync(join(state, 'board-cache.stale'), String(Date.now() / 1000))
      await b.seen.commands.get('taskHub.task.goal')!('900')
      await Promise.all(b.seen.pending)
      assert.match(b.seen.docs.get(shown.uri).text, /そのあと task-hub がボードを変えています/)

      // a card not in the cache: said, nothing opened, the open tab stays as it is
      await b.seen.commands.get('taskHub.task.goal')!('901')
      assert.match(b.seen.warnings[0], /#901 はボードのキャッシュにありません.*task show 901 --full/)
      writeFileSync(join(state, 'board-cache.json'), '{"items": []}')
      await b.seen.commands.get('taskHub.task.goal')!('900')
      assert.match(b.seen.warnings[1], /#900 はボードのキャッシュにありません/)
      assert.match(b.seen.docs.get(shown.uri).text, /Make \*\*demo\*\* work/)
      rmSync(join(state, 'board-cache.json'))
      await b.seen.commands.get('taskHub.task.goal')!('900')
      assert.match(b.seen.warnings[2], /board-cache\.json\)がありません/)
      assert.equal(b.seen.shown.length, 2)
    } finally {
      b.stop()
    }
  })
})

test('変更: base との分かれ目から今の worktree まで(コミット済み・作業中・未追跡)を並べ、選ぶと差分を開く。index も ref も変えない', async () => {
  await withHome(null, async home => {
    const { wt } = taskHome(home)
    work(wt)
    utimesSync(join(wt, 'same.txt'), new Date(), new Date(Date.now() + 5000)) // stat-dirty: `git diff` would refresh the index
    const before = gitState(wt)
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.changes')!(cardNode(b, '900'))
      assert.deepEqual(b.seen.warnings, [])
      const picker = b.seen.pickers[0]
      assert.match(picker.title, /^#900 Changes · demo · task\/900 ← origin\/main\([0-9a-f]{7} から\)$/)
      assert.deepEqual(picker.items.map((i: any) => [i.label, i.description]), [
        ['a.txt', '変更'], ['b.txt', '削除'], ['big.txt', '追加'], ['bin.dat', '追加・バイナリ'], ['c.txt', '追加'],
        ['d.txt', '変更'], ['e.txt', '追加'], ['f.txt', '未追跡(まだコミットされていない新しいファイル)']])
      assert.equal(picker.ignoreFocusOut, true) // stays open to pick the next file

      const fork = g(wt, 'merge-base', 'origin/main', 'HEAD').trim()
      const diff = async (label: string) => {
        picker.accept(label)
        await until(() => b.seen.executed.filter(e => e[0] === 'vscode.diff').length > 0 &&
          b.seen.executed.at(-1)![1].path.endsWith(`/${label}`))
        const [, left, right, title, options] = b.seen.executed.at(-1)!
        await bothOpen(b, left, right)
        return { left: left.toString(), right: right.toString(), title, options,
          base: b.seen.docs.get(left.toString()).text, now: b.seen.docs.get(right.toString()).text }
      }
      const a = await diff('a.txt')
      assert.equal(a.left, `taskhub-diff:/900/base/a.txt?${fork}`)
      assert.equal(a.right, `taskhub-diff:/900/worktree/a.txt?${fork}`)
      assert.equal(a.title, '#900 a.txt · demo (origin/main ↔ 作業中)')
      assert.deepEqual(a.options, { preview: true, preserveFocus: true })
      assert.deepEqual([a.base, a.now], ['one\ntwo\n', 'one\nTWO\n'])
      const deleted = await diff('b.txt')
      assert.deepEqual([deleted.base, deleted.now], ['gone soon\n', ''])
      const added = await diff('c.txt')
      assert.deepEqual([added.base, added.now], ['', 'new file\n'])
      const unstaged = await diff('d.txt')
      assert.deepEqual([unstaged.base, unstaged.now], ['dee\n', 'dee changed, not staged\n'])
      const untracked = await diff('f.txt')
      assert.deepEqual([untracked.base, untracked.now], ['', 'untracked\n'])
      const binary = await diff('bin.dat')
      assert.match(binary.now, /^\(task-hub: 作業中の版はバイナリ\(6 バイト\)なので、テキストとして出しません\)\n$/)
      const big = await diff('big.txt')
      assert.match(big.now, /^\(task-hub: 作業中の版は 1048586 バイトあり、大きすぎる/)

      assert.deepEqual(gitState(wt), before)
      assert.ok(readFileSync(join(wt, '.task-report.md'))) // left where it was, only not listed
    } finally {
      b.stop()
    }
  })
})

test('変更: 読むだけを守る(clean フィルタを動かさない、GIT_DIR に引かれない、worktree の外へのリンクを読まない、信頼のない窓)', async () => {
  await withHome(null, async home => {
    const { wt, clone, origin } = taskHome(home)
    // a clean filter the repo asks for (as Git LFS does): it must not run
    const marker = join(home, 'filter-ran')
    g(clone, 'config', 'filter.mark.clean', `sh -c 'echo ran >> "${marker}"; cat'`)
    writeFileSync(join(wt, '.gitattributes'), '*.txt filter=mark\n')
    // a directory of the base that became a symlink to a folder outside the worktree
    mkdirSync(join(origin, '..', 'outside'))
    writeFileSync(join(origin, '..', 'outside', 'hosts'), 'SECRET outside the worktree\n')
    g(wt, 'rm', '-q', 'a.txt')
    g(wt, 'commit', '-q', '-m', 'a.txt is gone')
    mkdirSync(join(wt, 'conf'))
    writeFileSync(join(wt, 'conf', 'hosts'), 'inside\n')
    g(wt, 'add', 'conf')
    g(wt, 'commit', '-q', '-m', 'conf')
    rmSync(join(wt, 'conf'), { recursive: true })
    symlinkSync(join(origin, '..', 'outside'), join(wt, 'conf'))
    utimesSync(join(wt, 'same.txt'), new Date(), new Date(Date.now() + 5000))
    const before = gitState(wt)
    rmSync(marker, { force: true }) // the test's own `git status` (gitState) runs the filter; the extension must not
    const other = join(home, 'other')
    mkdirSync(other)
    g(other, 'init', '-q')
    const saved = process.env.GIT_DIR
    process.env.GIT_DIR = join(other, '.git') // the IDE started from a shell with GIT_DIR set
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.changes')!('900')
      assert.deepEqual(b.seen.warnings, [])
      const items = b.seen.pickers[0].items.map((i: any) => [i.label, i.description])
      assert.deepEqual(items, [['.gitattributes', '未追跡(まだコミットされていない新しいファイル)'], ['a.txt', '削除'],
        ['conf', '未追跡(まだコミットされていない新しいファイル)']]) // conf/hosts: added, then gone again
      const fork = g(wt, 'merge-base', 'origin/main', 'HEAD').trim()
      const provider = b.seen.providers.get('taskhub-diff')
      const side = (s: string, p: string) => provider.provideTextDocumentContent(b.vscode.Uri.from({ scheme: 'taskhub-diff',
        path: `/900/${s}/${p}`, query: fork }))
      assert.equal(await side('base', 'a.txt'), 'one\ntwo\n')
      assert.equal(await side('worktree', 'conf/hosts'), '') // through the symlink: outside, so not shown
      assert.equal(await side('worktree', 'conf'), join(origin, '..', 'outside')) // the link itself, as git has it
      assert.match(await side('worktree', '../x'), /worktree の外/)
      assert.match(await side('other', 'a.txt'), /base か worktree/)
      assert.equal(existsSync(marker), false)
      assert.deepEqual(gitState(wt), before)
      b.vscode.workspace.isTrusted = false // a diff tab restored in a window that is not trusted
      assert.match(await side('base', 'a.txt'), /信頼していないワークスペース/)
    } finally {
      if (saved === undefined) delete process.env.GIT_DIR
      else process.env.GIT_DIR = saved
      b.stop()
    }
  })
})

test('変更: base ではディレクトリだったパスがファイルになっても、左は空で開く', async () => {
  await withHome(null, async home => {
    const { wt, origin, clone } = taskHome(home)
    // base: dir/inner.txt; the task: dir is a file
    rmSync(join(wt, 'b.txt'))
    g(wt, 'rm', '-q', '--cached', 'b.txt')
    mkdirSync(join(origin, 'dir'))
    writeFileSync(join(origin, 'dir', 'inner.txt'), 'inner\n')
    g(origin, 'add', '-A')
    g(origin, 'commit', '-q', '-m', 'dir')
    g(clone, 'fetch', '-q')
    g(wt, 'merge', '-q', '--ff-only', 'origin/main')
    g(wt, 'rm', '-q', '-r', 'dir')
    writeFileSync(join(wt, 'dir'), 'now a file\n')
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.changes')!('900')
      const labels = b.seen.pickers[0].items.map((i: any) => i.label)
      assert.ok(labels.includes('dir') && labels.includes('dir/inner.txt'), labels.join(','))
      b.seen.pickers[0].accept('dir')
      await until(() => b.seen.executed.some(e => e[0] === 'vscode.diff'))
      const [, left, right] = b.seen.executed.find(e => e[0] === 'vscode.diff')!
      await bothOpen(b, left, right)
      assert.deepEqual([b.seen.docs.get(left.toString()).text, b.seen.docs.get(right.toString()).text], ['', 'now a file\n'])
    } finally {
      b.stop()
    }
  })
})

test('変更: 作業中の変更がない(コミットだけ)worktree でも、コミットした変更を並べる。Base branch の欄も使う', async () => {
  await withHome(null, async home => {
    const { wt, origin, clone } = taskHome(home, { base: 'release' })
    g(origin, 'branch', 'release', 'HEAD~1')
    g(clone, 'fetch', '-q')
    writeFileSync(join(wt, 'a.txt'), 'committed only\n')
    g(wt, 'commit', '-q', '-am', 'work')
    assert.equal(g(wt, 'status', '--porcelain'), '')
    const before = gitState(wt)
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.changes')!('900')
      assert.match(b.seen.pickers[0].title, /← origin\/release\(/)
      assert.deepEqual(b.seen.pickers[0].items.map((i: any) => [i.label, i.description]), [['a.txt', '変更']])
      assert.deepEqual(gitState(wt), before)
    } finally {
      b.stop()
    }
  })
})

test('変更: 動いていない・片付いた worktree・信頼していないワークスペースは、理由を出して何も開かない(別の checkout を使わない)', async () => {
  await withHome(null, async home => {
    const { wt, state } = taskHome(home)
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.changes')!(cardNode(b, '901'))
      assert.match(b.seen.warnings[0], /#901 はこのマシンで動いていません\(runs\/901\.json がない\)/)
      b.vscode.workspace.isTrusted = false
      await b.seen.commands.get('taskHub.task.changes')!('900')
      assert.match(b.seen.warnings[1], /信頼していないワークスペースでは git を動かさない/)
      b.vscode.workspace.isTrusted = true
      // the worktree removed by cleanup, while the clone (another checkout of the same repo) is still there
      rmSync(wt, { recursive: true, force: true })
      await b.seen.commands.get('taskHub.task.changes')!('900')
      assert.match(b.seen.warnings[2], /#900 の worktree がありません: ~\/\.local\/share\/task-hub\/worktrees\/900\(片付け済み\)/)
      writeFileSync(join(state, 'runs', '900.json'), '{"broken')
      await b.seen.commands.get('taskHub.task.changes')!('900')
      assert.match(b.seen.warnings[3], /#900 はこのマシンで動いていません/)
      await b.seen.commands.get('taskHub.task.changes')!('../900')
      assert.match(b.seen.warnings[4], /タスクの番号ではありません/)
      assert.deepEqual(b.seen.pickers, [])
      assert.equal(b.seen.executed.filter(e => e[0] === 'vscode.diff').length, 0)
    } finally {
      b.stop()
    }
  })
})

test('変更: 別のカードの変更を開いても、開いている差分のタブはもとのタスクのまま', async () => {
  await withHome(null, async home => {
    const { wt, state } = taskHome(home)
    work(wt)
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.changes')!('900')
      b.seen.pickers[0].accept('a.txt')
      await until(() => b.seen.executed.some(e => e[0] === 'vscode.diff'))
      const [, left, right] = b.seen.executed.find(e => e[0] === 'vscode.diff')!
      await bothOpen(b, left, right)
      // task 901 now has a run of its own with another worktree; its list replaces the open picker, not the tabs
      const other = join(home, 'wt901')
      g(join(home, '.local', 'share', 'task-hub', 'repos', 'jyoka', 'demo'), 'worktree', 'add', '-q', '-b', 'task/901', other, 'origin/main')
      writeFileSync(join(other, 'a.txt'), 'task 901\n')
      writeFileSync(join(state, 'runs', '901.json'), JSON.stringify({ repo: 'jyoka/demo', branch: 'task/901', worktree: other }))
      await b.seen.commands.get('taskHub.task.changes')!('901')
      assert.equal(b.seen.pickers[0].visible, false)
      assert.equal(b.seen.pickers[0].disposed, true)
      assert.match(b.seen.pickers[1].title, /^#901 Changes/)
      assert.equal(b.seen.docs.get(right.toString()).text, 'one\nTWO\n')
      assert.equal(b.seen.docs.get(left.toString()).text, 'one\ntwo\n')
      assert.match(right.toString(), /^taskhub-diff:\/900\//)
    } finally {
      b.stop()
    }
  })
})

test('ログ: 読み取り専用のタブで開き、追う間は新しい行へ送り、止めると表示も位置も変えない。フォーカスは奪わない', async () => {
  await withHome(null, async home => {
    const { log } = taskHome(home)
    writeFileSync(log, '== start\nline 1\n')
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.log')!(cardNode(b, '900'))
      const key = 'taskhub-log:/900/#900 Log · demo.log'
      assert.equal(b.seen.shown[0].uri, key)
      const doc = b.seen.docs.get(key)
      const editor = b.seen.editors[0]
      assert.equal(doc.text, '== start\nline 1\n')
      assert.deepEqual(editor.revealed, [2])
      assert.equal(b.seen.context.get('taskHub.logFollowing'), true)

      appendFileSync(log, 'line 2\n')
      await until(() => doc.text.endsWith('line 2\n'))
      await until(() => editor.revealed.at(-1) === 3)
      assert.equal(b.seen.shown.length, 1) // never shown again: the focus stays where the user is

      await b.seen.commands.get('taskHub.log.pause')!(doc.uri)
      assert.equal(b.seen.context.get('taskHub.logFollowing'), false)
      const revealed = editor.revealed.length
      appendFileSync(log, 'line 3\n')
      await new Promise(r => setTimeout(r, 2500)) // two looks of fs.watchFile
      assert.equal(doc.text, '== start\nline 1\nline 2\n')
      assert.equal(editor.revealed.length, revealed)

      await b.seen.commands.get('taskHub.log.follow')!(doc.uri)
      await until(() => doc.text.endsWith('line 3\n'))
      await until(() => editor.revealed.at(-1) === 4)
      assert.equal(b.seen.context.get('taskHub.logFollowing'), true)
      assert.equal(b.seen.shown.length, 1)

      // back in view after another tab was in front: a following log shows its end
      editor.revealed.length = 0
      for (const l of b.seen.onVisible) l([editor])
      assert.deepEqual(editor.revealed, [4])

      // the tab closed (the document may stay): the file is no longer looked at
      b.close(key)
      const provided = b.seen.provided.length
      appendFileSync(log, 'line 4\n')
      await new Promise(r => setTimeout(r, 2500))
      assert.equal(b.seen.provided.length, provided)
    } finally {
      b.stop()
    }
  })
})

test('ログ: 閉じたあとに戻ってきたタブ(閉じたエディターを開き直す、ウィンドウの復元)も追い、止められる', async () => {
  await withHome(null, async home => {
    const { log } = taskHome(home)
    writeFileSync(log, 'line 1\n')
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.log')!('900')
      const key = 'taskhub-log:/900/#900 Log · demo.log'
      const doc = b.seen.docs.get(key)
      b.close(key)

      // Reopen Closed Editor: the same URI comes back as a tab, without the Log command
      const editor = await b.vscode.window.showTextDocument(doc, { preview: false })
      appendFileSync(log, 'line 2\n')
      await until(() => doc.text.endsWith('line 2\n'))
      await until(() => editor.revealed.at(-1) === 2)
      assert.equal(b.seen.context.get('taskHub.logFollowing'), true)
      await b.seen.commands.get('taskHub.log.pause')!(doc.uri)
      appendFileSync(log, 'line 3\n')
      await new Promise(r => setTimeout(r, 2500))
      assert.equal(doc.text, 'line 1\nline 2\n')
      await b.seen.commands.get('taskHub.log.follow')!(doc.uri)
      await until(() => doc.text.endsWith('line 3\n'))

      // a window that restores the tab before the extension hears of it: its 'follow' button still works
      b.close(key)
      const restored = { document: doc, revealed: [] as number[], revealRange(r: any) { this.revealed.push(r.start.line) } }
      b.vscode.window.visibleTextEditors.push(restored)
      b.vscode.window.activeTextEditor = restored
      appendFileSync(log, 'line 4\n')
      await b.seen.commands.get('taskHub.log.follow')!()
      await until(() => doc.text.endsWith('line 4\n'))
      await until(() => restored.revealed.at(-1) === 4)
      assert.equal(b.seen.context.get('taskHub.logFollowing'), true)
      appendFileSync(log, 'line 5\n')
      await until(() => doc.text.endsWith('line 5\n'))
    } finally {
      b.stop()
    }
  })
})

test('ログ: まだないログはそう書いて待ち、できたら出す。拡張を止めたら見るのをやめる', async () => {
  await withHome(null, async home => {
    const { log } = taskHome(home)
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.log')!('900')
      const doc = b.seen.docs.get(b.seen.shown[0].uri)
      assert.match(doc.text, /^\(task-hub: #900 のログはまだありません: ~\/\.local\/state\/task-hub\/logs\/900\.log。/)
      writeFileSync(log, 'started\n')
      await until(() => doc.text === 'started\n')
      // a card that never ran here: its own log path (state/logs/901.log), never another task's
      await b.seen.commands.get('taskHub.task.log')!('901')
      assert.match(b.seen.docs.get(b.seen.shown[1].uri).text, /#901 のログはまだありません: ~\/\.local\/state\/task-hub\/logs\/901\.log/)
    } finally {
      b.stop()
    }
    const provided = b.seen.provided.length
    appendFileSync(log, 'more\n')
    await new Promise(r => setTimeout(r, 2500))
    assert.equal(b.seen.provided.length, provided)
  })
})

test('ログ: 大きいログは最後の 1 MB だけを、そう書いて出す', async () => {
  await withHome(null, async home => {
    const { log } = taskHome(home)
    writeFileSync(log, 'old line\n'.repeat(200_000) + 'the end\n')
    const b = start(inspectRun)
    try {
      await b.refresh()
      await b.seen.commands.get('taskHub.task.log')!('900')
      const text = b.seen.docs.get(b.seen.shown[0].uri).text
      assert.match(text, /^\(task-hub: 1800008 バイトのうち、最後の 1048576 バイトです。全部は ~\/\.local\/state\/task-hub\/logs\/900\.log\)\nold line\n/)
      assert.ok(text.endsWith('old line\nthe end\n'))
      assert.ok(text.length <= 1024 * 1024 + 200)
    } finally {
      b.stop()
    }
  })
})

// ---------- the decision view (src/decide.ts) ----------

const eventually = async (cond: () => boolean, what = 'the condition') => {
  for (let i = 0; i < 500; i++) {
    if (cond()) return
    await settle()
  }
  throw new Error(`never: ${what}`)
}
const REPORT = '<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- 挨拶を足した。\n\n### How to check it yourself\n\n' +
  '1. `hello` と打つ: Hello と出る\n\n## Please review\n\n- one\n- 二つ目\n\n## Automated review\n\n' +
  '<!-- task-hub review: {"verdict": "pass", "blocking": 0, "minor": 1, "mode": "agent", "attempt": 1} -->\nVerdict: pass\n\n' +
  'PR: https://github.com/jyoka/task-hub/pull/36\n'
const showOf = (id: string, status: string, reported: string, pr = 'https://github.com/jyoka/task-hub/pull/36') => JSON.stringify({
  task: { id, title: 'Test kiro automation workflow', status, repo: 'jyoka/task-hub', base: 'main', agent: 'kiro',
    url: `https://github.com/jyoka/tasks/issues/${id}`, pr, waits_for: '' },
  body: 'Goal', report: reported ? REPORT : '', reported,
  comments: [{ author: 'joka', createdAt: '2026-11-02T00:00:00Z', body: 'Please add the key.' },
    ...(reported ? [{ author: 'joka', createdAt: reported, body: REPORT }] : [])],
})
// A fake `task`: show --json answers with `shown()`, the actions with `acted` (an exit code and what it printed).
const fakeTask = (shown: (id: string) => string) => {
  const calls: Array<{ args: string[]; ms: number; stdin?: string }> = []
  const t = {
    calls, acted: { exitCode: 0, stdout: 'ok\n', stderr: '' } as unknown,
    exec: async (args: string[], ms: number, stdin?: string) => {
      calls.push({ args, ms, ...(stdin === undefined ? {} : { stdin }) })
      return args[0] === 'show' ? { exitCode: 0, stdout: shown(args[1]), stderr: '' } : t.acted
    },
  }
  return t
}
const listRun = async () => ({ exitCode: 0, stdout: LIST, stderr: '' })
// The board read, and its three cards waiting on you read ahead; then `task.calls` starts empty.
const ready = async (b: ReturnType<typeof start>, task: ReturnType<typeof fakeTask>) => {
  await b.refresh()
  await eventually(() => task.calls.length === 3, 'read ahead')
  await settle()
  assert.deepEqual(task.calls.map(c => c.args), ['110', '75', '90'].map(id => ['show', id, '--json', '--files']))
  task.calls.length = 0
}

test('判断の画面: 要対応のカードから開き、task show --json で読み、task-gpui の順に出す。Markdown は IDE が描く', async () => {
  const task = fakeTask(() => showOf('75', 'In review', '2026-11-03T00:00:00Z'))
  const p = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8'))
  assert.ok(p.contributes.commands.some((c: any) => c.command === 'taskHub.task.decide' && c.category === 'task-hub'))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  b.seen.render = md => `<p>${md.replace(/</g, '&lt;')}</p><script>bad()</script>`
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!(cardNode(b, '75'))
    assert.deepEqual(task.calls, [{ args: ['show', '75', '--json', '--files'], ms: 60_000 }])
    const [panel] = b.seen.panels
    assert.equal(panel.viewType, 'taskHub.decide')
    assert.equal(panel.title, '#75 判断')
    assert.deepEqual(panel.options, { enableScripts: true, localResourceRoots: [{ path: '/ext/media' }], retainContextWhenHidden: true })
    const html = panel.webview.html
    assert.match(html, /<h1>#75 Test kiro automation workflow<\/h1>/)
    assert.match(html, /自動レビュー: <strong>pass<\/strong> · blocking 0 · minor 1 \(agent、1 回目\)/)
    assert.ok(html.indexOf('<h2>Summary') < html.indexOf('<h2>How to check it yourself'))
    assert.ok(html.indexOf('<h2>How to check it yourself') < html.indexOf('<h2>Please review'))
    assert.match(html, /<p>- 挨拶を足した。<\/p>/) // the IDE's Markdown renderer drew it
    assert.doesNotMatch(html, /bad\(\)/) // and what it let through is cleaned
    assert.match(html, /<summary>コメント 1 件<\/summary>/)
    assert.match(html, /<script nonce="[0-9a-f]{32}" src="vscode-webview:\/\/x\/ext\/media\/decide\.js"><\/script>/)
    // opened again: the same tab, read again
    await b.seen.commands.get('taskHub.task.decide')!('75')
    assert.equal(b.seen.panels.length, 1)
    assert.equal(panel.revealed, 1)
    assert.equal(task.calls.length, 2)
    // links go through the extension, and only https ones open
    panel.send({ type: 'open', url: 'https://github.com/jyoka/task-hub/pull/36' })
    panel.send({ type: 'open', url: 'javascript:alert(1)' })
    panel.send({ type: 'open', url: 'file:///etc/passwd' })
    assert.deepEqual(b.seen.opened, ['https://github.com/jyoka/task-hub/pull/36'])
    // the Goal, Changes and Log buttons open the card's own tabs
    panel.send({ type: 'command', name: 'goal' })
    panel.send({ type: 'command', name: 'rm -rf' })
    assert.deepEqual(b.seen.executed.filter(e => e[0].startsWith('taskHub.task.')), [['taskHub.task.goal', '75']])
    // no IDE Markdown extension: the text as it is
    b.seen.render = undefined
    panel.send({ type: 'command', name: 'reload' })
    await eventually(() => task.calls.length === 3 && /<pre>- 挨拶を足した。<\/pre>/.test(panel.webview.html), 'drawn as text')
  } finally {
    b.stop()
  }
})

test('判断の画面: コマンドパレットからは要対応のカードを選ぶ。番号でないものは開かない', async () => {
  const task = fakeTask(() => showOf('110', 'Blocked', ''))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  let offered: any[] = []
  b.vscode.window.showQuickPick = async (items: any[]) => (offered = items, items.find(i => i.id === '110'))
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!()
    assert.deepEqual(offered.map(i => i.label), ['#110 画面, 検索', '#75 Test kiro automation workflow', '#90 merge を待つカード'])
    assert.deepEqual(task.calls.map(c => c.args), [['show', '110', '--json', '--files']])
    assert.match(b.seen.panels[0].webview.html, /まだレポートがありません/)
    await b.seen.commands.get('taskHub.task.decide')!('12; rm -rf ~')
    assert.equal(task.calls.length, 1)
    assert.deepEqual(b.seen.warnings, ['タスクの番号ではありません: 12; rm -rf ~'])
  } finally {
    b.stop()
  }
})

test('判断の画面: 読めないときは理由、古い task には task update を案内する', async () => {
  let answer: unknown = { exitCode: 2, stdout: 'error: unknown flag --json for `show`\n', stderr: '' }
  const b = start(listRun, NO_FILES, memento(), async () => answer)
  try {
    await b.refresh()
    await b.seen.commands.get('taskHub.task.decide')!('75')
    const panel = b.seen.panels[0]
    assert.match(panel.webview.html, /読めませんでした: インストールされている task が古く、task show --json を知りません。`task update` で更新してください/)
    assert.match(panel.webview.html, /data-cmd="reload"/)
    answer = { reason: '/home/me/.local/bin/task がありません' }
    panel.send({ type: 'command', name: 'reload' })
    await eventually(() => /読めませんでした: \/home\/me\/\.local\/bin\/task がありません/.test(panel.webview.html))
    panel.send({ type: 'act', action: 'note', text: 'x' }) // nothing read: nothing to act on
    await settle()
    assert.deepEqual(panel.posted, [])
  } finally {
    b.stop()
  }
})

test('判断の画面: Please review のチェックはこのマシンに残り、次に開いても付いている。新しいレポートでは消える', async () => {
  let reported = '2026-11-03T00:00:00Z'
  const task = fakeTask(() => showOf('75', 'In review', reported))
  const kept = new Map<string, unknown>()
  const b = start(listRun, NO_FILES, memento(kept), task.exec)
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!('75')
    let panel = b.seen.panels[0]
    panel.send({ type: 'tick', item: 1, on: true })
    panel.send({ type: 'tick', item: 7, on: true }) // no such item
    await settle()
    assert.deepEqual(kept.get('taskHub.ticks'), { 75: { reported, ticked: ['二つ目'] } })
    panel.dispose()
    await b.seen.commands.get('taskHub.task.decide')!('75')
    panel = b.seen.panels[1]
    assert.match(panel.webview.html, /data-item="0">/)
    assert.match(panel.webview.html, /data-item="1" checked>/)
    reported = '2026-11-04T00:00:00Z' // the card ran again
    panel.send({ type: 'command', name: 'reload' })
    await eventually(() => task.calls.length === 3 && /data-item="1">/.test(panel.webview.html), 'the newer report unticked')
  } finally {
    b.stop()
  }
})

test('判断の画面: 承認は確かめてから task merge、やめたら動かさない。済んだらボードを読み直し、次のカードへ進む', async () => {
  const task = fakeTask(() => showOf('75', 'In review', '2026-11-03T00:00:00Z'))
  const fresh: boolean[] = []
  const b = start(async f => (fresh.push(f === true), { exitCode: 0, stdout: LIST, stderr: '' }), NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!('75')
    const panel = b.seen.panels[0]
    b.seen.answers.push(undefined) // Esc
    panel.send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => panel.posted.length === 1)
    assert.deepEqual(b.seen.asked, [{ text: '#75 Test kiro automation workflow を承認しますか?', detail: 'task merge 75', choices: ['承認する'] }])
    assert.deepEqual(panel.posted[0], { type: 'status', card: '75', kind: 'notrun', label: '動かしていません', text: '承認: やめました', busy: false, clear: false, focus: true })
    assert.equal(task.calls.length, 1)
    b.seen.answers.push('承認する')
    task.acted = { exitCode: 0, stdout: 'merge:\n  id: 75\n  position: 1\n', stderr: '' }
    panel.send({ type: 'act', action: 'approve', text: 'ignored' })
    await eventually(() => task.calls.length === 3 && fresh.length === 3, 'the next card read')
    assert.deepEqual(task.calls[1], { args: ['merge', '75'], ms: 300_000 }) // no text on stdin for an approval
    assert.deepEqual(task.calls[2].args, ['show', '90', '--json', '--files'])
    assert.equal(panel.posted[1].kind, 'busy')
    assert.equal(panel.posted[1].busy, true)
    assert.equal(panel.posted[1].focus, true)
    assert.deepEqual(fresh, [false, true, false]) // the board again, without --max-age 0: that is the refresh button's only
    assert.match(panel.webview.html, /✓ #75 承認: 済み</)
  } finally {
    b.stop()
  }
})

test('判断の画面: 差し戻しとメモは文を標準入力にそのまま渡す。空なら動かさない。失敗は出力を出し、文を残す', async () => {
  const task = fakeTask(() => showOf('75', 'In review', '2026-11-03T00:00:00Z'))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!('75')
    const panel = b.seen.panels[0]
    panel.send({ type: 'act', action: 'sendBack', text: '  \n ' })
    await eventually(() => panel.posted.length === 1)
    assert.equal(panel.posted[0].text, '差し戻し: コメント欄が空です')
    assert.deepEqual(b.seen.asked, [])
    const text = '挨拶を大文字に。\n"quoted" `tick` $HOME & | ; %PATH%\n'
    b.seen.answers.push('差し戻しする')
    task.acted = { exitCode: 0, stdout: 'send-back:\n  id: 75\n  from: In review\n', stderr: '' }
    panel.send({ type: 'draft', text })
    panel.send({ type: 'act', action: 'sendBack', text })
    await eventually(() => task.calls.length === 3 && panel.title === '#90 判断', 'the next card')
    assert.equal(b.seen.asked[0].detail, `task send-back 75 - < コメント欄\n\n${text}`)
    assert.deepEqual(task.calls[1], { args: ['send-back', '75', '-'], ms: 300_000, stdin: text })
    await b.seen.commands.get('taskHub.task.decide')!('75')
    assert.match(panel.webview.html, /<textarea[^>]*><\/textarea>/) // the box is emptied
    // a note asks nothing; a failure shows what task printed and keeps the text
    task.acted = { exitCode: 1, stdout: 'error: HTTP 502: Bad Gateway\nhelp: try again\n', stderr: '' }
    panel.send({ type: 'act', action: 'note', text: 'メモ' })
    await eventually(() => task.calls.length === 5 && panel.posted.at(-1).kind === 'failed')
    assert.equal(b.seen.asked.length, 1)
    assert.deepEqual(task.calls[4], { args: ['comment', '75', '-'], ms: 300_000, stdin: 'メモ' })
    assert.deepEqual(panel.posted.at(-1), { type: 'status', card: '75', kind: 'failed', label: '失敗',
      text: 'task comment 75 - < コメント欄\nerror: HTTP 502: Bad Gateway\nhelp: try again', busy: false, clear: false })
    await settle()
    assert.equal(task.calls.length, 5) // not read again
    panel.send({ type: 'command', name: 'reload' })
    await eventually(() => task.calls.length === 6 && /<textarea[^>]*>メモ<\/textarea>/.test(panel.webview.html), 'the text kept')
    // an action that does not apply to the column is not run, whatever the page sends
    task.acted = { exitCode: 0, stdout: '', stderr: '' }
    panel.send({ type: 'act', action: 'done', text: 'x' })
    await settle()
    assert.equal(task.calls.length, 6)
  } finally {
    b.stop()
  }
})

test('判断の画面: wait for merge の承認は動かさない。動いている間はほかの操作を受けない。閉じても結果を知らせる', async () => {
  const task = fakeTask(() => showOf('90', 'wait for merge', '2026-11-03T00:00:00Z'))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!('90')
    const panel = b.seen.panels[0]
    panel.send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => panel.posted.length === 1)
    assert.equal(panel.posted[0].text, '承認: #90 は wait for merge なので使えません')
    let finish = (_: unknown) => {}
    task.acted = new Promise(resolve => { finish = resolve }) // an action that has not answered yet
    panel.send({ type: 'act', action: 'note', text: 'one' })
    await eventually(() => panel.posted.some((m: any) => m.kind === 'busy'))
    panel.send({ type: 'act', action: 'note', text: 'two' }) // pressed again while it runs
    panel.send({ type: 'command', name: 'reload' })
    await settle()
    assert.deepEqual(task.calls.map(c => c.args), [['show', '90', '--json', '--files'], ['comment', '90', '-']])
    panel.dispose()
    finish({ exitCode: 1, stdout: 'error: task 90 not found on the board\n', stderr: '' })
    await eventually(() => b.seen.warnings.length === 1)
    assert.deepEqual(b.seen.warnings, ['#90 メモ: 失敗。error: task 90 not found on the board'])
  } finally {
    b.stop()
  }
})

test('task の実行: 文は標準入力にそのまま、引数は渡したものだけ。終わらなければ止める', async () => {
  const t = createRequire(import.meta.url)(join(build(temp()), 'task.js'))
  const text = '挨拶を大文字に。\n"quoted" `tick` $HOME & | ; %PATH% $(id)\n'
  await withHome(`#!/bin/sh\nprintf '%s\\n' "$@" > "$HOME/argv"\ncat > "$HOME/stdin"\necho 'comment:'\n`, async home => {
    assert.deepEqual(await t.execTask(['comment', '12', '-'], 10_000, text), { exitCode: 0, stdout: 'comment:\n', stderr: '' })
    assert.equal(readFileSync(join(home, 'argv'), 'utf8'), 'comment\n12\n-\n')
    assert.equal(readFileSync(join(home, 'stdin'), 'utf8'), text)
    // no text: stdin is empty and closed, so a `task` that reads it never waits
    assert.deepEqual(await t.execTask(['merge', '12'], 10_000), { exitCode: 0, stdout: 'comment:\n', stderr: '' })
    assert.equal(readFileSync(join(home, 'stdin'), 'utf8'), '')
  })
  await withHome(`#!/bin/sh\nexec sleep 5\n`, async () => {
    assert.deepEqual(await t.execTask(['show', '12', '--json'], 200), { reason: '0 秒で終わらなかったので止めました' })
  })
  await withHome(`#!/bin/sh\necho 'error: unknown flag --json for \`show\`'\nexit 2\n`, async () => {
    assert.deepEqual(await t.execTask(['show', '12', '--json'], 10_000),
      { exitCode: 2, stdout: 'error: unknown flag --json for `show`\n', stderr: '' })
  })
})

// The text never reaches cmd.exe's command line: it goes on stdin, which cmd.exe passes on untouched.
test('Windows: task.cmd に文を標準入力で渡す(cmd.exe が展開しない)', { skip: process.platform !== 'win32' && 'Windows only' }, async () => {
  const t = createRequire(import.meta.url)(join(build(temp()), 'task.js'))
  const saved = process.env.USERPROFILE
  const home = join(temp(), 'ユー ザー')
  const bin = join(home, '.local', 'bin')
  process.env.USERPROFILE = home
  try {
    mkdirSync(bin, { recursive: true })
    writeFileSync(join(bin, 'task.cmd'), '@echo off\r\n(echo %*)>> "%USERPROFILE%\\argv"\r\nfindstr "^" > "%USERPROFILE%\\stdin"\r\necho comment:\r\n')
    const text = 'line one %PATH% & echo hacked | more\r\n"quoted" ^ <x>\r\n'
    assert.deepEqual(await t.execTask(['comment', '12', '-'], 30_000, text), { exitCode: 0, stdout: 'comment:\r\n', stderr: '' })
    assert.equal(readFileSync(join(home, 'argv'), 'utf8'), 'comment 12 -\r\n')
    assert.equal(readFileSync(join(home, 'stdin'), 'utf8'), text)
  } finally {
    process.env.USERPROFILE = saved
  }
})

test('判断の画面のスクリプト: 同梱のものだけで、外を読まず、HTML を文字列から作らない', () => {
  const script = readFileSync(join(ROOT, 'media', 'decide.js'), 'utf8')
  assert.doesNotMatch(script, /https?:|fetch\(|import\(|innerHTML|outerHTML|insertAdjacentHTML|eval\(|new Function/)
})

// ---------- Start, Retry, Finish and Cancel ----------

const buttonsOf = (html: string): string[] => [...html.matchAll(/<button class="act (\w+)" data-act="\w+" data-off="(\d?)"( disabled)?/g)]
  .map(m => `${m[1]}${m[3] ? ':disabled' : ''}`)

test('始める・取り消す: 行のボタンは Backlog と Blocked のカードにだけ。やめたら task は 1 回も動かない', async () => {
  const task = fakeTask(() => showOf('75', 'In review', ''))
  const fresh: boolean[] = []
  const b = start(async f => (fresh.push(f === true), listRun()), NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    b.seen.answers.push(undefined) // Esc
    await b.seen.commands.get('taskHub.task.start')!(cardNode(b, '64'))
    assert.deepEqual(b.seen.asked, [{ text: '#64 aica v1: Render 公開とデプロイ smoke(HITL) を始めますか?', detail: 'task start 64',
      choices: ['始める'] }])
    b.seen.answers.push(undefined)
    await b.seen.commands.get('taskHub.task.cancel')!('110')
    assert.match(b.seen.asked[1].detail, /^task done 110\n\nPR があれば/)
    assert.deepEqual(task.calls, [])
    // a card of another column is not asked about, and nothing runs
    for (const [cmd, id] of [['start', '75'], ['start', '110'], ['cancel', '75'], ['cancel', '111'], ['start', '999']]) {
      await b.seen.commands.get(`taskHub.task.${cmd}`)!(id)
    }
    assert.equal(b.seen.asked.length, 2)
    assert.equal(b.seen.warnings.length, 5)
    // not an id: nothing is given to task
    for (const bad of ['12; rm -rf ~', '--agent', '', undefined, { task: 5 }]) await b.seen.commands.get('taskHub.task.start')!(bad)
    assert.deepEqual(task.calls, [])
    // yes: task start 64, then the board is read again
    b.seen.answers.push('始める')
    task.acted = { exitCode: 0, stdout: 'task:\n  id: 64\n  title: "x"\n  status: In progress\n', stderr: '' }
    await b.seen.commands.get('taskHub.task.start')!('64')
    assert.deepEqual(task.calls, [{ args: ['start', '64'], ms: 300_000 }])
    assert.deepEqual(b.seen.messages.at(-1), '#64 始める: 済み\ntask start 64\ntask:\n  id: 64\n  title: "x"\n  status: In progress\n始まりました')
    b.seen.answers.push('取り消す')
    await b.seen.commands.get('taskHub.task.cancel')!('110')
    assert.deepEqual(task.calls[1], { args: ['done', '110'], ms: 300_000 })
    assert.match(b.seen.messages.at(-1), /^#110 取り消す: 済み/)
    assert.deepEqual(fresh, [false, true, false, false]) // once after each action, never --max-age 0
    await b.refresh()
    assert.equal(fresh.at(-1), true) // the refresh button still asks GitHub
  } finally {
    b.stop()
  }
})

// `task done` closes the Issue and never the PR: whoever cancels must know the PR stays.
test('取り消す: PR のあるカードは、PR が残ることと番号とリンクを確かめで言う。PR のない Backlog は今のまま', async () => {
  const pr = 'https://github.com/jyoka/aica/pull/41'
  const line = (e: object) => JSON.stringify({ time: '2026-10-04T09:55:00Z', ...e }) + '\n'
  let events: string | Error = line({ id: '110', event: 'Blocked', reason: '判断が要る', pr })
  const task = fakeTask(() => showOf('110', 'Blocked', ''))
  const b = start(listRun, async () => {
    if (events instanceof Error) throw events
    return { events, metrics: '', ini: '' }
  }, memento(), task.exec)
  const asked = async (id: string) => {
    b.seen.answers.push(undefined) // Esc
    await b.seen.commands.get('taskHub.task.cancel')!(id)
    return b.seen.asked.at(-1)
  }
  try {
    await ready(b, task)
    const known = await asked('110')
    assert.equal(known.text, '#110 画面, 検索 を取り消しますか?')
    assert.equal(known.detail, `task done 110\n\nPR #41 は閉じません。開いている PR は、開いたまま GitHub に残ります。要らなければ GitHub で閉じてください。\n${pr}`)
    assert.equal((await asked('64')).detail, 'task done 64') // Backlog, no PR
    // not known here (the run was on another machine, or the file cannot be read): Blocked may have a PR
    for (const none of ['', new Error('EACCES')]) {
      events = none
      assert.equal((await asked('110')).detail, 'task done 110\n\nPR があれば、閉じずに残ります。要らなければ GitHub で閉じてください。')
      assert.equal((await asked('64')).detail, 'task done 64')
    }
    assert.deepEqual(task.calls, []) // nothing asked of GitHub to know the PR
    events = line({ id: '110', event: 'Blocked', pr })
    b.seen.answers.push('取り消す')
    await b.seen.commands.get('taskHub.task.cancel')!('110')
    assert.deepEqual(task.calls, [{ args: ['done', '110'], ms: 300_000 }])
  } finally {
    b.stop()
  }
})

test('始める: task start が始めなかったときは、始まったと出さない。失敗は task の出力をそのまま出す', async () => {
  const task = fakeTask(() => showOf('75', 'In review', ''))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    const run = async (out: unknown) => {
      b.seen.answers.push('始める')
      task.acted = out
      await b.seen.commands.get('taskHub.task.start')!('64')
      return (b.seen.messages.at(-1) as string)
    }
    const waiting = await run({ exitCode: 0, stdout: 'task:\n  id: 64\n  status: Ready\n  waits_for: #109 (it starts by itself once they are done)\n', stderr: '' })
    assert.match(waiting, /Ready にしました。まだ始まっていません\(待ち: #109\)$/)
    assert.doesNotMatch(waiting, /始まりました/)
    const full = await run({ exitCode: 0, stdout: 'task:\n  id: 64\n  status: Ready\n', stderr: '' })
    assert.match(full, /まだ始まっていません/)
    assert.doesNotMatch(full, /始まりました/)
    assert.match(await run({ exitCode: 0, stdout: 'task: #64 already Ready (no-op)\n', stderr: '' }), /何も変えていません/)
    b.seen.answers.push('始める')
    task.acted = { exitCode: 1, stdout: '', stderr: 'error: task 64 is Done; only Backlog or Blocked tasks can be started\n' }
    await b.seen.commands.get('taskHub.task.start')!('64')
    assert.equal(b.seen.warnings.at(-1), '#64 始める: 失敗\ntask start 64\nerror: task 64 is Done; only Backlog or Blocked tasks can be started')
  } finally {
    b.stop()
  }
})

test('始める: 動いている間に同じボタンをもう一度押しても、2 回は動かない', async () => {
  const task = fakeTask(() => showOf('75', 'In review', ''))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    let finish = (_: unknown) => {}
    task.acted = new Promise(resolve => { finish = resolve })
    b.seen.answers.push('始める', '始める')
    const first = b.seen.commands.get('taskHub.task.start')!('64')
    const second = b.seen.commands.get('taskHub.task.start')!('64') // while the first one is asking or running
    await second
    await eventually(() => task.calls.length === 1)
    await settle()
    assert.deepEqual(task.calls.map(c => c.args), [['start', '64']])
    assert.equal(b.seen.asked.length, 1)
    finish({ exitCode: 0, stdout: 'task:\n  status: In progress\n', stderr: '' })
    await first
    assert.deepEqual(task.calls.map(c => c.args.slice(0, 2)), [['start', '64'], ['show', '75']].slice(0, 1))
  } finally {
    b.stop()
  }
})

test('判断の画面: もう一度は Blocked に、完了にするは PR のない In review にだけ出る。やめたら動かさない', async () => {
  for (const [id, status, pr, shown] of [['110', 'Blocked', 'https://github.com/jyoka/task-hub/pull/36', ['approve', 'sendBack', 'note', 'retry']],
    ['75', 'In review', 'https://github.com/jyoka/task-hub/pull/36', ['approve', 'sendBack', 'note']],
    ['75', 'In review', '', ['approve:disabled', 'sendBack', 'note', 'finish']],
    ['90', 'wait for merge', '', ['approve:disabled', 'sendBack', 'note']]] as Array<[string, string, string, string[]]>) {
    const task = fakeTask(() => showOf(id, status, '2026-11-03T00:00:00Z', pr).replace(/\\n\\nPR: [^"]*/, ''))
    const b = start(listRun, NO_FILES, memento(), task.exec)
    try {
      await ready(b, task)
      await b.seen.commands.get('taskHub.task.decide')!(id)
      assert.deepEqual(buttonsOf(b.seen.panels[0].webview.html), shown, `${status} ${pr}`)
    } finally {
      b.stop()
    }
  }
  const task = fakeTask(() => showOf('75', 'In review', '2026-11-03T00:00:00Z', '').replace(/\\n\\nPR: [^"]*/, ''))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!('75')
    const panel = b.seen.panels[0]
    b.seen.answers.push(undefined)
    panel.send({ type: 'act', action: 'finish', text: '' })
    await eventually(() => panel.posted.length === 1)
    assert.equal(b.seen.asked[0].text, '#75 Test kiro automation workflow を完了にしますか?')
    assert.equal(b.seen.asked[0].detail, 'task done 75')
    assert.equal(task.calls.length, 1) // only the show
    b.seen.answers.push('完了にする')
    panel.send({ type: 'act', action: 'finish', text: '' })
    await eventually(() => task.calls.length === 3 && panel.title === '#90 判断', 'the next card')
    assert.deepEqual(task.calls[1].args, ['done', '75'])
    await b.seen.commands.get('taskHub.task.decide')!('75')
    panel.send({ type: 'act', action: 'start', text: '' }) // Backlog's
    panel.send({ type: 'act', action: 'cancel', text: '' }) // the row's action: not taken by the view
    await settle()
    assert.deepEqual(task.calls.slice(3).map(c => c.args[0]), ['show'])
  } finally {
    b.stop()
  }
})

test('判断の画面: もう一度は task start を動かし、待っているだけなら始まったと出さない', async () => {
  const task = fakeTask(() => showOf('110', 'Blocked', '2026-11-03T00:00:00Z'))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!('110')
    const panel = b.seen.panels[0]
    b.seen.answers.push('もう一度動かす')
    task.acted = { exitCode: 0, stdout: 'task:\n  id: 110\n  status: Ready\n  waits_for: #109 (it starts by itself once they are done)\n', stderr: '' }
    panel.send({ type: 'act', action: 'retry', text: '' })
    await eventually(() => task.calls.length === 3 && panel.title === '#75 判断', 'the next card')
    assert.equal(b.seen.asked[0].text, '#110 Test kiro automation workflow をもう一度動かしますか?')
    assert.deepEqual(task.calls[1], { args: ['start', '110'], ms: 300_000 })
    assert.match(panel.webview.html, /✓ #110 もう一度: 済み · Ready にしました。まだ始まっていません\(待ち: #109\)</)
    assert.doesNotMatch(panel.webview.html, /始まりました/)
  } finally {
    b.stop()
  }
})

// ---------- the refresh button during a run, the copy, the read ahead, the page over a redraw ----------

test('更新ボタン: 見張りの task list が動いている間に押すと、そのあと --max-age 0 で 1 回だけ読む。同時に 2 つ動かない', async () => {
  await watched(async state => {
    const fresh: boolean[] = []
    let now = 0
    let most = 0
    const ends: Array<() => void> = []
    const b = start(async f => {
      fresh.push(f === true)
      most = Math.max(most, ++now)
      await new Promise<void>(r => ends.push(r))
      now--
      return listRun()
    }, NO_FILES, memento(), NO_EXEC, WATCH_MS)
    try {
      await until(() => fresh.length === 1)
      ends[0]()
      await until(() => b.seen.trees[0].description !== '')
      await sleep(WATCH_MS * 3)
      touch(join(state, 'board-cache.stale'))
      await until(() => fresh.length === 2) // the watch's run, which does not end yet
      const told: string[] = []
      const presses = [b.refresh().then(() => told.push('one')), b.refresh().then(() => told.push('two'))]
      touch(join(state, 'events.jsonl')) // and the files change too: the same one run reads that
      await sleep(WATCH_MS * 5)
      assert.deepEqual(fresh, [false, false])
      ends[1]()
      await until(() => fresh.length === 3)
      assert.deepEqual(fresh, [false, false, true])
      assert.deepEqual(told, []) // the button is done once its own run is
      ends[2]()
      await Promise.all(presses)
      await sleep(WATCH_MS * 8)
      assert.equal(fresh.length, 3)
      assert.equal(most, 1)
    } finally {
      b.stop()
      for (const end of ends) end()
    }
  })
})

// A fake `task` whose `show` answers only when the test says so: `asked` has each call, in order.
const heldTask = () => {
  const asked: Array<{ id: string; answer: (ran: unknown) => void }> = []
  const count = { now: 0, most: 0 }
  const exec: Exec = args => {
    assert.deepEqual([args[0], ...args.slice(2)], ['show', '--json', '--files'])
    count.most = Math.max(count.most, ++count.now)
    return new Promise(resolve => asked.push({ id: args[1], answer: ran => { count.now--; resolve(ran) } }))
  }
  return { asked, count, exec, ids: () => asked.map(a => a.id) }
}
const answered = (id: string, status = 'In review', reported = '2026-11-03T00:00:00Z') =>
  ({ exitCode: 0, stdout: showOf(id, status, reported), stderr: '' })
// A board of these cards, [id, status].
const boardOf = (cards: Array<[string, string]>) => ({ exitCode: 0, stderr: '',
  stdout: `counts: Blocked=1\ntasks[${cards.length}]{id,title,status,repo,agent,waits_for}:\n` +
    cards.map(([id, status]) => `  "${id}",カード ${id},${status},jyoka/task-hub,"",""\n`).join('') })
const READING = /\d\d:\d\d に読んだもの · 読み直しています/

test('判断の画面: 2 回目は、task show が答える前に、前に読んだ中身と「読み直しています」を出す。答えたら描き直す', async () => {
  const task = heldTask()
  const b = start(async () => boardOf([['64', 'Backlog']]), NO_FILES, memento(), task.exec)
  const open = () => b.seen.commands.get('taskHub.task.decide')!('75') as Promise<void>
  try {
    const first = open()
    await eventually(() => task.asked.length === 1)
    task.asked[0].answer(answered('75'))
    await first
    b.seen.panels[0].dispose()
    const second = open()
    await eventually(() => /挨拶を足した/.test(b.seen.panels[1]?.webview.html ?? ''), 'the copy')
    const page = b.seen.panels[1]
    assert.equal(task.asked.length, 2)
    assert.equal(task.count.now, 1) // not answered yet
    assert.match(page.webview.html, READING)
    assert.match(page.webview.html, /<h2>Summary/)
    task.asked[1].answer({ ...answered('75'), stdout: showOf('75', 'In review', '2026-11-04T00:00:00Z').replaceAll('挨拶を足した', '別れの挨拶も足した') })
    await second
    assert.match(page.webview.html, /別れの挨拶も足した/)
    assert.doesNotMatch(page.webview.html, /読み直しています/)
    assert.match(page.webview.html, /\d\d:\d\d に読んだ</)
    // the same tab opened again: the copy again, at once
    const third = open()
    await eventually(() => READING.test(page.webview.html), 'the copy in the open tab')
    assert.match(page.webview.html, /別れの挨拶も足した/)
    task.asked[2].answer(answered('75'))
    await third
  } finally {
    b.stop()
  }
})

test('判断の画面: 控えがなければ、ボードにあるカードの欄と「読んでいます」を出す', async () => {
  const task = heldTask()
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await eventually(() => task.asked.length === 1) // reading ahead: the first of the cards waiting
    assert.deepEqual(task.ids(), ['110'])
    const opened = b.seen.commands.get('taskHub.task.decide')!('75') as Promise<void>
    await eventually(() => task.asked.length === 2, 'opened: not behind the one read ahead')
    const html = b.seen.panels[0].webview.html
    assert.match(html, /<h1>#75 Test kiro automation workflow<\/h1>/)
    assert.match(html, /<span class="status">In review<\/span> · jyoka\/task-hub/)
    assert.match(html, /読んでいます/)
    task.asked[1].answer(answered('75'))
    await opened
    assert.match(b.seen.panels[0].webview.html, /挨拶を足した/)
  } finally {
    b.stop()
  }
})

test('判断の画面: 読み直しが失敗しても前に読んだ中身を残し、理由を 1 行で出す。次に読めたら消える', async () => {
  let answer: unknown = answered('75')
  const b = start(listRun, NO_FILES, memento(), async () => answer)
  try {
    await b.refresh()
    await b.seen.commands.get('taskHub.task.decide')!('75')
    const panel = b.seen.panels[0]
    answer = { exitCode: 1, stdout: 'error: HTTP 502: <Bad> Gateway\nhelp: try again\n', stderr: '' }
    panel.send({ type: 'command', name: 'reload' })
    await eventually(() => /読み直せませんでした/.test(panel.webview.html), 'why')
    assert.match(panel.webview.html, /<p class="read failed">\d\d:\d\d に読んだもの · 読み直せませんでした: HTTP 502: &lt;Bad&gt; Gateway<\/p>/)
    assert.match(panel.webview.html, /挨拶を足した/)
    assert.match(panel.webview.html, /data-act="approve" data-off="">/) // and it can still be acted on
    panel.dispose() // the copy outlives the tab
    await b.seen.commands.get('taskHub.task.decide')!('75')
    assert.match(b.seen.panels[1].webview.html, /挨拶を足した/)
    assert.match(b.seen.panels[1].webview.html, /読み直せませんでした/)
    answer = answered('75')
    b.seen.panels[1].send({ type: 'command', name: 'reload' })
    await eventually(() => /に読んだ</.test(b.seen.panels[1]?.webview.html ?? ''), 'read again')
    assert.doesNotMatch(b.seen.panels[1].webview.html, /読み直せませんでした|読み直しています/)
  } finally {
    b.stop()
  }
})

test('判断の画面: 前の日に読んだ中身には、時刻に日付を付ける', async () => {
  const task = heldTask()
  const b = start(async () => boardOf([['75', 'In review']]), NO_FILES, memento(), task.exec)
  mock.timers.enable({ apis: ['Date'], now: new Date(2026, 11, 28, 21, 4) })
  try {
    await eventually(() => task.asked.length === 1)
    task.asked[0].answer(answered('75'))
    await settle()
    mock.timers.setTime(new Date(2026, 11, 29, 9, 0).getTime())
    void b.seen.commands.get('taskHub.task.decide')!('75')
    await eventually(() => />12\/28 21:04 に読んだもの · 読み直しています</.test(b.seen.panels[0]?.webview.html ?? ''))
  } finally {
    mock.timers.reset()
    b.stop()
  }
})

test('先読み: 判断を待つカードが増えるか Status が変わると、そのカードの task show を 1 回だけ呼ぶ。同時に 2 つ動かない', async () => {
  const task = heldTask()
  let cards: Array<[string, string]> = [['1', 'In review'], ['2', 'In progress'], ['3', 'Backlog']]
  const globalState = memento()
  let broken = false
  const b = start(async () => broken ? { reason: 'offline' } : boardOf(cards), NO_FILES, globalState, task.exec)
  try {
    await eventually(() => task.asked.length === 1)
    task.asked[0].answer(answered('1'))
    await b.refresh()
    await settle()
    assert.deepEqual(task.ids(), ['1']) // nothing changed
    // one more waiting: only that one, once, however often the board is read
    cards = [['1', 'In review'], ['2', 'Blocked'], ['3', 'Backlog']]
    await b.refresh()
    await b.refresh()
    assert.deepEqual(task.ids(), ['1', '2'])
    // two more while it has not answered: they wait for it, one after the other
    cards = [['1', 'wait for merge'], ['2', 'Blocked'], ['3', 'In review']]
    await b.refresh()
    await settle()
    assert.deepEqual(task.ids(), ['1', '2'])
    task.asked[1].answer({ exitCode: 1, stdout: 'error: HTTP 502\n', stderr: '' }) // a failure is not told
    await eventually(() => task.asked.length === 3)
    await settle()
    assert.equal(task.asked.length, 3)
    task.asked[2].answer(answered(task.asked[2].id))
    await eventually(() => task.asked.length === 4)
    task.asked[3].answer(answered(task.asked[3].id))
    assert.deepEqual(task.ids().slice(2).sort(), ['1', '3'])
    // a board that could not be read changes nothing
    broken = true
    await b.refresh()
    broken = false
    await b.refresh()
    await settle()
    assert.equal(task.asked.length, 4)
    assert.equal(task.count.most, 1)
    assert.deepEqual([b.seen.panels, b.seen.warnings, b.seen.messages], [[], [], []])
    // read ahead: its first open shows the content before `task show` answers
    void b.seen.commands.get('taskHub.task.decide')!('3')
    await eventually(() => /挨拶を足した/.test(b.seen.panels[0]?.webview.html ?? ''), 'the copy read ahead')
    assert.match(b.seen.panels[0].webview.html, READING)
    assert.deepEqual(globalState.writes, []) // the copies are in memory only
  } finally {
    b.stop()
  }
})

test('先読み: 読んでいる途中のカードを開くと、その答えを使い、2 回は呼ばない。拡張を閉じると続きを読まない', async () => {
  const task = heldTask()
  const b = start(async () => boardOf([['1', 'In review'], ['2', 'In review'], ['3', 'In review']]), NO_FILES, memento(), task.exec)
  try {
    await eventually(() => task.asked.length === 1)
    const opened = b.seen.commands.get('taskHub.task.decide')!(task.asked[0].id) as Promise<void>
    await settle()
    assert.equal(task.asked.length, 1)
    task.asked[0].answer(answered(task.asked[0].id))
    await opened
    assert.match(b.seen.panels[0].webview.html, /挨拶を足した/)
    await eventually(() => task.asked.length === 2) // the next one read ahead
    b.stop()
    task.asked[1].answer(answered(task.asked[1].id))
    await settle()
    await settle()
    assert.equal(task.asked.length, 2)
  } finally {
    b.stop()
  }
})

test('判断の画面: 読んでいる間に操作しても、操作より前に始めた読みの答えで上書きしない', async () => {
  const task = heldTask()
  const acts: string[][] = []
  const b = start(async () => boardOf([['75', 'Ready']]), NO_FILES, memento(), async (args, ms) =>
    args[0] === 'show' ? task.exec(args, ms) : (acts.push(args), { exitCode: 0, stdout: 'ok\n', stderr: '' }))
  try {
    await b.refresh()
    void b.seen.commands.get('taskHub.task.decide')!('75')
    await eventually(() => task.asked.length === 1)
    task.asked[0].answer(answered('75', 'Ready'))
    await settle()
    void b.seen.commands.get('taskHub.task.decide')!('75')
    await eventually(() => task.asked.length === 2 && READING.test(b.seen.panels[0]?.webview.html ?? ''))
    b.seen.panels[0].send({ type: 'act', action: 'note', text: 'x' })
    await eventually(() => task.asked.length === 3, 'read again after the action, not the read from before it')
    assert.deepEqual(acts, [['comment', '75', '-']])
    task.asked[2].answer(answered('75', 'In progress'))
    await eventually(() => /<span class="status">In progress</.test(b.seen.panels[0]?.webview.html ?? ''))
    task.asked[1].answer(answered('75', 'Ready')) // late
    await settle()
    await settle()
    assert.match(b.seen.panels[0].webview.html, /<span class="status">In progress</)
    b.seen.panels[0].dispose()
    void b.seen.commands.get('taskHub.task.decide')!('75')
    await eventually(() => READING.test(b.seen.panels[1]?.webview.html ?? ''))
    assert.match(b.seen.panels[1].webview.html, /<span class="status">In progress</) // nor in the copy
  } finally {
    b.stop()
  }
})

// media/decide.js run on the page the extension wrote, with just the DOM it uses. `state` stands for what VS Code keeps
// for the tab (setState) while its html is replaced: it is given to the next page of the same tab.
const unesc = (s: string) => s.replace(/&(lt|gt|quot|#39|amp);/g, (_, n) => ({ lt: '<', gt: '>', quot: '"', '#39': "'", amp: '&' })[n as string]!)
// `y`: where the page before it was scrolled to. As VS Code and Kiro do (webview/browser/pre/index.html), a new page still at 0 is
// scrolled there, before the page's own `load` listeners run. `max`: how far the page can scroll as its script runs.
const openPage = (html: string, tab: { state?: any; y?: number }, max = Infinity) => {
  const on: Record<string, Array<(e: any) => void>> = {}
  const listen = (type: string, l: (e: any) => void) => { (on[type] ??= []).push(l) }
  const fire = (type: string, e: any = {}) => { for (const l of on[type] ?? []) l(e) }
  const area = html.match(/<textarea id="box"([^>]*)>([\s\S]*?)<\/textarea>/)
  const document: any = { activeElement: null, hasFocus: () => true, addEventListener: listen }
  const box: any = area && { value: unesc(area[2]), defaultValue: unesc(area[2]), readOnly: / readonly/.test(area[1]),
    dataset: { sent: area[1].match(/data-sent="(\d+)"/)?.[1] }, selectionStart: 0, selectionEnd: 0,
    setSelectionRange(a: number, z: number) { this.selectionStart = a; this.selectionEnd = z },
    focus() { document.activeElement = this }, blur() { document.activeElement = null }, addEventListener: listen }
  const seen: any[] = [] // what was scrolled into view, in order
  const folds = [...html.matchAll(/<details data-fold="(\w+)"( open)?/g)].map(m => ({ dataset: { fold: m[1] }, open: Boolean(m[2]),
    scrollIntoView() { seen.push(this) } }))
  document.body = { dataset: { card: html.match(/<body data-card="(\d+)"/)?.[1], reported: html.match(/<body [^>]*data-reported="([^"]*)"/)?.[1] } }
  class Element {}
  class HTMLInputElement extends Element {}
  const items = [...html.matchAll(/<input type="checkbox" data-item="(\d+)"( checked)?/g)].map(m => {
    const li = { at: false, classList: { toggle: (name: string, on: boolean) => { if (name === 'at') li.at = on } }, scrollIntoView() { seen.push(li) } }
    return Object.assign(new HTMLInputElement(), { li, dataset: { item: m[1] }, checked: Boolean(m[2]), closest: (q: string) => q === 'li' ? li : null,
      click() { this.checked = !this.checked; fire('change', { target: this }) } })
  })
  const listed = html.match(/<dialog id="keys"[^>]* data-keys="([^"]*)"/)
  const list: any = listed && { dataset: { keys: unesc(listed[1]) }, open: false, showModal() { this.open = true },
    close() { this.open = false }, addEventListener() {} }
  const line = (id: string) => {
    const m = html.match(new RegExp(`<p id="${id}"[^>]*?(?: data-ms="(\\d+)")?>([^<]*)</p>`))
    return m ? { dataset: { ms: m[1] }, textContent: unesc(m[2]) } : null
  }
  const lines: Record<string, any> = { flash: line('flash'), left: line('left') }
  const buttons = [...html.matchAll(/data-act="(\w+)" data-off="(\d?)"( disabled)?/g)].map(m => ({ dataset: { act: m[1], off: m[2] }, disabled: Boolean(m[3]) }))
  document.documentElement = { scrollHeight: 5000 }
  document.querySelector = (q: string) => q === 'footer' ? { offsetHeight: 200 } : null
  document.getElementById = (id: string) => id === 'box' ? box : id === 'keys' ? list : id in lines ? lines[id] : { append() {} }
  document.createElement = () => ({})
  document.querySelectorAll = (q: string) => q.startsWith('details') ? folds : q.startsWith('button') ? buttons : q.startsWith('input') ? items : []
  const posted: any[] = []
  const window: any = { scrollY: 0, innerHeight: 800, scrollTo: (_: number, y: number) => { window.scrollY = Math.max(0, Math.min(y, max)) },
    scrollBy: (_: number, y: number) => window.scrollTo(0, window.scrollY + y), addEventListener: listen }
  const later: Array<{ fn: () => void; ms: number }> = [] // what waits a second or more; the rest runs at once
  runInNewContext(readFileSync(join(ROOT, 'media', 'decide.js'), 'utf8'), { document, window, clearTimeout: () => {},
    setTimeout: (fn: () => void, ms: number) => (ms >= 1000 ? later.push({ fn, ms }) : fn(), 1), Element, HTMLInputElement,
    acquireVsCodeApi: () => ({ postMessage: (m: unknown) => posted.push(m), getState: () => tab.state,
      setState: (s: unknown) => { tab.state = JSON.parse(JSON.stringify(s)) } }) })
  if (window.scrollY === 0) window.scrollY = tab.y ?? 0
  fire('load')
  return { box, folds, window, document, posted, fire, lines, buttons, later, items, list, seen,
    // the keys this page carries, as media/decide.js reads them
    keys: (list ? JSON.parse(list.dataset.keys) : []) as Array<{ key: string; do: string; arg?: string }>,
    // A key pressed where the focus is (or on a button, `on`). True when the page took it (preventDefault).
    press(key: string, { on, ...e }: any = {}): boolean {
      let taken = false
      const target = on ? Object.assign(new Element(), { closest: (q: string) => q.includes(on) ? {} : null }) : document.activeElement ?? new Element()
      if (!target.closest) target.closest = () => null
      fire('keydown', { key, target, isComposing: false, repeat: false, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false,
        preventDefault: () => { taken = true }, ...e })
      return taken
    },
    type(text: string, at = text.length) {
      box.focus()
      box.value = text
      box.setSelectionRange(at, at)
      fire('input')
      fire('selectionchange')
    } }
}

// VS Code gives the focus back to the Webview after a modal, but not always to the page in it (test/host/decide.mjs saw it).
test('判断の画面: 確かめに答えたあと、ページがフォーカスを取り戻す。確かめのない知らせでは取らない', async () => {
  const task = fakeTask(() => showOf('75', 'In review', '2026-11-03T00:00:00Z'))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await ready(b, task)
    await b.seen.commands.get('taskHub.task.decide')!('75')
    const panel = b.seen.panels[0]
    const p = openPage(panel.webview.html, {})
    let taken = 0
    p.window.focus = () => { taken++ }
    b.seen.answers.push(undefined) // Esc
    panel.send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => panel.posted.length === 1)
    p.fire('message', { data: panel.posted[0] })
    assert.equal(taken, 1)
    panel.send({ type: 'act', action: 'note', text: '' }) // told at once, nothing asked
    await eventually(() => panel.posted.length === 2)
    p.fire('message', { data: panel.posted[1] })
    assert.equal(panel.posted[1].text, 'メモ: コメント欄が空です')
    assert.equal(taken, 1)
  } finally {
    b.stop()
  }
})

test('判断の画面: 描き直しても、同じカードなら文、カーソル、位置、開いた節が残り、別のカードには混ざらない。送った文は戻らない', async () => {
  const task = fakeTask(id => showOf(id, id === '111' ? 'Ready' : 'In review', '2026-11-03T00:00:00Z'))
  const b = start(listRun, NO_FILES, memento(), task.exec)
  try {
    await b.refresh()
    await b.seen.commands.get('taskHub.task.decide')!('111') // a card that stays in the tab after a note
    const panel = b.seen.panels[0]
    const tab: { state?: any } = {}
    const one = openPage(panel.webview.html, tab)
    one.type('書きかけの文 <b>', 3)
    one.folds.find(f => f.dataset.fold === 'comments')!.open = true
    one.fire('toggle')
    one.window.scrollY = 420
    one.fire('scroll')
    // drawn again, before the extension heard of the text (the page tells it a moment later)
    const calls = task.calls.length
    panel.send({ type: 'command', name: 'reload' })
    await eventually(() => task.calls.length > calls && /に読んだ</.test(panel.webview.html))
    const two = openPage(panel.webview.html, tab)
    assert.equal(two.box.value, '書きかけの文 <b>')
    assert.deepEqual([two.box.selectionStart, two.box.selectionEnd], [3, 3])
    assert.equal(two.document.activeElement, two.box)
    assert.equal(two.window.scrollY, 420)
    assert.deepEqual(two.folds.filter(f => f.open).map(f => f.dataset.fold), ['comments'])
    assert.deepEqual(two.posted.filter(m => m.type === 'draft').map(m => m.text), ['書きかけの文 <b>']) // the extension has it too
    // another card's page, with what this tab kept
    await b.seen.commands.get('taskHub.task.decide')!('110')
    const other = openPage(panel.webview.html, { state: structuredClone(tab.state) })
    assert.equal(other.box.value, '')
    assert.ok(other.window.scrollY <= 1)
    assert.equal(other.document.activeElement, null)
    assert.deepEqual(other.folds.filter(f => f.open), [])
    await b.seen.commands.get('taskHub.task.decide')!('111')
    // sent: the page drawn next has an empty box, even when it is drawn before this page kept that
    const before = structuredClone(tab.state)
    panel.send({ type: 'act', action: 'note', text: two.box.value })
    const done = () => panel.posted.find((m: any) => m.kind === 'done')
    await eventually(() => done() && /に読んだ</.test(panel.webview.html))
    assert.equal(done().clear, true)
    assert.equal(openPage(panel.webview.html, { state: before }).box.value, '')
    // and what is typed after it was sent stays
    two.fire('message', { data: done() })
    assert.equal(two.box.value, '')
    two.type('次のメモ')
    assert.equal(openPage(panel.webview.html, tab).box.value, '次のメモ')
  } finally {
    b.stop()
  }
})

// ---------- one tab, the next card, Backlog, a note on any card ----------

// A board whose cards can change (`cards`), and a `task` whose `show` says each card's status now. `acted` answers the actions.
const boardAndTask = (cards: Array<[string, string]>) => {
  const live = { cards }
  const task = fakeTask(id => showOf(id, live.cards.find(c => c[0] === id)?.[1] ?? 'Done', '2026-11-03T00:00:00Z').replaceAll('Test kiro automation workflow', `カード ${id}`))
  const b = start(async () => boardOf(live.cards), NO_FILES, memento(), task.exec)
  const waiting = cards.filter(([, s]) => /^(In review|wait for merge|Blocked)$/.test(s)).length
  return { live, task, b, decide: (id: string) => b.seen.commands.get('taskHub.task.decide')!(id) as Promise<void>,
    acts: () => task.calls.filter(c => c.args[0] !== 'show').map(c => c.args),
    shows: (id: string) => task.calls.filter(c => c.args[0] === 'show' && c.args[1] === id).length,
    async ready() {
      await b.refresh()
      await eventually(() => task.calls.length === waiting, 'read ahead')
      await settle()
    } }
}

test('次のカード: 承認が済むと、同じタブが次の判断を待つカードになり、「✓ 済み」を 8 秒出す。残りの数も出す', async () => {
  const t = boardAndTask([['1', 'In review'], ['2', 'In review'], ['3', 'In review'], ['4', 'Backlog']])
  try {
    await t.ready()
    await t.decide('1')
    const [panel] = t.b.seen.panels
    assert.equal(panel.title, '#1 判断')
    assert.match(panel.webview.html, /<p id="left"[^>]*>2 more to decide<\/p>/)
    assert.doesNotMatch(panel.webview.html, /✓/)
    t.b.seen.answers.push('承認する')
    panel.send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => panel.title === '#2 判断' && /に読んだ</.test(panel.webview.html), 'the next card')
    assert.deepEqual(t.acts(), [['merge', '1']])
    assert.equal(t.b.seen.panels.length, 1)
    assert.equal(panel.disposed, false)
    assert.match(panel.webview.html, /<h1>#2 カード 2<\/h1>/)
    const page = openPage(panel.webview.html, {})
    assert.equal(page.lines.flash.textContent, '✓ #1 承認: 済み')
    const [gone] = page.later
    assert.ok(gone.ms > 7000 && gone.ms <= 8000, `${gone.ms}`)
    gone.fn()
    assert.equal(page.lines.flash.textContent, '')
    assert.deepEqual(t.b.seen.messages, []) // told in the page
    // the last card goes round to the first; behind another tab, where the line would pass unseen, it is a notification too
    await t.decide('3')
    panel.visible = false
    t.b.seen.answers.push('差し戻しする')
    panel.send({ type: 'act', action: 'sendBack', text: '直す' })
    await eventually(() => panel.title === '#1 判断', 'round to the top')
    assert.match(panel.webview.html, /✓ #3 差し戻し: 済み/)
    assert.doesNotMatch(panel.webview.html, /✓ #1/)
    assert.deepEqual(t.b.seen.messages, ['✓ #3 差し戻し: 済み'])
  } finally {
    t.b.stop()
  }
})

test('次のカード: ほかに判断するカードがなければ、タブを閉じてボードに戻り、同じ 1 行を通知で出す', async () => {
  const t = boardAndTask([['1', 'In review'], ['4', 'Backlog'], ['5', 'Ready']])
  try {
    await t.ready()
    await t.decide('1')
    const [panel] = t.b.seen.panels
    assert.match(panel.webview.html, />no other card to decide</)
    t.b.seen.answers.push('承認する')
    panel.send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => panel.disposed, 'closed')
    await settle()
    assert.deepEqual(t.b.seen.messages, ['✓ #1 承認: 済み'])
    assert.ok(t.b.seen.executed.some(e => e[0] === 'taskHub.board.show'))
    assert.equal(t.b.seen.panels.length, 1)
  } finally {
    t.b.stop()
  }
})

test('次のカード: 失敗したら同じカードのまま、task の出力を出し、文を残す', async () => {
  const t = boardAndTask([['1', 'In review'], ['2', 'In review']])
  try {
    await t.ready()
    await t.decide('1')
    const [panel] = t.b.seen.panels
    t.task.acted = { exitCode: 1, stdout: 'error: HTTP 502: Bad Gateway\n', stderr: '' }
    t.b.seen.answers.push('差し戻しする')
    panel.send({ type: 'act', action: 'sendBack', text: '大文字に' })
    await eventually(() => panel.posted.at(-1)?.kind === 'failed')
    await settle()
    assert.equal(panel.title, '#1 判断')
    assert.match(panel.posted.at(-1).text, /error: HTTP 502: Bad Gateway/)
    assert.equal(panel.posted.at(-1).clear, false)
    // the text and what task printed are there again after another card was in the tab
    await t.decide('2')
    assert.doesNotMatch(panel.webview.html, /大文字に|HTTP 502/)
    await t.decide('1')
    assert.match(panel.webview.html, /<textarea[^>]*>大文字に<\/textarea>/)
    assert.match(panel.webview.html, /class="result failed">[\s\S]*HTTP 502/)
    assert.deepEqual(t.b.seen.messages, [])
  } finally {
    t.b.stop()
  }
})

test('次のカード: 控えがなくても、結果の 1 行と「読んでいます」を先に出す', async () => {
  const task = heldTask()
  const b = start(async () => boardOf([['1', 'In review'], ['2', 'In review']]), NO_FILES, memento(), async (args, ms) =>
    args[0] === 'show' ? task.exec(args, ms) : { exitCode: 0, stdout: 'ok\n', stderr: '' })
  try {
    await eventually(() => task.asked.length === 1)
    task.asked[0].answer(answered('1'))
    await eventually(() => task.asked.length === 2) // 2 is being read ahead: no answer yet
    void b.seen.commands.get('taskHub.task.decide')!('1')
    await eventually(() => /挨拶を足した/.test(b.seen.panels[0]?.webview.html ?? ''))
    b.seen.answers.push('承認する')
    b.seen.panels[0].send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => b.seen.panels[0].title === '#2 判断')
    assert.match(b.seen.panels[0].webview.html, /✓ #1 承認: 済み/)
    assert.match(b.seen.panels[0].webview.html, /<h1>#2 カード 2<\/h1>[\s\S]*読んでいます/)
  } finally {
    b.stop()
  }
})

test('次のカード: 動かしたばかりのカードには、ボードを読み直すまで戻らず、数にも入れない。読み直すと数が変わる', async () => {
  const cards: Array<[string, string]> = [['1', 'In review'], ['2', 'In review'], ['3', 'In review']]
  const task = fakeTask(id => showOf(id, 'In review', '2026-11-03T00:00:00Z'))
  let hold: Promise<void> | undefined
  let let_go = () => {}
  let live = cards
  const b = start(async () => { await hold; return boardOf(live) }, NO_FILES, memento(), task.exec)
  try {
    await b.refresh()
    await eventually(() => task.calls.length === 3)
    await b.seen.commands.get('taskHub.task.decide')!('2')
    const [panel] = b.seen.panels
    hold = new Promise<void>(r => { let_go = r }) // `task list` does not answer from here on
    const back = async (next: string) => {
      b.seen.answers.push('差し戻しする')
      panel.send({ type: 'act', action: 'sendBack', text: 'x' })
      await eventually(() => panel.title === next && /に読んだ</.test(panel.webview.html), next)
    }
    await back('#3 判断')
    assert.match(panel.webview.html, />1 more to decide</)
    await back('#1 判断')
    assert.match(panel.webview.html, />no other card to decide</) // 2 and 3 are moved, whatever the board as last read says
    live = [['1', 'In review'], ['2', 'Ready'], ['3', 'In review'], ['9', 'Blocked']]
    let_go()
    await eventually(() => panel.posted.some((m: any) => m.type === 'left' && m.text === '2 more to decide'), 'the count follows the board')
    const page = openPage(panel.webview.html, {})
    page.fire('message', { data: { type: 'left', card: '1', text: '2 more to decide' } })
    assert.equal(page.lines.left.textContent, '2 more to decide')
  } finally {
    b.stop()
  }
})

test('次のカード: 操作のあとの task list が失敗しても、済んだカードには戻らず、数にも入れない。次に読めたら今のボードに合わせる', async () => {
  const task = fakeTask(id => showOf(id, 'In review', '2026-11-03T00:00:00Z'))
  let board: unknown = boardOf([['1', 'In review'], ['2', 'In review'], ['3', 'In review']])
  const b = start(async () => board, NO_FILES, memento(), task.exec)
  try {
    await b.refresh()
    await eventually(() => task.calls.length === 3)
    await b.seen.commands.get('taskHub.task.decide')!('1')
    const [panel] = b.seen.panels
    board = { exitCode: 1, stdout: 'error: HTTP 502\n', stderr: '' }
    for (const next of ['#2 判断', '#3 判断']) {
      b.seen.answers.push('承認する')
      panel.send({ type: 'act', action: 'approve', text: '' })
      await eventually(() => panel.title === next && /に読んだ</.test(panel.webview.html), next)
      for (let i = 0; i < 20; i++) await settle() // the board's read has failed by now
    }
    const page = openPage(panel.webview.html, {})
    for (const m of panel.posted) page.fire('message', { data: m })
    assert.equal(page.lines.left.textContent, 'no other card to decide')
    board = boardOf([['1', 'wait for merge'], ['2', 'Ready'], ['3', 'In review']])
    await b.refresh()
    assert.equal(panel.posted.at(-1).text, '1 more to decide')
  } finally {
    b.stop()
  }
})

test('次のカード: ほかの操作が動いているカードへは進まない。行の操作が動いているカードの画面のボタンは、動かさずにそう出す', async () => {
  const t = boardAndTask([['1', 'In review'], ['2', 'In review'], ['3', 'In review'], ['4', 'Backlog']])
  try {
    await t.ready()
    let finish = (_: unknown) => {}
    t.task.acted = new Promise(resolve => { finish = resolve })
    await t.decide('2')
    const [panel] = t.b.seen.panels
    t.b.seen.answers.push('差し戻しする')
    panel.send({ type: 'act', action: 'sendBack', text: 'x' })
    await eventually(() => t.acts().length === 1)
    await t.decide('1')
    assert.match(panel.webview.html, />1 more to decide</)
    t.task.acted = { exitCode: 0, stdout: 'ok\n', stderr: '' }
    t.b.seen.answers.push('承認する')
    panel.send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => panel.title === '#3 判断', 'not the one still running')
    finish({ reason: '300 秒で終わらなかったので止めました' })
    await eventually(() => t.b.seen.warnings.length === 1)
    assert.deepEqual(t.b.seen.warnings, ['#2 差し戻し: 失敗。300 秒で終わらなかったので止めました'])
    // the row's Start runs, and its card is opened
    t.task.acted = new Promise(resolve => { finish = resolve })
    t.b.seen.answers.push('始める')
    const row = t.b.seen.commands.get('taskHub.task.start')!('4')
    await eventually(() => t.acts().length === 3)
    await t.decide('4')
    panel.send({ type: 'act', action: 'note', text: 'メモ' })
    await settle()
    assert.equal(t.acts().length, 3)
    assert.deepEqual([panel.posted.at(-1).kind, /ボードの行からの操作が動いています/.test(panel.posted.at(-1).text)], ['notrun', true])
    finish({ exitCode: 0, stdout: 'task:\n  status: In progress\n', stderr: '' })
    await row
    assert.match(panel.webview.html, /<textarea[^>]*>メモ<\/textarea>/)
  } finally {
    t.b.stop()
  }
})

test('次のカード: タブが後ろにあるうちに最後のカードが済むと、通知だけを出し、フォーカスをボードに移さない', async () => {
  const t = boardAndTask([['1', 'In review']])
  try {
    await t.ready()
    await t.decide('1')
    const [panel] = t.b.seen.panels
    t.b.seen.answers.push('承認する')
    panel.visible = false
    panel.send({ type: 'act', action: 'approve', text: '' })
    await eventually(() => panel.disposed)
    await settle()
    assert.deepEqual(t.b.seen.messages, ['✓ #1 承認: 済み'])
    assert.ok(!t.b.seen.executed.some(e => e[0] === 'taskHub.board.show'))
  } finally {
    t.b.stop()
  }
})

test('Backlog: 行を押すと Goal を先頭に出し、「承認(Ready)」は確かめたあとだけ task start を動かす。やめると動かない', async () => {
  const t = boardAndTask([['1', 'In review'], ['4', 'Backlog']])
  try {
    await t.ready()
    const row = t.b.view('Backlog 1')[0]
    await t.b.seen.commands.get(row.command.command)!(...row.command.arguments)
    const [panel] = t.b.seen.panels
    assert.equal(panel.title, '#4 判断')
    const html = panel.webview.html
    assert.match(html, /<main>\s*<section class=""><h2>Goal<\/h2><div class="md"><pre>Goal<\/pre>/)
    assert.deepEqual(buttonsOf(html), ['start', 'note'])
    assert.match(html, /data-act="start"[^>]*>承認\(Ready\)<\/button>/)
    assert.match(html, />1 more to decide</)
    t.b.seen.answers.push(undefined)
    panel.send({ type: 'act', action: 'start', text: '' })
    await eventually(() => panel.posted.at(-1)?.kind === 'notrun')
    assert.deepEqual(t.b.seen.asked, [{ text: '#4 カード 4 を始めますか?', detail: 'task start 4', choices: ['始める'] }]) // as the row's button asks
    assert.deepEqual(t.acts(), [])
    t.b.seen.answers.push('始める')
    t.task.acted = { exitCode: 0, stdout: 'task:\n  id: 4\n  status: Ready\n  waits_for: #3 (it starts by itself once they are done)\n', stderr: '' }
    panel.send({ type: 'act', action: 'start', text: '' })
    await eventually(() => panel.title === '#1 判断', 'the next card to decide')
    assert.deepEqual(t.acts(), [['start', '4']])
    assert.match(panel.webview.html, /✓ #4 承認\(Ready\): 済み · Ready にしました。まだ始まっていません\(待ち: #3\)/)
  } finally {
    t.b.stop()
  }
})

test('Ready と In progress: 本文とコメントを開いて出し、ボタンはメモだけ。メモのあとも同じカードにとどまり、読み直す', async () => {
  for (const [status, group] of [['Ready', '待ち 1'], ['In progress', '実行中 1'], ['In progress › review', '実行中 1']]) {
    const t = boardAndTask([['1', 'In review'], ['5', status]])
    try {
      await t.ready()
      const row = t.b.view(group)[0]
      await t.b.seen.commands.get(row.command.command)!(...row.command.arguments)
      const [panel] = t.b.seen.panels
      const html = panel.webview.html
      assert.deepEqual(buttonsOf(html), ['note'], status)
      assert.match(html, /<main>\s*<section class=""><h2>Goal<\/h2>/)
      assert.match(html, /<details data-fold="comments" open>/)
      assert.match(html, /Please add the key\./)
      assert.match(html, /<summary>コメント 2 件<\/summary>/) // the last run's report is one of them
      assert.doesNotMatch(html, /<h2>Summary|more to decide|自動レビュー/)
      panel.send({ type: 'act', action: 'approve', text: '' })
      panel.send({ type: 'act', action: 'start', text: '' })
      await settle()
      assert.deepEqual([t.acts(), t.b.seen.asked], [[], []])
      const shows = t.shows('5')
      panel.send({ type: 'act', action: 'note', text: '次はここを見て' })
      await eventually(() => t.shows('5') === shows + 1 && /に読んだ</.test(panel.webview.html), 'read again')
      await settle()
      assert.deepEqual(t.acts(), [['comment', '5', '-']])
      assert.equal(panel.title, '#5 判断')
      assert.match(panel.webview.html, /class="result done"/)
      assert.match(panel.webview.html, /<textarea[^>]*><\/textarea>/)
      // a second note, at once: not dropped while the first one's reads go on
      panel.send({ type: 'act', action: 'note', text: 'もう 1 つ' })
      await eventually(() => t.acts().length === 2, 'the second note')
    } finally {
      t.b.stop()
    }
  }
})

test('1 つのタブ: 別の行を押すと中身が替わり、書きかけの文はカードごとに残る。前のページからの遅れた知らせは、今のカードに効かない', async () => {
  const t = boardAndTask([['1', 'In review'], ['2', 'In review']])
  try {
    await t.ready()
    await t.decide('1')
    const [panel] = t.b.seen.panels
    const tab: { state?: any } = {}
    const one = openPage(panel.webview.html, tab)
    one.type('1 への文')
    await t.decide('2') // before the page told the text
    assert.equal(t.b.seen.panels.length, 1)
    assert.equal(panel.revealed, 1)
    assert.equal(panel.title, '#2 判断')
    const two = openPage(panel.webview.html, tab)
    assert.equal(two.box.value, '')
    for (const m of two.posted) panel.send(m) // the new page hands over what the old one had
    panel.send({ type: 'act', card: '1', action: 'note', text: '1 への文' }) // a late press on the page of 1
    panel.send({ type: 'tick', card: '1', item: 0, on: true })
    await settle()
    assert.deepEqual(t.acts(), [])
    assert.deepEqual(t.b.globalState.writes, [])
    panel.send({ type: 'draft', text: '2 への文' })
    await t.decide('1')
    assert.match(panel.webview.html, /<textarea[^>]*>1 への文<\/textarea>/)
    panel.dispose() // the texts outlive the tab
    await t.decide('2')
    assert.equal(t.b.seen.panels.length, 2)
    assert.match(t.b.seen.panels[1].webview.html, /<textarea[^>]*>2 への文<\/textarea>/)
  } finally {
    t.b.stop()
  }
})

test('1 つのタブ: 操作の途中で別のカードに替えると、操作は最後まで動き、結果を通知で出し、開いているカードは動かさない', async () => {
  const t = boardAndTask([['1', 'In review'], ['2', 'In review'], ['3', 'In review']])
  try {
    await t.ready()
    const run = async (id: string, end: unknown) => {
      let finish = (_: unknown) => {}
      t.task.acted = new Promise(resolve => { finish = resolve })
      await t.decide(id)
      const n = t.acts().length
      t.b.seen.answers.push('差し戻しする')
      t.b.seen.panels[0].send({ type: 'act', action: 'sendBack', text: `${id} を直す` })
      await eventually(() => t.acts().length === n + 1)
      await t.decide('3')
      finish(end)
      await settle()
      await settle()
    }
    const [failed, ok] = [{ exitCode: 1, stdout: 'error: HTTP 502\n', stderr: '' }, { exitCode: 0, stdout: 'ok\n', stderr: '' }]
    await run('1', failed)
    assert.deepEqual(t.b.seen.warnings, ['#1 差し戻し: 失敗。error: HTTP 502'])
    await run('2', ok)
    assert.deepEqual(t.b.seen.messages, ['✓ #2 差し戻し: 済み'])
    const [panel] = t.b.seen.panels
    assert.equal(panel.title, '#3 判断')
    assert.doesNotMatch(panel.webview.html, /✓|HTTP 502/)
    await t.decide('1')
    assert.match(panel.webview.html, /<textarea[^>]*>1 を直す<\/textarea>/)
    assert.match(panel.webview.html, /class="result failed">[\s\S]*HTTP 502/)
  } finally {
    t.b.stop()
  }
})

test('1 つのタブ: 別のカードに替わると先頭から見せ、同じカードの描き直しでは位置が残る', async () => {
  const t = boardAndTask([['1', 'In review'], ['2', 'In review']])
  try {
    await t.ready()
    await t.decide('1')
    const [panel] = t.b.seen.panels
    const tab: { state?: any; y?: number } = {}
    const one = openPage(panel.webview.html, tab)
    one.window.scrollY = tab.y = 420
    one.fire('scroll')
    assert.equal(openPage(panel.webview.html, tab).window.scrollY, 420) // drawn again
    const kept = structuredClone(tab)
    await t.decide('2')
    const top = (y: number) => assert.ok(y <= 1, `at the top, not at ${y}`) // 1: so that the IDE does not move it
    top(openPage(panel.webview.html, tab).window.scrollY)
    top(openPage(panel.webview.html, tab).window.scrollY) // drawn again before the page of 1 was gone (y is still its)
    top(openPage(panel.webview.html, structuredClone(kept), 0).window.scrollY) // too short to scroll as its script ran
    // the line shown while a card is read for the first time, and the card after it
    const html = '<body data-card="2">\n<p class="notice">読んでいます</p>'
    const waiting = structuredClone(kept)
    top(openPage(html, waiting).window.scrollY)
    top(openPage(panel.webview.html, waiting).window.scrollY)
  } finally {
    t.b.stop()
  }
})

test('判断の画面: 操作より前に始めた task show が操作のあとに答えても、開き直したときに「読んだ」として出さず、読み直す', async () => {
  const task = heldTask()
  const b = start(async () => boardOf([['1', 'In review'], ['2', 'In review']]), NO_FILES, memento(), async (args, ms) =>
    args[0] === 'show' ? task.exec(args, ms) : { exitCode: 0, stdout: 'ok\n', stderr: '' })
  const old = () => ({ exitCode: 0, stderr: '', stdout: showOf('1', 'In review', '2026-11-03T00:00:00Z').replaceAll('挨拶を足した', '操作の前') })
  const open = (id: string) => b.seen.commands.get('taskHub.task.decide')!(id) as Promise<void>
  try {
    for (const i of [0, 1]) {
      await eventually(() => task.asked.length === i + 1)
      task.asked[i].answer(answered(task.asked[i].id))
    }
    await settle()
    void open('1')
    await eventually(() => task.asked.length === 3 && READING.test(b.seen.panels[0]?.webview.html ?? ''))
    b.seen.answers.push('差し戻しする')
    b.seen.panels[0].send({ type: 'act', action: 'sendBack', text: 'x' })
    await eventually(() => b.seen.panels[0].title === '#2 判断' && task.asked.length === 4)
    void open('1') // the read from before the action has not answered: another one begins
    await eventually(() => task.asked.length === 5)
    assert.equal(task.asked[4].id, '1')
    task.asked[2].answer(old())
    await settle()
    await settle()
    const page = b.seen.panels[0]
    assert.match(page.webview.html, READING)
    assert.doesNotMatch(page.webview.html, /操作の前/)
    void open('2')
    await settle()
    void open('1') // opened again after that answer: neither as read, nor as the copy
    await eventually(() => page.title === '#1 判断' && READING.test(page.webview.html))
    assert.doesNotMatch(page.webview.html, /操作の前/)
    task.asked[4].answer(answered('1', 'Ready'))
    await eventually(() => /<span class="status">Ready</.test(page.webview.html) && /に読んだ</.test(page.webview.html), 'what it is after the action')
  } finally {
    b.stop()
  }
})

test('判断の画面: 失敗した操作より前に始めた読みの答えも使わず、開いているカードを読み直す', async () => {
  const task = heldTask()
  const b = start(async () => boardOf([['1', 'In review']]), NO_FILES, memento(), async (args, ms) =>
    args[0] === 'show' ? task.exec(args, ms) : { exitCode: 1, stdout: 'error: stopped after it commented\n', stderr: '' })
  try {
    await eventually(() => task.asked.length === 1)
    task.asked[0].answer(answered('1'))
    await settle()
    void b.seen.commands.get('taskHub.task.decide')!('1')
    await eventually(() => task.asked.length === 2 && READING.test(b.seen.panels[0]?.webview.html ?? ''))
    const [panel] = b.seen.panels
    panel.send({ type: 'act', action: 'note', text: 'x' })
    await eventually(() => panel.posted.at(-1)?.kind === 'failed')
    assert.equal(task.asked.length, 2)
    task.asked[1].answer(answered('1'))
    await eventually(() => task.asked.length === 3, 'read again')
    assert.match(panel.webview.html, READING)
    task.asked[2].answer(answered('1'))
    await eventually(() => /に読んだ</.test(panel.webview.html))
    assert.match(panel.webview.html, /class="result failed"/)
  } finally {
    b.stop()
  }
})

// ---------- keys ----------

const FULL = REPORT.replace('## Please review', '### Details\n\n細かいこと\n\n## Please review')
  .replace('- 二つ目\n', '- 二つ目\n- three\n- Learning route:\n  - Question: どこ?\n')
// What `task show --json --files` says of a PR.
const PR_FILES = { pr: 'https://github.com/jyoka/task-hub/pull/36', additions: 120, deletions: 40, changed: 3, truncated: false, error: '',
  files: [{ path: 'bin/task_hub.py', additions: 100, deletions: 30 }, { path: 'docs/使い方.md', additions: 20, deletions: 0 },
    { path: 'old.txt', additions: 0, deletions: 10 }] }
// `task show` of a card whose report has every part, and whose PR could be read, so that every key has something to do.
const fullOf = (id: string, status: string, over: any = {}): string => {
  const s = JSON.parse(showOf(id, status, '2026-11-03T00:00:00Z'))
  return JSON.stringify({ ...s, pr_files: PR_FILES, report: FULL, comments: [s.comments[0], { ...s.comments[1], body: FULL }], ...over })
}
const label = (key: string): string => key === ' ' ? 'Space' : key
const tagsOff = (html: string): string => unesc(html.replace(/<[^>]*>/g, ''))
// The page of one card, opened in the extension. `on()` runs the script on what the tab shows now; `tell` hands what it posted
// to the extension.
const keyed = async (status: string, over: any = {}, others: Array<[string, string]> = []) => {
  const task = fakeTask(id => id === '1' ? fullOf('1', status, over) : showOf(id, 'In review', '2026-11-03T00:00:00Z'))
  const b = start(async () => boardOf([['1', status], ...others]), NO_FILES, memento(), task.exec)
  await b.refresh()
  await b.seen.commands.get('taskHub.task.decide')!('1')
  const [panel] = b.seen.panels
  await eventually(() => /に読んだ</.test(panel.webview.html))
  await settle()
  return { b, task, panel, tab: {} as { state?: any },
    acts: () => task.calls.filter(c => c.args[0] !== 'show'),
    on(tab: { state?: any } = {}) { return openPage(panel.webview.html, tab) },
    tell(page: ReturnType<typeof openPage>) { for (const m of page.posted.splice(0)) panel.send(m) } }
}

test('キー: 表の全部の操作が、画面の知らせか画面の中の動きになる', async () => {
  const done = new Set<string>()
  for (const status of ['In review', 'Backlog']) {
    const k = await keyed(status)
    try {
      for (const { key, do: what, arg } of k.on().keys) {
        const page = k.on()
        page.posted.length = 0
        if (key === 'N') page.press('n')
        if (key === 'k' || key === 'g') page.window.scrollY = 300
        page.box.value = '文'
        const y = page.window.scrollY
        assert.equal(page.press(key), true, `${key} is taken`)
        const said = page.posted.map(({ card, ...m }) => (assert.equal(card, '1'), m))
        if (what === 'act') assert.deepEqual(said, [{ type: 'act', action: arg, text: '文', ask: true }])
        else if (what === 'command') assert.deepEqual(said, [{ type: 'command', name: arg }])
        else if (what === 'tick') {
          assert.deepEqual(said, [{ type: 'tick', item: 0, on: true }])
          page.press(key)
          assert.deepEqual({ ...page.posted.at(-1) }, { card: '1', type: 'tick', item: 0, on: false })
        } else {
          assert.deepEqual(said, [], key) // in the page only
          if (what === 'fold') {
            const fold = page.folds.find(f => f.dataset.fold === arg)!
            assert.equal(fold.open, true, key)
            assert.equal(page.seen.at(-1), fold)
            page.press(key)
            assert.equal(fold.open, false, key)
          } else if (what === 'box') assert.equal(page.document.activeElement, page.box)
          else if (what === 'item') {
            assert.deepEqual(page.items.map(i => i.li.at), key === 'n' ? [false, true, false] : [true, false, false], key)
          } else if (what === 'scroll') {
            const to = page.window.scrollY
            assert.ok(({ j: to === y + 40, k: to === y - 40, ' ': to > y + 400 && to < y + 600, g: to === 0, G: to === 5000 } as any)[key], `${key}: ${y} to ${to}`)
          } else if (what === 'keys') assert.equal(page.list.open, true)
          else assert.fail(`${key}: nothing here knows \`${what}\``)
        }
        done.add(JSON.stringify([key, what, arg ?? '']))
      }
    } finally {
      k.b.stop()
    }
  }
  const table = (pages as any).KEYS.flatMap((r: any) => r.keys.map((k: any) => JSON.stringify([k.key, k.do, k.arg ?? ''])))
  assert.deepEqual([...done].sort(), table.sort(), 'every key of the table was pressed')
  assert.deepEqual([...new Set(table.map((t: string) => JSON.parse(t)[0]))].sort(), // the design's table
    ['a', 's', 'm', 'e', 'n', 'N', 'x', 'f', 'd', 'L', 'c', 'i', 'l', 'b', 'r', 'j', 'k', ' ', 'g', 'G', '?'].sort())
})

test('キー: ? の一覧と下の 1 行は、同じ表の、そのカードで使える行から作る。使えない操作のキーは何もしない', async () => {
  const all = (pages as any).KEYS as Array<{ keys: Array<{ key: string }>; does: string; short?: string }>
  const none = { report: '', reported: '', comments: [] }
  for (const [status, over, without] of [
    ['In review', {}, []], ['In review', { pr_files: undefined }, ['f']], ['In review', { pr_files: { ...PR_FILES, files: [], error: 'x' } }, ['f']],
    ['wait for merge', {}, ['a']], ['Backlog', { ...none }, ['s', 'n', 'N', 'x', 'd', 'L', 'c']],
    ['Ready', {}, ['a', 's', 'n', 'N', 'x', 'd', 'L']], ['In progress', { ...none }, ['a', 's', 'n', 'N', 'x', 'd', 'L', 'c']],
  ] as Array<[string, any, string[]]>) {
    const k = await keyed(status, over)
    try {
      const page = k.on()
      const html = k.panel.webview.html
      const rows = all.filter(r => !r.keys.every(x => without.includes(x.key)))
      const keysOf = (r: (typeof all)[number]) => [...new Set(r.keys.map(x => label(x.key)))]
      assert.deepEqual([...html.match(/<dialog id="keys"[\s\S]*?<\/dialog>/)![0].matchAll(/<tr><td>(.*?)<\/td><td>(.*?)<\/td><\/tr>/g)]
        .map(m => [[...m[1].matchAll(/<kbd>(.*?)<\/kbd>/g)].map(x => unesc(x[1])), unesc(m[2])]), rows.map(r => [keysOf(r), r.does]), status)
      assert.equal(tagsOff(html.match(/<p class="hint">(.*?)<\/p>/)![1]),
        rows.filter(r => r.short).map(r => `${keysOf(r).join('/')} ${r.short}`).join(' · '), status)
      assert.deepEqual([...new Set(page.keys.map(x => x.key))], [...new Set(rows.flatMap(r => r.keys.map(x => x.key)))])
      page.posted.length = 0
      for (const key of [...without, 'z', 'q', 'A', 'Enter']) assert.equal(page.press(key), false, `${status}: ${key}`)
      assert.deepEqual(page.posted, [], status)
    } finally {
      k.b.stop()
    }
  }
})

test('キー: コメント欄の中、修飾キーつき、変換中は効かない。Esc で欄から出て、文は残る', async () => {
  const k = await keyed('In review')
  try {
    const tab: { state?: any } = {}
    const page = k.on(tab)
    page.posted.length = 0
    const keys = [...new Set(page.keys.map(x => x.key))]
    const same = (why: string) => {
      assert.deepEqual([page.posted.filter(m => m.type !== 'draft'), page.window.scrollY, page.list.open, page.folds.some(f => f.open),
        page.items.map(i => i.li.at)], [[], 0, false, false, [true, false, false]], why)
    }
    for (const how of [{ ctrlKey: true }, { altKey: true }, { metaKey: true }, { isComposing: true }]) {
      for (const key of keys) assert.equal(page.press(key, how), false, `${key} ${JSON.stringify(how)}`)
      same(JSON.stringify(how))
    }
    assert.equal(page.press(' ', { shiftKey: true }), false) // the browser's own: a page up
    assert.equal(page.press(' ', { on: 'button' }), false) // presses the button the focus is on
    for (const key of ['a', 's', 'm', 'x', 'r', '?', 'd']) page.press(key, { repeat: true }) // held down
    same('held, or on a button')
    page.press('e')
    page.type('書きかけ')
    for (const key of keys) assert.equal(page.press(key), false, `${key} in the box`)
    same('in the box')
    assert.equal(page.press('Escape', { isComposing: true }), false) // ends the composition, not the writing
    assert.equal(page.document.activeElement, page.box)
    assert.equal(tab.state.typing, true)
    page.press('Escape')
    assert.equal(page.document.activeElement, null)
    assert.equal(page.box.value, '書きかけ')
    assert.equal(k.on(tab).document.activeElement, null) // drawn again: the next key is not typed into the box
    page.press('j')
    assert.equal(page.window.scrollY, 40)
  } finally {
    k.b.stop()
  }
})

test('キー: ? の一覧が開いている間は、Esc と ? のほかは効かない', async () => {
  const k = await keyed('In review')
  try {
    for (const close of ['Escape', '?']) {
      const tab: { state?: any } = {}
      const page = k.on(tab)
      page.posted.length = 0
      page.press('?')
      assert.equal(page.list.open, true)
      for (const { key } of page.keys) if (key !== '?') assert.equal(page.press(key), false, key)
      assert.deepEqual([page.posted, page.window.scrollY, page.document.activeElement, page.folds.some(f => f.open)], [[], 0, null, false])
      assert.equal(k.on(tab).list.open, true) // drawn again under the reader: still open
      page.press(close)
      assert.equal(page.list.open, false, close)
      assert.equal(k.on(tab).list.open, false)
      page.press('r')
      assert.equal(page.posted.length, 1)
    }
  } finally {
    k.b.stop()
  }
})

test('キー: 今の項目は端で止まり、描き直しても残り、新しいレポートでは最初に戻る。箱を押すと今の項目になる', async () => {
  const k = await keyed('In review')
  try {
    const at = (p: ReturnType<typeof openPage>) => p.items.findIndex(i => i.li.at)
    const page = k.on(k.tab)
    assert.equal(at(page), 0)
    page.press('N')
    assert.equal(at(page), 0)
    for (const _ of [1, 2, 3, 4]) page.press('n')
    assert.equal(at(page), 2)
    assert.equal(page.seen.at(-1), page.items[2].li)
    assert.equal(at(k.on(structuredClone(k.tab))), 2)
    const newer = k.panel.webview.html.replace(/data-reported="[^"]*"/, 'data-reported="2026-12-01T00:00:00Z"')
    assert.equal(at(openPage(newer, structuredClone(k.tab))), 0)
    page.items[1].click()
    assert.equal(at(page), 1)
    page.press('x')
    k.tell(page)
    await settle()
    assert.deepEqual(k.b.globalState.writes.at(-1), ['taskHub.ticks', { 1: { reported: '2026-11-03T00:00:00Z', ticked: [] } }])
  } finally {
    k.b.stop()
  }
})

test('キー: a、s、m は確かめたあとだけ task を動かす。メモのボタンは確かめない', async () => {
  const text = '大文字に。\n2 行目'
  for (const [status, key, yes, args, question] of [
    ['In review', 'a', '承認する', ['merge', '1'], 'を承認しますか?'],
    ['Backlog', 'a', '始める', ['start', '1'], 'を始めますか?'],
    ['In review', 's', '差し戻しする', ['send-back', '1', '-'], 'を差し戻ししますか?'],
    ['Ready', 'm', 'メモを残す', ['comment', '1', '-'], 'にメモを残しますか?'],
  ] as Array<[string, string, string, string[], string]>) {
    const k = await keyed(status, {}, [['2', 'In review']])
    try {
      const page = k.on()
      page.type(text)
      page.press('Escape')
      const send = () => { page.press(key); k.tell(page) }
      k.b.seen.answers.push(undefined) // Esc in the modal
      send()
      await eventually(() => k.panel.posted.at(-1)?.kind === 'notrun', `${key}: stopped`)
      const { text: asked, detail, choices } = k.b.seen.asked[0]
      assert.equal(asked, `#1 Test kiro automation workflow ${question}`)
      assert.deepEqual(choices, [yes])
      assert.equal(detail.includes(text), key !== 'a')
      assert.deepEqual(k.acts(), [], `${key}: not run`)
      k.b.seen.answers.push(yes)
      send()
      await eventually(() => k.acts().length === 1, `${key}: run`)
      assert.deepEqual(k.acts()[0], { args, ms: 300_000, ...(key === 'a' ? {} : { stdin: text }) })
      assert.equal(k.b.seen.asked.length, 2)
    } finally {
      k.b.stop()
    }
  }
  const k = await keyed('Ready')
  try {
    k.panel.send({ type: 'act', action: 'note', text }) // the button
    await eventually(() => k.panel.posted.at(-1)?.kind === 'done')
    assert.equal(k.acts().length, 1)
    assert.deepEqual(k.b.seen.asked, [])
    // the key, with nothing written: neither asked nor run
    const page = k.on()
    page.box.value = ''
    page.press('m')
    k.tell(page)
    await eventually(() => k.panel.posted.at(-1)?.text === 'メモ: コメント欄が空です')
    assert.deepEqual([k.b.seen.asked, k.acts().length], [[], 1])
  } finally {
    k.b.stop()
  }
})

test('キー: 操作が動いている間、a、s、m は何もしない', async () => {
  const k = await keyed('In review')
  try {
    let finish = (_: unknown) => {}
    k.task.acted = new Promise(resolve => { finish = resolve })
    const page = k.on()
    k.panel.send({ type: 'act', action: 'note', text: 'x' })
    await eventually(() => k.panel.posted.at(-1)?.kind === 'busy')
    page.fire('message', { data: k.panel.posted.at(-1) })
    page.posted.length = 0
    for (const key of ['a', 's', 'm']) page.press(key)
    assert.deepEqual(page.posted, [])
    finish({ exitCode: 1, stdout: 'error: x\n', stderr: '' })
    await eventually(() => k.panel.posted.at(-1)?.kind === 'failed')
    page.fire('message', { data: k.panel.posted.at(-1) })
    page.press('a')
    assert.equal(page.posted.length, 1)
  } finally {
    k.b.stop()
  }
})

test('キー: i と l はタブを開き、b は PR(なければ Issue)をブラウザで開き、r は読み直す', async () => {
  for (const [over, url] of [[{}, 'https://github.com/jyoka/task-hub/pull/36'],
    [{ task: JSON.parse(showOf('1', 'Ready', '', '')).task, report: '', reported: '' }, 'https://github.com/jyoka/tasks/issues/1']] as Array<[any, string]>) {
    const k = await keyed('Ready', over)
    try {
      const page = k.on()
      const shows = k.task.calls.length
      for (const key of ['i', 'l', 'b', 'r']) page.press(key)
      k.tell(page)
      await eventually(() => k.task.calls.length === shows + 1, 'read again')
      assert.deepEqual(k.b.seen.executed.filter(e => e[0].startsWith('taskHub.task.')), [['taskHub.task.goal', '1'], ['taskHub.task.log', '1']])
      assert.deepEqual(k.b.seen.opened, [url])
    } finally {
      k.b.stop()
    }
  }
})

// ---------- the PR's size and its changed files ----------

const sizeOf = (html: string): string | undefined => html.match(/<p class="size">(.*?)<\/p>/)?.[1]
const filesOf = (html: string): string | undefined => html.match(/<details data-fold="files".*?<\/details>/s)?.[0]

test('PR の大きさ: 見出しの下に 1 行と、畳んだファイルの一覧を出す。f で開いて畳み、描き直しても開いたまま', async () => {
  for (const status of ['In review', 'Backlog', 'In progress']) {
    const k = await keyed(status)
    try {
      const html = k.panel.webview.html
      assert.equal(tagsOff(sizeOf(html)!), '3 files, +120 \u221240', status)
      assert.ok(html.indexOf('</h1>') < html.indexOf('<p class="size">') && html.indexOf('<p class="size">') < html.indexOf('<main>'))
      assert.doesNotMatch(filesOf(html)!, /<details[^>]* open/)
      assert.match(filesOf(html)!, /<summary>変えたファイル 3 個<\/summary>/)
      assert.deepEqual([...filesOf(html)!.matchAll(/<li>(.*?)<\/li>/g)].map(m => tagsOff(m[1])),
        ['+100 \u221230 bin/task_hub.py', '+20 \u22120 docs/使い方.md', '+0 \u221210 old.txt'])
      assert.doesNotMatch(html, /最初の|読めませんでした/)
      const tab: { state?: any } = {}
      const page = k.on(tab)
      const fold = () => page.folds.find(f => f.dataset.fold === 'files')!
      assert.equal(fold().open, false)
      page.press('f')
      assert.equal(fold().open, true)
      page.fire('toggle') // as the browser tells it
      assert.equal(k.on(tab).folds.find(f => f.dataset.fold === 'files')!.open, true)
      page.press('f')
      assert.equal(fold().open, false)
    } finally {
      k.b.stop()
    }
  }
})

test('PR の大きさ: 1 つ、0 個のとき。pr_files がない、読めない形のときは何も出さない', async () => {
  for (const [files, line, listed] of [
    [{ ...PR_FILES, changed: 1, additions: 2, deletions: 0, files: [{ path: 'a', additions: 2, deletions: 0 }] }, '1 file, +2 \u22120', true],
    [{ ...PR_FILES, changed: 0, additions: 0, deletions: 0, files: [] }, '0 files, +0 \u22120', false],
    [undefined, undefined, false], [null, undefined, false], [{ additions: '1' }, undefined, false],
  ] as Array<[unknown, string | undefined, boolean]>) {
    const k = await keyed('In review', { pr_files: files })
    try {
      const html = k.panel.webview.html
      const size = sizeOf(html)
      assert.equal(size === undefined ? size : tagsOff(size), line)
      assert.equal(filesOf(html) !== undefined, listed)
      assert.match(html, /挨拶を足した/)
      assert.doesNotMatch(html, /PR の大きさ/)
    } finally {
      k.b.stop()
    }
  }
})

test('PR の大きさ: 読めなかったときは理由の 1 行だけを出し、レポートとボタンは残る', async () => {
  const k = await keyed('In review', { pr_files: { pr: PR_FILES.pr, additions: 0, deletions: 0, changed: 0, files: [], truncated: false,
    error: 'gh pr view timed out after 10s <b>' } })
  try {
    const html = k.panel.webview.html
    assert.match(html, /<p class="size failed">PR の大きさを読めませんでした: gh pr view timed out after 10s &lt;b&gt;<\/p>/)
    assert.equal(sizeOf(html), undefined) // no "0 files"
    assert.equal(filesOf(html), undefined)
    assert.match(html, /挨拶を足した/)
    assert.deepEqual(buttonsOf(html), ['approve', 'sendBack', 'note'])
  } finally {
    k.b.stop()
  }
})

test('PR の大きさ: 一覧が全部ではないとき、そう 1 行で出す', async () => {
  const files = Array.from({ length: 100 }, (_, n) => ({ path: `f${n}.py`, additions: 1, deletions: 0 }))
  const k = await keyed('In review', { pr_files: { ...PR_FILES, changed: 250, files, truncated: true } })
  try {
    const html = k.panel.webview.html
    assert.match(html, /<p class="cut">一覧は、変えたファイル 250 個のうち最初の 100 個だけです<\/p>/)
    assert.equal(tagsOff(sizeOf(html)!), '250 files, +120 \u221240')
    assert.equal(filesOf(html)!.match(/<li>/g)!.length, 100)
  } finally {
    k.b.stop()
  }
})

test('PR の大きさ: ファイルの名前は、HTML としても Markdown としても解釈されない', async () => {
  const path = '<img src=x onerror=alert(1)>/</details><script>bad()</script> "q" & **b**.md'
  const k = await keyed('In review', { pr_files: { ...PR_FILES, changed: 1, files: [{ path, additions: 1, deletions: 2 }] } })
  try {
    const html = k.panel.webview.html
    const row = filesOf(html)!.match(/<li>(.*?)<\/li>/)![1]
    assert.equal(tagsOff(row), `+1 \u22122 ${path}`)
    assert.doesNotMatch(html, /<img|bad\(\)<\/script>/)
    assert.equal(html.match(/<script/g)!.length, 1)
  } finally {
    k.b.stop()
  }
})

test('PR の大きさ: 古い task が --files を知らなければ、付けずに読み直し、行を出さず、ほかは描く', async () => {
  const calls: string[][] = []
  const old: Exec = async args => {
    calls.push(args)
    return args.includes('--files')
      ? { exitCode: 2, stdout: 'error: unknown flag --files for `show`\nhelp: usage: task show <id> [--full | --digest | --json]\n', stderr: '' }
      : answered(args[1])
  }
  const b = start(async () => boardOf([['75', 'In review']]), NO_FILES, memento(), old)
  const both = [['show', '75', '--json', '--files'], ['show', '75', '--json']]
  try {
    await b.refresh()
    await eventually(() => calls.length === 2, 'read ahead')
    assert.deepEqual(calls.splice(0), both)
    await b.seen.commands.get('taskHub.task.decide')!('75')
    const [panel] = b.seen.panels
    assert.deepEqual(calls.splice(0), both)
    assert.match(panel.webview.html, /挨拶を足した/)
    assert.deepEqual(buttonsOf(panel.webview.html), ['approve', 'sendBack', 'note'])
    assert.doesNotMatch(panel.webview.html, /class="size|data-fold="files"|読めませんでした|読み直せませんでした|unknown flag/)
    panel.send({ type: 'command', name: 'reload' })
    await eventually(() => calls.length === 2, 'read again')
    assert.deepEqual(calls, both)
  } finally {
    b.stop()
  }
})

test('PR の大きさ: ほかの失敗では、--files なしで読み直さない', async () => {
  const calls: string[][] = []
  const b = start(async () => boardOf([['75', 'Ready']]), NO_FILES, memento(), async args => {
    calls.push(args)
    return { exitCode: 1, stdout: 'error: HTTP 502\n', stderr: '' }
  })
  try {
    await b.refresh()
    await b.seen.commands.get('taskHub.task.decide')!('75')
    assert.deepEqual(calls, [['show', '75', '--json', '--files']])
    assert.match(b.seen.panels[0].webview.html, /読めませんでした: HTTP 502/)
  } finally {
    b.stop()
  }
})

test('判断の画面: 操作が失敗したとき、タブが見えていなければ通知も 1 つ出す。見えていれば出さない。どちらでも出力と文は画面に残る', async () => {
  for (const visible of [false, true]) {
    const t = boardAndTask([['1', 'In review'], ['2', 'In review']])
    try {
      await t.ready()
      await t.decide('1')
      const [panel] = t.b.seen.panels
      t.task.acted = { exitCode: 1, stdout: 'error: HTTP 502: Bad Gateway\nhelp: try again\n', stderr: '' }
      t.b.seen.answers.push('差し戻しする')
      panel.visible = visible
      panel.send({ type: 'act', action: 'sendBack', text: '大文字に' })
      await eventually(() => panel.posted.at(-1)?.kind === 'failed')
      await settle()
      assert.deepEqual(t.b.seen.warnings, visible ? [] : ['#1 差し戻し: 失敗。error: HTTP 502: Bad Gateway'])
      assert.match(panel.posted.at(-1).text, /error: HTTP 502: Bad Gateway\nhelp: try again/)
      assert.equal(panel.posted.at(-1).clear, false)
      await t.decide('1') // looked at again
      assert.match(panel.webview.html, /class="result failed">[\s\S]*HTTP 502/)
      assert.match(panel.webview.html, /<textarea[^>]*>大文字に<\/textarea>/)
    } finally {
      t.b.stop()
    }
  }
})

test('拡張はファイルを書かない: 控えも、読むだけの fs の関数しか使わない', () => {
  for (const f of readdirSync(join(ROOT, 'src'))) {
    const text = readFileSync(join(ROOT, 'src', f), 'utf8')
    if (f === 'inspect.ts') continue // its copy of a git index, in a temporary folder
    assert.doesNotMatch(text, /writeFile|appendFile|createWriteStream|workspace\.fs|storageUri|globalStorageUri/, f)
  }
})
