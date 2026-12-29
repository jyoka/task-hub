// The decision view's data, without `vscode`: what `task show <id> --json` printed, task-hub's latest report split
// into the parts the view shows (the format is docs/task-format.md's; task-gpui's gpui/src/report.rs splits a report
// that keeps to it the same way), which actions a card's status allows, and the Please review ticks kept on this machine.
import { base } from '../../../claude/task-board/hooks/parse.ts'
import { jsonLines, prLabel } from '../../../claude/task-board/hooks/panel.ts'

export const REPORT_MARK = '<!-- task-hub report -->'
export const REPLAN_MARK = '<!-- task-hub replan -->'
const REVIEW_LINE = '<!-- task-hub review: '

export type Verdict = { verdict: string; blocking?: number; minor?: number; mode: string; attempt?: number }
// One report in the order the view shows it. Every part is Markdown, '' when the report does not have it (an old
// report has no How to check it yourself; task-hub's own stop has only Blocked).
export type Report = {
  blocked: string; summary: string; howToCheck: string; details: string
  review: string[] // the Please review items, top level, each with its own sub-bullets; the Learning route is not one
  learningRoute: string; verdict?: Verdict; automatedReview: string
  pr: string // the `PR: <url>` line task-hub appends last
}
export type Kind = 'report' | 'replan' | 'human'
export type Comment = { author: string; createdAt: string; body: string; kind: Kind }
export type Card = {
  id: string; title: string; status: string; repo: string; base: string; agent: string; url: string; pr: string
  waitsFor: string
}
// The size of the card's PR and the files it changes (`--files`). `error`: why it could not be read; the rest is then empty.
// `truncated`: `files` is not all `changed` of them (gh gives the first 100).
export type PrFiles = {
  additions: number; deletions: number; changed: number; files: Array<{ path: string; additions: number; deletions: number }>
  truncated: boolean; error: string
}
// `prFiles`: none for a card without a PR, or from a `task` that does not know --files.
export type Shown = { task: Card; body: string; report: string; reported: string; comments: Comment[]; prFiles?: PrFiles }

const kindOf = (body: string): Kind => {
  const head = body.trimStart()
  return head.startsWith(REPORT_MARK) ? 'report' : head.startsWith(REPLAN_MARK) ? 'replan' : 'human'
}
const str = (v: unknown): string => typeof v === 'string' ? v : typeof v === 'number' ? String(v) : ''
const obj = (v: unknown): Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
  ? v as Record<string, unknown> : {}

const count = (v: unknown): number | undefined => typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : undefined

// `pr_files`, or undefined when it is not there or not in the form it should have. A file that cannot be read is left out.
const parsePrFiles = (v: unknown): PrFiles | undefined => {
  const o = obj(v)
  const error = str(o.error)
  const [additions, deletions, changed] = [count(o.additions), count(o.deletions), count(o.changed)]
  if (error !== '') return { additions: 0, deletions: 0, changed: 0, files: [], truncated: false, error }
  if (additions === undefined || deletions === undefined || changed === undefined) return undefined
  const files = (Array.isArray(o.files) ? o.files : []).flatMap(f => {
    const { path, additions: plus, deletions: minus } = obj(f)
    const [p, m] = [count(plus), count(minus)]
    return typeof path === 'string' && p !== undefined && m !== undefined ? [{ path, additions: p, deletions: m }] : []
  })
  return { additions, deletions, changed, files, truncated: o.truncated === true || files.length < changed, error }
}

// `task show <id> --json [--files]`'s output, or why it is not one. A `task` from before the flag says so on stdout and exits 2.
export const parseShow = (exitCode: number, stdout: string): Shown | { reason: string; old?: boolean } => {
  if (exitCode !== 0) {
    const old = /unknown flag --json/.test(stdout)
    const error = stdout.split(/\r?\n/).find(l => l.startsWith('error: '))?.slice(7)
    return old ? { reason: 'インストールされている task が古く、task show --json を知りません。`task update` で更新してください', old }
      : { reason: error || `task show が終了コード ${exitCode} で終わりました` }
  }
  let data: Record<string, unknown>
  try {
    data = obj(JSON.parse(stdout))
  } catch {
    return { reason: 'task show --json の出力が JSON ではありません' }
  }
  const t = obj(data.task)
  if (str(t.id) === '') return { reason: 'task show --json の出力にカードがありません' }
  const prFiles = parsePrFiles(data.pr_files)
  const comments = (Array.isArray(data.comments) ? data.comments : []).map(c => {
    const o = obj(c)
    return { author: str(o.author), createdAt: str(o.createdAt), body: str(o.body), kind: kindOf(str(o.body)) }
  })
  return {
    task: { id: str(t.id), title: str(t.title), status: str(t.status), repo: str(t.repo), base: str(t.base),
      agent: str(t.agent), url: str(t.url), pr: str(t.pr), waitsFor: str(t.waits_for) },
    body: str(data.body), report: str(data.report), reported: str(data.reported), comments, ...(prFiles ? { prFiles } : {}),
  }
}

// A line that opens a fenced code block: after at most 3 spaces, or right after the mark of a list item.
const FENCE_OPEN = /^( {0,3}|[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)+)(`{3,}(?=[^`]*$)|~{3,})/
const indentOf = (line: string): number => line.length - line.trimStart().length

// Whether each line is in a fenced code block, as task-hub's fences() tells it: one that never closes is not code (a
// forgotten ``` must not hide the sections after it), and one opened in a list item ends with the item.
const inFence = (lines: string[]): boolean[] => {
  const code = lines.map(() => false)
  let item = false // line i is in a list item
  for (let i = 0; i < lines.length; i++) {
    if (/^[ \t]*(?:[-*+]|\d+[.)])[ \t]/.test(lines[i]!)) item = true
    else if (/^\S/.test(lines[i]!)) item = false
    const m = lines[i]!.match(FENCE_OPEN)
    if (!m) continue
    const [lead, fence] = [m[1]!, m[2]!]
    const inside = lead.trim() !== '' ? lead.length : item ? 1 : 0 // the least indent the item goes on with
    for (let j = i + 1; j < lines.length; j++) {
      const mark = lines[j]!.trim()
      const itemEnds = inside > 0 && mark !== '' && indentOf(lines[j]!) < inside
      if (!itemEnds && !(mark.length >= fence.length && [...mark].every(c => c === fence[0])
        && indentOf(lines[j]!) < lead.length + 4)) continue
      const last = itemEnds ? j - 1 : j
      code.fill(true, i, last + 1)
      i = last
      break
    }
  }
  return code
}

// The headings of a level in order, outside code fences: [name, body]. Text before the first one is under ''.
const splitHeadings = (text: string, level: string): [string, string][] => {
  const out: [string, string[]][] = [['', []]]
  const lines = text.split('\n')
  const code = inFence(lines)
  lines.forEach((line, n) => {
    if (!code[n] && line.startsWith(level)) out.push([line.slice(level.length).trim(), []])
    else out[out.length - 1]![1].push(line)
  })
  return out.map(([n, b]) => [n, b.join('\n').trim()])
}

// The `##` sections of a report comment, as task-hub's report_parts() reads them: any other `##` heading, or a second
// one of the same name, is text of the section it is in (shown one level lower). '' is what comes before the first.
const SECTIONS = ['Blocked', 'Report', 'Please review', 'Automated review', 'Suggested instructions']
const splitSections = (text: string): Map<string, string> => {
  const out = new Map([['', '']])
  let current = ''
  splitHeadings(text, '## ').forEach(([name, part], n) => {
    if (n > 0 && SECTIONS.includes(name) && !out.has(name)) {
      current = name
      out.set(name, part)
    } else out.set(current, joined([out.get(current)!, n > 0 ? `### ${name}\n\n${part}`.trim() : part]))
  })
  return out
}

// `- `, `* `, `+ `, `1. `, `1) ` at the very start of the line: the marker's length, else 0.
const markerLength = (line: string): number => line.match(/^(?:[-*+]|\d+[.)]) /)?.[0].length ?? 0

// The common leading spaces of the non-blank lines, removed (a sub-list moved up to the top level).
const dedent = (lines: string[]): string => {
  const n = Math.min(...lines.filter(l => l.trim() !== '').map(l => l.length - l.replace(/^ +/, '').length))
  return lines.map(l => Number.isFinite(n) ? l.slice(Math.min(n, l.length - l.replace(/^ +/, '').length)) : l)
    .join('\n').trim()
}

// Please review as [items, learning route]. Items are the top-level list items with their sub-lines; text with no
// list at all gives one item per paragraph, as digest() falls back to lines.
const splitReview = (text: string): [string[], string] => {
  const items: string[][] = []
  const loose: string[] = []
  for (const line of text.split('\n')) {
    const n = markerLength(line)
    if (n > 0) items.push([line.slice(n)])
    else if (items.length > 0) items[items.length - 1]!.push(line)
    else loose.push(line)
  }
  let route = ''
  const out: string[] = []
  if (items.length === 0) {
    out.push(...loose.join('\n').split('\n\n').map(p => p.trim()).filter(p => p !== ''))
  } else if (loose.join('\n').trim() !== '') {
    out.push(loose.join('\n').trim())
  }
  for (const [head = '', ...rest] of items) {
    const first = head.trim()
    if (first.startsWith('Learning route:')) {
      route = dedent([first.slice('Learning route:'.length).trim(), ...rest])
    } else {
      const sub = dedent(rest) // the item's own first line, then its sub-lines moved up one level
      out.push(sub === '' ? first : `${first}\n\n${sub}`)
    }
  }
  return [out, route]
}

const parseVerdict = (review: string): Verdict | undefined => {
  const line = review.split('\n').reverse().map(l => l.trim())
    .find(l => l.startsWith(REVIEW_LINE) && l.endsWith('-->'))
  if (line) {
    try {
      const v = obj(JSON.parse(line.slice(REVIEW_LINE.length, -3).trim()))
      if (typeof v.verdict === 'string') {
        return { verdict: v.verdict, blocking: count(v.blocking), minor: count(v.minor), mode: str(v.mode),
          attempt: count(v.attempt) }
      }
    } catch { /* the plain line below */ }
  }
  const plain = review.split('\n').find(l => l.startsWith('Verdict: '))
  return plain ? { verdict: plain.slice('Verdict: '.length).trim(), mode: '' } : undefined
}

const joined = (parts: string[]): string => parts.filter(p => p.trim() !== '').join('\n\n')

// Splits a task-hub report comment into its parts. Never fails: what is not there is empty.
export const parseReport = (comment: string): Report => {
  const trimmed = comment.trimStart()
  let text = (trimmed.startsWith(REPORT_MARK) ? trimmed.slice(REPORT_MARK.length) : comment)
    .replace(/\r\n/g, '\n').trimEnd()
  // the last line task-hub appends; only a last line, so an agent's own "PR:" line in its text is not it
  let pr = ''
  const cut = text.lastIndexOf('\n')
  const last = text.slice(cut + 1).trim()
  if (cut !== -1 && last.startsWith('PR: ') && !last.slice(4).includes(' ')) {
    pr = last.slice(4)
    text = text.slice(0, cut)
  }
  const r: Report = { blocked: '', summary: '', howToCheck: '', details: '', review: [], learningRoute: '',
    automatedReview: '', pr }
  const extra: string[] = [] // what no part of the view is for: shown in Details
  for (const [name, part] of splitSections(text)) {
    if (name === '') extra.push(part)
    else if (name === 'Blocked') r.blocked = part
    else if (name === 'Report') {
      const subs = splitHeadings(part, '### ')
      const named = subs.some(([n]) => n !== '')
      const details: string[] = []
      const shown = new Set<string>() // a second Summary, How to check or Details never replaces the first
      for (const [sub, body] of subs) {
        const first = !shown.has(sub)
        shown.add(sub)
        if (sub === '' && !named) r.summary = joined([r.summary, body]) // an old report without ### headings: all of it is the summary
        else if (sub === '') details.push(body)
        else if (sub === 'Summary' && first) r.summary = body
        else if (sub === 'How to check it yourself' && first) r.howToCheck = body
        else if (sub === 'Details' && first) details.unshift(body)
        else details.push(`#### ${sub}\n\n${body}`) // a heading the format does not name: kept, under its own name
      }
      r.details = joined(details)
    } else if (name === 'Please review') [r.review, r.learningRoute] = splitReview(part)
    else if (name === 'Automated review') {
      r.verdict = parseVerdict(part)
      r.automatedReview = part
    } else extra.push(`#### ${name}\n\n${part}`)
  }
  if (extra.length > 0) r.details = joined([r.details, ...extra])
  return r
}

// ---------- the actions ----------

// The decision view's buttons are ACTIONS, each shown on the cards it is for (`shows`). Start and Cancel are the board row's
// buttons (ROW_ACTIONS): the same confirm, run and read-again, without the view. Start is in both: in the view, under the
// Goal of a Backlog card, it is the approval to Ready (buttonLabel).
export type Action = 'approve' | 'sendBack' | 'note' | 'retry' | 'finish' | 'start' | 'cancel'
export const ACTIONS: Action[] = ['start', 'approve', 'sendBack', 'note', 'retry', 'finish']
export const ROW_ACTIONS: Action[] = ['start', 'cancel']
export const LABELS: Record<Action, string> = {
  approve: '承認', sendBack: '差し戻し', note: 'メモ', retry: 'もう一度', finish: '完了にする', start: '始める', cancel: '取り消す',
}
// What the view calls it: its button and the line about its result.
export const buttonLabel = (action: Action): string => action === 'start' ? '承認(Ready)' : LABELS[action]
// The only commands the extension runs for these: the id is checked before it gets here (validId in decide.ts).
const ARGS: Record<Action, (id: string) => string[]> = {
  approve: id => ['merge', id], sendBack: id => ['send-back', id, '-'], note: id => ['comment', id, '-'],
  retry: id => ['start', id], start: id => ['start', id], finish: id => ['done', id], cancel: id => ['done', id],
}
// The arguments after `task`. The text, when there is one, goes on stdin (`-`).
export const argsOf = (action: Action, id: string): string[] => ARGS[action](id)
// A note only adds a comment; the others change the card, so they ask first. (The key `m` asks for a note too: decide.ts.)
export const confirms = (action: Action): boolean => action !== 'note'
// Whether it takes the comment box's text (then the text must not be empty).
export const takesText = (action: Action): boolean => action === 'sendBack' || action === 'note'
// What the confirmation and the running line show: the command as you would type it.
export const commandLine = (action: Action, id: string): string =>
  `task ${argsOf(action, id).join(' ')}${takesText(action) ? ' < コメント欄' : ''}`
// The confirmation's question and its yes button.
export const question = (action: Action, id: string, title: string): string => {
  const t = `#${id} ${title}`
  return action === 'start' ? `${t} を始めますか?` : action === 'retry' ? `${t} をもう一度動かしますか?`
    : action === 'note' ? `${t} にメモを残しますか?` : action === 'finish' ? `${t} を完了にしますか?` : action === 'cancel' ? `${t} を取り消しますか?`
    : `${t} を${LABELS[action]}しますか?`
}
export const yesOf = (action: Action): string => action === 'retry' ? 'もう一度動かす' : action === 'note' ? 'メモを残す'
  : action === 'finish' || action === 'start' || action === 'cancel' ? LABELS[action] : `${LABELS[action]}する`

// Approve on In review or Blocked with a PR (a research card has nothing to merge; wait for merge is approved already);
// Send back on In review, wait for merge and Blocked (as `task send-back` takes them); Note on any card; Retry on
// Blocked; Finish on In review without a PR (a research card: `task done` closes it); Start on Backlog; Cancel on
// Backlog and Blocked.
export const applies = (action: Action, status: string, pr: string): boolean => {
  const col = base(status)
  if (action === 'approve') return pr !== '' && (col === 'In review' || col === 'Blocked')
  if (action === 'sendBack') return col === 'In review' || col === 'wait for merge' || col === 'Blocked'
  if (action === 'retry') return col === 'Blocked'
  if (action === 'finish') return pr === '' && col === 'In review'
  if (action === 'start') return col === 'Backlog'
  if (action === 'cancel') return col === 'Backlog' || col === 'Blocked'
  return true
}
// Whether the view draws the button at all: Note on any card, Approve and Send back on those waiting on a person
// (disabled where they do not apply), the others only where they apply.
export const shows = (action: Action, status: string, pr: string): boolean =>
  action === 'approve' || action === 'sendBack' ? decidable(status) : applies(action, status, pr)

// The card's PR as events.jsonl last named it, '' when it does not (the card has none, or it ran on another machine).
// A `reverted` event names the revert's PR, not the card's.
export const prIn = (events: string, id: string): string => {
  let pr = ''
  for (const e of jsonLines(events)) {
    if (e.id !== id || e.event === 'reverted') continue
    const url = str(e.pr) || str(obj(e.digest).pr)
    if (/^https:\/\/\S+\/pull\/\d+$/.test(url)) pr = url
  }
  return pr
}
// What Cancel's confirmation says of the PR: `task done` never closes it. events.jsonl does not say whether the PR is
// still open (it may have been closed on GitHub), so the text does not claim it. A Backlog card without a known PR has
// none to speak of; a Blocked one may have a PR this machine does not know.
export const prStays = (status: string, pr: string): string =>
  pr !== '' ? `${prLabel(pr)} は閉じません。開いている PR は、開いたまま GitHub に残ります。要らなければ GitHub で閉じてください。\n${pr}`
  : base(status) === 'Blocked' ? 'PR があれば、閉じずに残ります。要らなければ GitHub で閉じてください。' : ''

// What `task start` printed, as one line: it exits 0 also when the card only became Ready (a card it waits for is not
// done yet, or the slots are full) or was already running; only `status: In progress` means it started.
export const startNote = (stdout: string): string => {
  if (/\(no-op\)/.test(stdout)) return '何も変えていません(もう Ready か実行中です)'
  const status = stdout.match(/^\s*status: (.+)$/m)?.[1]?.trim()
  if (status === 'In progress') return '始まりました'
  const waits = stdout.match(/^\s*waits_for: (.+?)(?: \(|$)/m)?.[1]
  if (waits) return `Ready にしました。まだ始まっていません(待ち: ${waits})`
  if (status === 'Ready') return 'Ready にしました。まだ始まっていません(空きができたら始まります)'
  return status ? `まだ始まっていません(${status})` : ''
}
// The cards waiting on a person: their row has the decide button, and the view goes on to them after an action.
export const DECIDE = ['In review', 'wait for merge', 'Blocked']
export const decidable = (status: string): boolean => DECIDE.includes(base(status))
// The cards the view opens to decide or approve, as task-gpui's `opens_decision`. Any other one (Ready, In progress,
// Done) it opens for a note only: its Goal and comments, and the view stays on it after the note.
export const opensDecision = (status: string): boolean => decidable(status) || base(status) === 'Backlog'

// The card to decide after the one at `current`, as task-gpui's `next_to_decide` (gpui/src/data.rs): the first one after
// it, in the board's order, that `needs` a decision, going round to the top after the last. None when no other card
// does. `current` is undefined when the card is not on the board any more: then the first one from the top.
export const nextToDecide = (needs: boolean[], current: number | undefined): number | undefined => {
  const start = current === undefined ? 0 : current + 1
  return needs.map((_, i) => (start + i) % needs.length).find(i => needs[i] && i !== current)
}
// The same by id: `order` is the board as it was shown when the action began (the action moves its own card), `cards`
// the board now; a card that came since is after those that were shown.
export const nextCard = <C extends { id: string }>(order: string[], cards: C[], id: string, waits: (c: C) => boolean): string | undefined => {
  const ids = [...order, ...cards.map(c => c.id).filter(x => !order.includes(x))]
  const at = ids.indexOf(id)
  const next = nextToDecide(ids.map(x => cards.some(c => c.id === x && waits(c))), at === -1 ? undefined : at)
  return next === undefined ? undefined : ids[next]
}

// ---------- the Please review ticks: this machine only, per task, for its latest report ----------

// globalState's taskHub.ticks: {"<id>": {reported, ticked: [the items' text]}}. A tick is the item's text, so it stays
// on its item if the items move; a newer report starts with none (its entry replaces the old one when ticked).
export type Ticks = Record<string, { reported: string; ticked: string[] }>

export const asTicks = (v: unknown): Ticks => {
  const out: Ticks = {}
  for (const [id, e] of Object.entries(obj(v))) {
    const o = obj(e)
    if (typeof o.reported === 'string' && Array.isArray(o.ticked)) {
      out[id] = { reported: o.reported, ticked: o.ticked.filter((x): x is string => typeof x === 'string') }
    }
  }
  return out
}
export const tickedOf = (all: Ticks, id: string, reported: string): string[] =>
  all[id]?.reported === reported ? all[id]!.ticked : []
export const withTick = (all: Ticks, id: string, reported: string, item: string, on: boolean): Ticks => {
  const have = tickedOf(all, id, reported).filter(x => x !== item)
  return { ...all, [id]: { reported, ticked: on ? [...have, item] : have } }
}
