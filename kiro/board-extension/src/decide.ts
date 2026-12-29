// The decision view: one editor tab (a Webview) that shows one card at a time, in the order task-gpui shows it, with the
// Please review ticks kept on this machine, a comment box, and the actions of the card's column. It reads the card with
// `task show <id> --json --files` and acts with `task merge`, `task start`, `task send-back`, `task comment` and `task done`: all the
// logic stays in bin/task, this only runs it and shows what it printed. After an action that worked it goes on to the next
// card that waits on you. src/report.ts splits the report; src/page.ts writes the page.
// What a card's `task show` said last is kept in memory (never in a file) and shown at once while it is read again; the
// cards waiting on you are read ahead, one at a time.
import * as vscode from 'vscode'
import { randomBytes } from 'node:crypto'

import type { Card } from '../../../claude/task-board/types'
import type { Action, Report, Shown } from './report.ts'
import type { Assets, Flash, Result } from './page.ts'
import type { Ran } from './task.ts'
import {
  ACTIONS, LABELS, applies, argsOf, asTicks, buttonLabel, commandLine, confirms, decidable, nextCard, opensDecision,
  parseReport, parseShow, prIn, prStays, question, startNote, takesText, tickedOf, withTick, yesOf,
} from './report.ts'
import { browserUrl, esc, leftText, markdownOf, notice, page } from './page.ts'
import { execTask } from './task.ts'

export type Exec = (args: string[], timeoutMs: number, stdin?: string) => Promise<Ran>

export const DECIDE_COMMAND = 'taskHub.task.decide'
export const START_COMMAND = 'taskHub.task.start'
export const CANCEL_COMMAND = 'taskHub.task.cancel'
const VIEW_TYPE = 'taskHub.decide'
const TICKS_KEY = 'taskHub.ticks'
const SHOW_MS = 60_000
// The longest an action may take (a send-back syncs the board and starts the run) before it is stopped and told.
export const ACTION_MS = 300_000
// How long the last card's result stays over the next card.
const FLASH_MS = 8_000

const KIND_LABEL: Record<Result['kind'], string> = { done: '済み', failed: '失敗', notrun: '動かしていません', busy: '実行中' }

// `n` numbers the reads in the order they began.
type Copy = { shown: Shown; report: Report; at: Date; n: number }
type Failed = { reason: string; n: number }
// A card the view has shown, kept while the window is open: its comment box's text and a failed action's output are there
// when it comes back. `shown` and `report` are what its page shows. `loads` and `draws` count, so that only the latest of
// each goes on.
type Open = {
  id: string; shown?: Shown; report?: Report; draft: string; sent: number; busy: boolean; result?: Result
  reading: boolean; trouble: string; loads: number; draws: number
}
// The one tab, and the card in it.
type Tab = { id: string; panel: vscode.WebviewPanel; nonce: string; flash?: { text: string; until: number }; left?: string }

const validId = (id: string): boolean => /^\d{1,9}$/.test(id)
// The time, with the day when it is not today's: a window may stay open for days.
const clock = (at: Date): string => (at.toDateString() === new Date().toDateString() ? '' : `${at.getMonth() + 1}/${at.getDate()} `) +
  at.toTimeString().slice(0, 5)
const output = (r: Ran): string => 'reason' in r ? r.reason : `${r.stdout}${r.stderr}`.trim()

// Registers the command taskHub.task.decide. `cards` gives the board's cards as last read, in the view's order; `refresh` reads the board
// again (`task list`, which asks GitHub after a board change; never --max-age 0, the refresh button's); `events` reads
// events.jsonl; `taskCli` runs `task` (src/task.ts execTask; a fake one in tests). Returns what to call each time the board was
// read: it reads the cards waiting on you ahead.
export const registerDecide = (context: vscode.ExtensionContext, cards: () => Card[], refresh: () => Promise<boolean>,
  events: () => Promise<string>, taskCli: Exec = execTask): (() => void) => {
  let tab: Tab | undefined
  const opened = new Map<string, Open>() // by card
  const copies = new Map<string, Copy>() // by card, in memory only: gone with the window
  const running = new Map<string, { n: number; got: Promise<Copy | Failed> }>() // each card's latest read
  let reads = 0
  // By card, the last read begun when its last action ended. That read, and those before it, may not have seen what the
  // action did: their answers are not used.
  const before = new Map<string, number>()
  const stale = (id: string, n: number): boolean => n <= (before.get(id) ?? 0)
  let board: Card[] | undefined // as last read; a board that could not be read leaves it
  // Cards an action moved, until the board is read again. True once that read has failed: the next one that works will do.
  const moved = new Map<string, boolean>()
  // The cards with an action asking or running, from the view's button or the row's: a card is never run twice at once.
  const working = new Map<string, 'view' | 'row'>()
  let stopped = false
  const media = vscode.Uri.joinPath(context.extensionUri, 'media')

  const inTab = (o: Open): Tab | undefined => tab?.id === o.id && opened.get(o.id) === o ? tab : undefined
  const assets = (t: Tab): Assets => {
    const w = t.panel.webview
    return { csp: w.cspSource, nonce: t.nonce, script: w.asWebviewUri(vscode.Uri.joinPath(media, 'decide.js')).toString(),
      style: w.asWebviewUri(vscode.Uri.joinPath(media, 'decide.css')).toString() }
  }

  const flashOf = (t: Tab): Flash | undefined => {
    const ms = t.flash ? t.flash.until - Date.now() : 0
    return t.flash && ms > 0 ? { text: t.flash.text, ms } : undefined
  }

  // Whether a card waits for a decision (not one being acted on), and how many others than `id` do.
  const waits = (c: Card): boolean => decidable(c.status) && !moved.has(c.id) && !working.has(c.id)
  const left = (id: string): string | undefined => board && leftText(board.filter(c => c.id !== id && waits(c)).length)
  const tellLeft = (): void => {
    const text = tab && left(tab.id)
    if (!tab || text === undefined || text === tab.left) return
    tab.left = text
    void tab.panel.webview.postMessage({ type: 'left', card: tab.id, text }).then(undefined, () => {})
  }

  // The IDE's own Markdown renderer (the built-in Markdown extension), else the text as it is.
  const render = async (md: string): Promise<string> => {
    try {
      const html = await vscode.commands.executeCommand('markdown.api.render', md)
      if (typeof html === 'string') return html
    } catch { /* no Markdown extension in this IDE */ }
    return `<pre>${esc(md)}</pre>`
  }

  const ticks = () => asTicks(context.globalState.get(TICKS_KEY))

  // Without --files when `bin/task` is older than the flag (it exits 2 on an unknown flag): then the PR's size is not shown.
  const runShow = (id: string, files: boolean): Promise<Ran> =>
    taskCli(['show', id, '--json', ...(files ? ['--files'] : [])], SHOW_MS)
  const askShow = async (id: string): Promise<Ran> => {
    const ran = await runShow(id, true)
    return 'exitCode' in ran && ran.exitCode === 2 && ran.stdout.includes('unknown flag --files') ? runShow(id, false) : ran
  }

  // `task show`: its answer, kept as the card's copy unless a read that began later has answered already, or
  // the card was acted on since it began. A read of the card that is running and began after read number `after`, and
  // after the card's last action, is used instead of another one.
  const read = (id: string, after: number): Promise<Copy | Failed> => {
    const now = running.get(id)
    if (now && now.n > after && !stale(id, now.n)) return now.got
    const n = ++reads
    const got = askShow(id).catch((e: unknown) => ({ reason: String(e) })).then(ran => {
      if (running.get(id)?.n === n) running.delete(id)
      const shown = 'reason' in ran ? ran : parseShow(ran.exitCode, ran.stdout)
      if ('reason' in shown) return { reason: shown.reason, n }
      const copy = { shown, report: parseReport(shown.report), at: new Date(), n }
      if ((copies.get(id)?.n ?? 0) < n && !stale(id, n)) copies.set(id, copy)
      return copy
    })
    running.set(id, { n, got })
    return got
  }

  const draw = async (o: Open, copy: Copy): Promise<void> => {
    const mine = ++o.draws
    const s = copy.shown
    const pieces = markdownOf(s, copy.report)
    const html = new Map<string, string>()
    for (const md of pieces) if (!html.has(md)) html.set(md, await render(md))
    const t = inTab(o)
    if (!t || mine !== o.draws) return
    o.shown = s
    o.report = copy.report
    t.left = left(o.id)
    t.panel.webview.html = page({ shown: s, report: copy.report, ticked: tickedOf(ticks(), o.id, s.reported),
      draft: o.draft, readAt: clock(copy.at), result: o.result, busy: o.busy, reading: o.reading, trouble: o.trouble, sent: o.sent,
      left: t.left, flash: flashOf(t) }, md => html.get(md) ?? `<pre>${esc(md)}</pre>`, assets(t))
  }

  // What the board says of the card, when there is no copy to show.
  const plain = (o: Open, text: string, retry: boolean): void => {
    const t = inTab(o)
    if (!t) return
    o.draws++ // a page still being drawn is not to replace this
    o.shown = o.report = undefined // nothing to act on
    t.left = left(o.id) // this page has no line for it: the next one is drawn with it
    t.panel.webview.html = notice(o.id, text, assets(t), retry, cards().find(c => c.id === o.id), flashOf(t))
  }

  // The copy at once (else the board's line about the card), then what `task show` says now. A failure keeps the copy
  // and says why. A later load wins over an earlier one that answers after it. `after`: see read().
  const load = async (o: Open, after: number): Promise<void> => {
    const mine = ++o.loads
    const got = read(o.id, after)
    const copy = copies.get(o.id)
    o.reading = true
    o.trouble = ''
    if (copy) await draw(o, copy)
    else plain(o, `task show ${o.id} --json で読んでいます...`, false)
    const answer = await got
    if (mine !== o.loads || !inTab(o)) return
    if (stale(o.id, answer.n)) return load(o, 0)
    o.reading = false
    const latest = copies.get(o.id)
    if ('reason' in answer) o.trouble = answer.reason
    if (latest) await draw(o, latest)
    else if ('reason' in answer) plain(o, `読めませんでした: ${answer.reason}`, true)
  }

  // Reading ahead: a card that came to wait on you, or whose Status changed while it does, is read once, one card at a
  // time in the view's order. It only fills the copies: an open page is left as it is, and a failure is not told (the
  // card is read again when it is opened).
  let statuses = new Map<string, string>()
  const queue = new Map<string, number>() // the card, and the number of the last read begun when it was put here
  let ahead = false
  const readAhead = async (): Promise<void> => {
    if (ahead) return
    ahead = true
    for (const [id, n] of queue) { // also what is added while one is read
      queue.delete(id)
      if (!decidable(statuses.get(id) ?? '') || (copies.get(id)?.n ?? 0) > n) continue // gone, or read since
      await read(id, n)
    }
    ahead = false
  }
  const boardRead = (): void => {
    if (stopped) return
    board = cards()
    for (const [id, late] of moved) if (late) moved.delete(id)
    const now = new Map(board.map(c => [c.id, c.status]))
    for (const [id, s] of now) if (decidable(s) && statuses.get(id) !== s) queue.set(id, reads)
    statuses = now
    const gone = (id: string): boolean => !now.has(id) && tab?.id !== id && !opened.get(id)?.busy // left the board
    for (const id of [...copies.keys()]) if (gone(id)) copies.delete(id)
    for (const [id, o] of opened) if (gone(id) && o.draft === '') opened.delete(id)
    tellLeft()
    void readAhead()
  }

  // `clear`: the box's text was sent. `focus`: a modal was just answered, and the page takes the focus back.
  const status = (o: Open, r: Result, { clear = false, focus = false } = {}): void => {
    o.result = r
    void inTab(o)?.panel.webview.postMessage({ type: 'status', card: o.id, kind: r.kind, label: KIND_LABEL[r.kind], text: r.text, busy: o.busy,
      clear, ...(clear ? { sent: o.sent } : {}), ...(focus ? { focus } : {}) }).then(undefined, () => {})
  }

  type Follow = (() => Promise<void>) | undefined | void
  // The action, then what follows it: only the action itself keeps the card's other ones out.
  const once = async (id: string, from: 'view' | 'row', go: () => Promise<Follow>): Promise<void> => {
    if (working.has(id)) return
    working.set(id, from)
    tellLeft()
    let follow: Follow
    try { follow = await go() } finally {
      working.delete(id)
      tellLeft()
    }
    await follow?.()
  }
  // For `task start`, whether it did start the card; and what the run printed, with that.
  const started = (action: Action, ran: Ran): string =>
    'exitCode' in ran && ran.exitCode === 0 && (action === 'start' || action === 'retry') ? startNote(ran.stdout) : ''
  // Why it failed, in one line.
  const why = (ran: Ran): string => {
    const lines = output(ran).split('\n')
    return lines.find(l => l.startsWith('error: ')) ?? lines[0]!
  }
  const said = (action: Action, ran: Ran): string => [output(ran), started(action, ran)].filter(x => x !== '').join('\n')
  // After an action that worked: until the board is read again, a card it moved (all but a note do) does not count as one
  // to decide.
  const ended = (id: string, action: Action): void => {
    if (action !== 'note') moved.set(id, false)
  }
  const reread = async (id: string): Promise<void> => {
    if (await refresh().catch(() => false)) moved.delete(id)
    else if (moved.has(id)) moved.set(id, true)
    tellLeft()
  }

  // `ask`: a key was pressed, not the button: then a note asks first too.
  const act = async (o: Open, action: Action, text: string, ask: boolean): Promise<void> => {
    if (working.get(o.id) === 'row') { // the page does not show that one
      return status(o, { kind: 'notrun', text: `${buttonLabel(action)}: ボードの行からの操作が動いています。終わってからもう一度押してください` })
    }
    await once(o.id, 'view', () => actNow(o, action, text, ask))
  }
  const actNow = async (o: Open, action: Action, text: string, ask: boolean): Promise<Follow> => {
    if (o.busy || !o.shown || !o.report || !ACTIONS.includes(action)) return
    const t = o.shown.task
    const label = buttonLabel(action)
    if (!applies(action, t.status, t.pr || o.report.pr)) {
      return status(o, { kind: 'notrun', text: `${label}: #${t.id} は ${t.status} なので使えません` })
    }
    if (takesText(action) && text.trim() === '') {
      return status(o, { kind: 'notrun', text: `${label}: コメント欄が空です` })
    }
    const line = commandLine(action, t.id)
    const asks = ask || confirms(action)
    if (asks) {
      const yes = yesOf(action)
      const answer = await vscode.window.showWarningMessage(question(action, t.id, t.title),
        { modal: true, detail: takesText(action) ? `${line}\n\n${text}` : line }, yes)
      if (answer !== yes) return status(o, { kind: 'notrun', text: `${label}: やめました` }, { focus: true })
      if (o.busy) return
    }
    o.busy = true
    const order = (board ?? []).map(c => c.id) // the board on screen: the action moves the card in it
    status(o, { kind: 'busy', text: line }, { focus: asks })
    const ran = await taskCli(argsOf(action, t.id), ACTION_MS, takesText(action) ? text : undefined)
      .catch((e: unknown) => ({ reason: String(e) }))
    o.busy = false
    before.set(o.id, reads)
    const ok = 'exitCode' in ran && ran.exitCode === 0
    const clear = ok && takesText(action)
    if (clear) { // a failure keeps the text, to try again
      o.draft = ''
      o.sent++
    }
    const here = inTab(o)
    if (!ok) {
      status(o, { kind: 'failed', text: `${line}\n${said(action, ran)}`.trim() })
      if (!here?.panel.visible) void vscode.window.showWarningMessage(`#${t.id} ${label}: 失敗。${why(ran)}`)
      return
    }
    ended(o.id, action)
    const done = [`✓ #${t.id} ${label}: 済み`, started(action, ran)].filter(x => x !== '').join(' · ')
    if (here && !opensDecision(t.status)) { // a note on a card not to decide: stay, with the note among its comments
      status(o, { kind: 'done', text: `${line}\n${said(action, ran)}`.trim() }, { clear })
      return async () => { await Promise.all([reread(o.id), load(o, 0)]) }
    }
    o.result = undefined
    return async () => {
      const again = reread(o.id)
      if (here) await goOn(here, nextCard(order, board ?? [], o.id, waits), done)
      else void vscode.window.showInformationMessage(done)
      await again
    }
  }

  // After an action worked: the next card to decide, with `done` over it. When no other card waits for a decision, the
  // board, with the same line as a notification.
  const goOn = async (t: Tab, next: string | undefined, done: string): Promise<void> => {
    const seen = t.panel.visible // else behind another tab: the line would pass unseen, and the board would take the focus
    if (next === undefined || !seen) void vscode.window.showInformationMessage(done)
    if (next !== undefined) {
      t.flash = { text: done, until: Date.now() + FLASH_MS }
      return show(next)
    }
    t.panel.dispose()
    if (seen) await Promise.resolve(vscode.commands.executeCommand('taskHub.board.show')).catch(() => {})
  }

  // What the page tells, each with the card it shows: a page of the card before may still tell something after the tab
  // went on, and that must not reach the card in the tab now.
  const receive = (m: unknown): void => {
    if (typeof m !== 'object' || m === null) return
    const msg = m as Record<string, unknown>
    const o = typeof msg.card === 'string' ? opened.get(msg.card) : undefined
    if (!o) return
    if (msg.type === 'draft' && typeof msg.text === 'string') { // also of the card before; not a text that was sent since
      if (!o.busy && String(msg.sent) === String(o.sent)) o.draft = msg.text
    } else if (!inTab(o)) {
      return
    } else if (msg.type === 'tick' && typeof msg.item === 'number' && typeof msg.on === 'boolean') {
      const item = o.report?.review[msg.item]
      if (item === undefined || !o.shown) return
      void Promise.resolve(context.globalState.update(TICKS_KEY, withTick(ticks(), o.id, o.shown.reported, item, msg.on)))
        .catch(() => {}) // not kept: the page keeps the tick until it is drawn again
    } else if (msg.type === 'act' && typeof msg.action === 'string' && typeof msg.text === 'string') {
      if (!o.busy) o.draft = msg.text
      void act(o, msg.action as Action, msg.text, msg.ask === true)
    } else if (msg.type === 'open' && typeof msg.url === 'string' && /^https:\/\//.test(msg.url)) {
      void vscode.env.openExternal(vscode.Uri.parse(msg.url))
    } else if (msg.type === 'command') {
      const command = { goal: 'taskHub.task.goal', changes: 'taskHub.task.changes', log: 'taskHub.task.log' }[String(msg.name)]
      if (command) void vscode.commands.executeCommand(command, o.id)
      else if (msg.name === 'reload' && !o.busy) void load(o, reads)
      else if (msg.name === 'browser' && o.shown && o.report) {
        const url = browserUrl(o.shown, o.report)
        if (url) void vscode.env.openExternal(vscode.Uri.parse(url))
      }
    }
  }

  // The card: a card of the board view (its node), an id, or (from the command palette) one of those waiting on you.
  const target = async (arg: unknown): Promise<string | undefined> => {
    const given = typeof arg === 'string' ? arg : (arg as { task?: unknown } | undefined)?.task
    if (typeof given === 'string') {
      if (validId(given)) return given
      void vscode.window.showWarningMessage(`タスクの番号ではありません: ${given}`)
      return undefined
    }
    const waiting = cards().filter(c => decidable(c.status)) // in the view's order: the longest wait first
    if (waiting.length === 0) {
      void vscode.window.showInformationMessage('判断を待っているカード(In review、wait for merge、Blocked)はありません')
      return undefined
    }
    const picked = await vscode.window.showQuickPick(waiting.map(c => ({ label: `#${c.id} ${c.title}`,
      description: c.status, id: c.id })), { placeHolder: 'どのカードを判断しますか?' })
    return picked?.id
  }

  // A board row's Start and Cancel: ask, run, tell what `task` printed, read the board again.
  const rowAction = (action: Action) => async (arg: unknown): Promise<void> => {
    const given = typeof arg === 'string' ? arg : (arg as { task?: unknown } | undefined)?.task
    if (typeof given !== 'string' || !validId(given)) {
      void vscode.window.showWarningMessage(`タスクの番号ではありません: ${String(given)}`)
      return
    }
    await once(given, 'row', async () => {
      const card = cards().find(c => c.id === given)
      const label = LABELS[action]
      if (!card || !applies(action, card.status, '')) {
        void vscode.window.showWarningMessage(`${label}: #${given} は${card ? ` ${card.status} なので` : ' ボードにないので'}使えません`)
        return
      }
      const line = commandLine(action, given)
      const yes = yesOf(action)
      const stays = action === 'cancel' ? prStays(card.status, prIn(await events().catch(() => ''), given)) : ''
      const answer = await vscode.window.showWarningMessage(question(action, given, card.title),
        { modal: true, detail: stays ? `${line}\n\n${stays}` : line }, yes)
      if (answer !== yes) return
      const ran = await taskCli(argsOf(action, given), ACTION_MS).catch((e: unknown) => ({ reason: String(e) }))
      before.set(given, reads)
      const ok = 'exitCode' in ran && ran.exitCode === 0
      const text = `#${given} ${label}: ${ok ? '済み' : '失敗'}\n${line}\n${said(action, ran)}`.trim()
      void (ok ? vscode.window.showInformationMessage(text) : vscode.window.showWarningMessage(text))
      if (!ok) return
      ended(given, action)
      return async () => {
        await reread(given)
        const have = opened.get(given)
        if (have && !have.busy && inTab(have)) await load(have, 0)
      }
    })
  }

  // The card in the tab, which is made if there is none. The tab is where it was: openDecide brings it to the front.
  const show = async (id: string): Promise<void> => {
    const o = opened.get(id) ?? { id, draft: '', sent: 0, busy: false, reading: false, trouble: '', loads: 0, draws: 0 }
    opened.set(id, o)
    if (tab?.id !== id && o.result?.kind !== 'failed' && o.result?.kind !== 'busy') o.result = undefined
    if (!tab) {
      const panel = vscode.window.createWebviewPanel(VIEW_TYPE, `#${id} 判断`, vscode.ViewColumn.Active,
        { enableScripts: true, localResourceRoots: [media], retainContextWhenHidden: true })
      const t: Tab = { id, panel, nonce: randomBytes(16).toString('hex') }
      const sub = panel.webview.onDidReceiveMessage(receive)
      panel.onDidDispose(() => {
        sub.dispose() // a running action still finishes; its result is told as a notification
        if (tab === t) tab = undefined
      })
      tab = t
    } else if (tab.id !== id) {
      tab.id = id
      tab.panel.title = `#${id} 判断`
    }
    const copy = copies.get(id)
    if (!o.busy || !copy) return load(o, 0)
    o.reading = false // its action is running: what a read says now would not be used
    await draw(o, copy)
  }

  const openDecide = async (arg: unknown): Promise<void> => {
    const id = await target(arg)
    if (!id) return
    tab?.panel.reveal()
    await show(id)
  }

  context.subscriptions.push(vscode.commands.registerCommand(DECIDE_COMMAND, openDecide),
    vscode.commands.registerCommand(START_COMMAND, rowAction('start')),
    vscode.commands.registerCommand(CANCEL_COMMAND, rowAction('cancel')),
    { dispose: () => {
      stopped = true
      queue.clear()
      tab?.panel.dispose()
    } })
  return boardRead
}
