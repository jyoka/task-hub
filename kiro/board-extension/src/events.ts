// The events under the board: what task-hub wrote to events.jsonl, newest first. The newest 50 of all the cards, or, from a
// card's right-click menu, all of that card's. It reads no file and starts nothing: extension.ts hands it the text it reads
// for the board each time (when the file changes, and every minute, which also moves the ages on).
import * as vscode from 'vscode'

import type { Card } from '../../../claude/task-board/types'
import { jsonLines, prLabel } from '../../../claude/task-board/hooks/panel.ts'
import { statusIcon } from './board.ts'
import { resolve } from './tabs.ts'

const VIEW = 'taskHub.events'
const ONLY = 'taskHub.events.only'
const ALL = 'taskHub.events.all'
// The context key that shows the button back to all the cards (package.json menus).
const FILTERED = 'taskHub.eventsFiltered'
const SHOWN = 50

// `n`: its place in the file, which only grows, so a row keeps its id when newer ones come.
type Event = { n: number; time: string; id: string; event: string; title: string; reason: string; decision: string; pr: string }

const str = (v: unknown): string => typeof v === 'string' ? v : ''
const oneLine = (s: string): string => s.replace(/\s+/g, ' ').trim()

// Newest first, as the file is appended to. A line that is not an event of a card is left out.
const readEvents = (text: string): Event[] => jsonLines(text)
  .filter(e => str(e.id) !== '' && str(e.event) !== '')
  .map((e, n) => ({ n, time: str(e.time), id: str(e.id), event: str(e.event), title: oneLine(str(e.title)),
    reason: str(e.reason).trim(), decision: str(e.decision).trim(), pr: str(e.pr) }))
  .reverse()

// "5分前"; days from 48 hours on, as the board's waiting time. A time that cannot be read shows as it is.
const age = (time: string, now: number): string => {
  const at = Date.parse(time)
  if (Number.isNaN(at)) return time
  const m = Math.floor((now - at) / 60_000)
  const h = Math.floor(m / 60)
  return m < 1 ? 'たった今' : h < 1 ? `${m}分前` : h < 48 ? `${h}時間前` : `${Math.floor(h / 24)}日前`
}
// The exact time, on this machine's clock.
const exact = (time: string): string => {
  const at = new Date(time)
  if (Number.isNaN(at.getTime())) return time
  const two = (n: number): string => String(n).padStart(2, '0')
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${at.toTimeString().slice(0, 8)}`
}

class EventsView implements vscode.TreeDataProvider<Event> {
  private readonly changed = new vscode.EventEmitter<void>()
  readonly onDidChangeTreeData = this.changed.event
  events: Event[] = []
  only = '' // a card's id: only its events. '' for all the cards

  // The limit is for all the cards: one card's events show however old they are.
  getChildren(node?: Event): Event[] {
    if (node) return []
    return this.only === '' ? this.events.slice(0, SHOWN) : this.events.filter(e => e.id === this.only)
  }

  getTreeItem(e: Event): vscode.TreeItem {
    const item = new vscode.TreeItem(`#${e.id} ${e.event}`)
    item.id = `event/${e.n}`
    // one card's events all have its title, so there it is only in the tooltip
    item.description = [age(e.time, Date.now()), this.only === '' ? e.title : '', oneLine(e.reason), oneLine(e.decision),
      e.pr && prLabel(e.pr)].filter(s => s !== '').join(' · ')
    item.tooltip = [`#${e.id} ${e.title}`.trim(), [e.event, exact(e.time)].filter(s => s !== '').join(' · '),
      e.reason, e.decision, e.pr].filter(s => s !== '').join('\n')
    const { icon, color } = statusIcon(e.event) ?? { icon: e.event === 'Done' ? 'check' : 'circle-small', color: undefined }
    item.iconPath = new vscode.ThemeIcon(icon, color ? new vscode.ThemeColor(color) : undefined)
    return item
  }

  draw(): void {
    this.changed.fire()
  }

  dispose(): void {
    this.changed.dispose()
  }
}

// Registers the view and its two commands. Returns what gives it the text of events.jsonl ('' when there is no file).
export const registerEvents = (context: vscode.ExtensionContext, cards: () => Card[]): ((text: string) => void) => {
  const provider = new EventsView()
  const view = vscode.window.createTreeView(VIEW, { treeDataProvider: provider })
  let last: string | undefined // nothing is said about an empty view before the first read

  const draw = (): void => {
    const { only } = provider
    view.description = only === '' ? '' : `#${only} だけ`
    view.message = last === undefined || provider.getChildren().length > 0 ? undefined
      : only === '' ? '出来事はまだありません。' : `#${only} の出来事は、このマシンにはまだありません。`
    provider.draw()
  }
  const filter = (only: string): void => {
    provider.only = only
    void vscode.commands.executeCommand('setContext', FILTERED, only !== '')
    draw()
  }

  context.subscriptions.push(provider, view,
    vscode.commands.registerCommand(ONLY, async (arg: unknown) => {
      const t = await resolve(arg, cards)
      if (!t) return
      filter(t.id)
      if (!view.visible) await vscode.commands.executeCommand(`${VIEW}.focus`) // folded: opens it
    }),
    vscode.commands.registerCommand(ALL, () => filter('')))
  filter('')
  return text => {
    if (text !== last) provider.events = readEvents(text)
    last = text
    draw()
  }
}
