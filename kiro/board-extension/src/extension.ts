// The task-hub board in Kiro IDE (or VS Code): a view in its own activity bar container, and a status bar entry.
// No LLM: it runs `task list` (read only) when task-hub's own files change, and every minute, and shows what it printed,
// with what those files (events.jsonl, metrics.jsonl) say about the cards. Above the list, the Claude Code mod's ship and its badges.
// Under the list, the events of events.jsonl (src/events.ts).
// The cards waiting on you are read ahead with `task show` (src/decide.ts), so their decision view opens at once.
// A card's Goal, Changes and Log open in read-only editor tabs (src/tabs.ts). A card's row opens the decision view
// (src/decide.ts), whose buttons run `task merge`, `task start`, `task send-back`, `task comment` and `task done` when you press them.
import * as vscode from 'vscode'
import { randomBytes } from 'node:crypto'
import { readFile, stat } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'

import type { Board, Details } from '../../../claude/task-board/types'
import type { Files, Node, Outcome } from './board.ts'
import { badge, detailsOf, statusBar, toBoard, tree } from './board.ts'
import { groups } from '../../../claude/task-board/hooks/panel.ts'
import { FRAMES, shipHtml, shipState, unlock } from './picture.ts'
import { registerTabs } from './tabs.ts'
import { registerEvents } from './events.ts'
import { DECIDE_COMMAND, registerDecide } from './decide.ts'
import type { Exec } from './decide.ts'
import { execTask } from './task.ts'

const VIEW = 'taskHub.board'
const REFRESH = 'taskHub.board.refresh'
const OPEN = 'taskHub.board.openPr'
const SHIP = 'taskHub.ship'
// Every minute too: the line about a stopped `task watch` changes with the time alone.
const EVERY_MS = 60_000
const WATCH_MS = 1_000
const TIMEOUT_MS = 60_000
// A few frames a second, as the mod's ship.
const FRAME_MS = 300
// What globalState keeps across windows: the ship hidden, and the ids of the badges unlocked (so each is told once).
const HIDDEN_KEY = 'taskHub.shipHidden'
const BADGES_KEY = 'taskHub.badges'

// `task list` starts nothing; bare `task` would start Ready cards. src/task.ts runs it (an absolute path, and task.cmd
// through cmd.exe on Windows).
export type Run = (fresh?: boolean) => Promise<Outcome | { reason: string }>

const runTask = (fresh: boolean): ReturnType<Run> => execTask(['list', ...(fresh ? ['--max-age', '0'] : [])], TIMEOUT_MS)

// Every other look shows the board any task-hub command read in the last 90 seconds (`task list` itself asks GitHub when
// task-hub has changed the board since); only the refresh button always asks GitHub (`--max-age 0`),
// and asks again without it when `bin/task` is older than the flag (it exits 2 on an unknown flag).
export const runTaskList: Run = async (fresh = false) => {
  const out = await runTask(fresh)
  return fresh && 'exitCode' in out && out.exitCode === 2 && out.stdout.includes('unknown flag --max-age')
    ? runTask(false) : out
}

export type Read = () => Promise<Files>

const stateDir = (): string => join(homedir(), '.local', 'state', 'task-hub')

// The same files the mod reads, with Node's fs. One that is missing or unreadable reads as empty: the cards still show.
const optional = (path: string): Promise<string> => readFile(path, 'utf8').catch(() => '')
export const readFiles: Read = async () => {
  const state = stateDir()
  const [events, metrics, ini] = await Promise.all([
    optional(join(state, 'events.jsonl')),
    optional(join(state, 'metrics.jsonl')),
    optional(join(homedir(), '.config', 'task-hub', 'config.ini')),
  ])
  return { events, metrics, ini }
}

// What changes when the board or a run does. runs/ is the folder: task-hub replaces the files in it, which changes its time.
const WATCHED = ['board-cache.json', 'board-cache.stale', 'events.jsonl', 'runs']

// Calls `changed` when the modification time of one of WATCHED is not what it was at the last look. It only stats them, and
// one that is missing or cannot be read counts as unchanged. Returns what stops it.
const watchFiles = (everyMs: number, changed: () => void): (() => void) => {
  const paths = WATCHED.map(name => join(stateDir(), name))
  const last: Array<number | undefined> = paths.map(() => undefined)
  let first = true
  let looking = false // a slow disk: the next look waits for this one
  let stopped = false
  const look = async (): Promise<void> => {
    if (looking) return
    looking = true
    const times = await Promise.all(paths.map(path => stat(path).then(s => s.mtimeMs, () => undefined)))
    looking = false
    let moved = false
    times.forEach((at, i) => {
      if (at === undefined || at === last[i]) return
      last[i] = at
      moved = true
    })
    if (moved && !first && !stopped) changed()
    first = false
  }
  void look()
  const timer = setInterval(() => void look(), everyMs)
  return () => {
    stopped = true
    clearInterval(timer)
  }
}

class BoardView implements vscode.TreeDataProvider<Node> {
  private readonly changed = new vscode.EventEmitter<void>()
  readonly onDidChangeTreeData = this.changed.event
  board: Board | null = null
  more: Details = {}

  show(board: Board | null, more: Details): void {
    this.board = board
    this.more = more
    this.changed.fire()
  }

  getTreeItem(node: Node): vscode.TreeItem {
    const item = new vscode.TreeItem(node.label, !node.children ? vscode.TreeItemCollapsibleState.None
      : node.open ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.Collapsed)
    item.id = node.id
    item.description = node.description
    item.tooltip = node.markdown !== undefined ? new vscode.MarkdownString(node.markdown) : node.tooltip || undefined
    if (node.icon !== '') {
      item.iconPath = new vscode.ThemeIcon(node.icon, node.color ? new vscode.ThemeColor(node.color) : undefined)
    }
    if (node.link) item.command = { command: OPEN, title: 'PR を開く', arguments: [node.link] }
    // a click, or Enter, on a card's row opens its decision view, whatever its column
    if (node.task) item.command = { command: DECIDE_COMMAND, title: '判断の画面を開く', arguments: [node.task] }
    // the Goal, Changes and Log actions (package.json menus), and Decide on a card waiting on you
    // Backlog also has Start and Cancel, Blocked Cancel (package.json menus)
    if (node.task) {
      item.contextValue = node.col === 'Backlog' ? 'taskHub.card.backlog' : node.col === 'Blocked' ? 'taskHub.card.decide.blocked'
        : node.decide ? 'taskHub.card.decide' : 'taskHub.card'
    }
    return item
  }

  getChildren(node?: Node): Node[] {
    return node ? node.children ?? [] : tree(this.board, this.more)
  }

  dispose(): void {
    this.changed.dispose()
  }
}

const strings = (v: unknown): string[] => Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []

// The ship: a Webview whose bundled script (media/ship.js) paints what shipState() gives it, posted by the extension
// frame by frame. While the view is not visible nothing is drawn or posted; when it shows again, it gets the latest.
class ShipView implements vscode.WebviewViewProvider {
  private readonly context: vscode.ExtensionContext
  private view: vscode.WebviewView | undefined
  private board: Board | null = null
  private columns = 0 // the script tells how wide the view is before anything is drawn
  private frame = 0

  constructor(context: vscode.ExtensionContext) {
    this.context = context
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view
    const media = vscode.Uri.joinPath(this.context.extensionUri, 'media')
    const uri = (file: string): string => view.webview.asWebviewUri(vscode.Uri.joinPath(media, file)).toString()
    view.webview.options = { enableScripts: true, localResourceRoots: [media] }
    view.webview.html = shipHtml(view.webview.cspSource, randomBytes(16).toString('hex'), uri('ship.js'), uri('ship.css'))
    const subs = [
      view.webview.onDidReceiveMessage((m: unknown) => this.receive(m)),
      view.onDidChangeVisibility(() => this.post()),
    ]
    view.onDidDispose(() => {
      for (const d of subs) d.dispose()
      if (this.view === view) this.view = undefined
    })
  }

  // From the script: {type: 'size', columns} when it loads and when the view is resized, {type: 'toggle'} on the button.
  private receive(m: unknown): void {
    if (typeof m !== 'object' || m === null) return
    const { type, columns } = m as { type?: unknown; columns?: unknown }
    if (type === 'size' && typeof columns === 'number') {
      this.columns = columns
      this.post()
    } else if (type === 'toggle') {
      void this.toggle()
    }
  }

  get hidden(): boolean {
    return this.context.globalState.get(HIDDEN_KEY) === true
  }

  async toggle(): Promise<void> {
    try { await this.context.globalState.update(HIDDEN_KEY, !this.hidden) } catch { return }
    this.post()
  }

  show(board: Board | null): void {
    this.board = board
    this.post()
  }

  private post(): void {
    if (!this.view?.visible || this.columns === 0) return
    const state = shipState(this.board, this.columns, this.frame, this.hidden,
      strings(this.context.globalState.get(BADGES_KEY)))
    this.view.webview.postMessage(state).then(undefined, () => {})
  }

  // The next frame, only when there is a ship to see.
  tick(): void {
    if (!this.view?.visible || this.columns === 0 || this.hidden || !this.board || this.board.error !== '') return
    this.frame = (this.frame + 1) % FRAMES
    this.post()
  }
}

// `run`, `read` and `exec` are replaced in tests; Kiro calls activate(context) and gets the real `task list`, files
// and `task` (the decision view's `task show`, `merge`, `send-back` and `comment`). `watchMs` is shorter in tests.
export function activate(context: vscode.ExtensionContext, run: Run = runTaskList, read: Read = readFiles,
  exec: Exec = execTask, watchMs = WATCH_MS): void {
  const provider = new BoardView()
  const view = vscode.window.createTreeView(VIEW, { treeDataProvider: provider })
  const ship = new ShipView(context)
  const bar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100)
  bar.command = `${VIEW}.focus`

  // The status bar entry is always shown (bar.show() below); its text names Blocked as 止まりN whenever the counts
  // line has Blocked=N with N > 0 (summary() in parse.ts).
  const show = (board: Board | null, more: Details = {}): void => {
    provider.show(board, more)
    ship.show(board)
    view.description = board ? `${board.checkedAt} 時点` : ''
    view.badge = badge(board)
    const s = statusBar(board)
    bar.text = s.text
    bar.tooltip = s.tooltip
    bar.backgroundColor = s.warning ? new vscode.ThemeColor('statusBarItem.warningBackground') : undefined
  }

  // Achievements, as the mod judges them (metrics.jsonl alone): the new ones are kept in globalState first, then told
  // once. Runs are one at a time (below), so two never tell the same badge. A badge that cannot be kept is not told.
  const judge = async (metrics: string): Promise<void> => {
    const { all, message } = unlock(metrics, strings(context.globalState.get(BADGES_KEY)))
    if (!message) return
    try { await context.globalState.update(BADGES_KEY, all) } catch { return }
    void vscode.window.showInformationMessage(message)
  }

  // One run at a time. What comes during a run is one more run after it, however often: the files changed (`again`), or
  // the refresh button was pressed (`pressed`: that one asks GitHub, which reads what the files say too).
  let running: Promise<void> | undefined
  let again = false
  let pressed = false
  let closed = false
  const refresh = (fresh = false): Promise<void> => running ??= Promise.resolve()
    .then(() => run(fresh))
    .catch((err: unknown) => ({ reason: String(err) }))
    .then(async next => {
      const now = Date.now()
      const board = toBoard(next, new Date(now).toTimeString().slice(0, 5))
      const files = await Promise.resolve().then(read).catch(() => ({ events: '', metrics: '', ini: '' }))
      showEvents(files.events)
      let more: Details = {}
      try { more = detailsOf(board, files, now) } catch { /* the cards show without the details */ }
      await judge(files.metrics).catch(() => {})
      show(board, more)
      if (board.error === '' && !closed) boardRead()
    })
    .finally(() => {
      running = undefined
      if (closed || !(again || pressed)) return
      const button = pressed
      again = pressed = false
      void refresh(button)
    })
  const changed = (): void => {
    if (running) again = true
    else void refresh()
  }
  // After an action: done when a read that began after it is. Whether the board could be read.
  const refreshAfter = async (): Promise<boolean> => {
    if (running) {
      again = true
      await running
      await running // the one after it, started as the first ended
    } else await refresh()
    return provider.board?.error === ''
  }
  // The refresh button: always a read of GitHub that starts after the press, and done when that read is.
  const press = async (): Promise<void> => {
    if (!running) return refresh(true)
    pressed = true
    await running
    await running // the one after it, started as the first ended
  }

  show(null)
  bar.show()
  const unwatch = watchFiles(watchMs, changed)
  const timer = setInterval(() => void refresh(), EVERY_MS)
  const frames = setInterval(() => ship.tick(), FRAME_MS)
  context.subscriptions.push(provider, view, bar, vscode.commands.registerCommand(REFRESH, press),
    vscode.commands.registerCommand(OPEN, (url: string) => vscode.env.openExternal(vscode.Uri.parse(url))),
    vscode.window.registerWebviewViewProvider(SHIP, ship),
    { dispose: () => { closed = true; unwatch(); clearInterval(timer); clearInterval(frames) } })
  registerTabs(context, () => provider.board?.cards ?? [])
  const showEvents = registerEvents(context, () => provider.board?.cards ?? [])
  const boardRead = registerDecide(context, () => groups(provider.board?.cards ?? [], provider.more).flatMap(g => g.cards), refreshAfter,
    async () => (await read()).events, exec)
  void refresh()
}

export function deactivate(): void {}
