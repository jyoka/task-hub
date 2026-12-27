// The decision view's data, without `vscode`: what `task show <id> --json` printed, task-hub's latest report split
// into the parts the view shows (the format is docs/task-format.md's; task-gpui's gpui/src/report.rs splits it the
// same way), which actions a card's status allows, and the Please review ticks kept on this machine.
import { base } from '../../../claude/task-board/hooks/parse.ts'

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
export type Shown = { task: Card; body: string; report: string; reported: string; comments: Comment[] }

const kindOf = (body: string): Kind => {
  const head = body.trimStart()
  return head.startsWith(REPORT_MARK) ? 'report' : head.startsWith(REPLAN_MARK) ? 'replan' : 'human'
}
const str = (v: unknown): string => typeof v === 'string' ? v : typeof v === 'number' ? String(v) : ''
const obj = (v: unknown): Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
  ? v as Record<string, unknown> : {}

// `task show <id> --json`'s output, or why it is not one. A `task` from before the flag says so on stdout and exits 2.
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
  const comments = (Array.isArray(data.comments) ? data.comments : []).map(c => {
    const o = obj(c)
    return { author: str(o.author), createdAt: str(o.createdAt), body: str(o.body), kind: kindOf(str(o.body)) }
  })
  return {
    task: { id: str(t.id), title: str(t.title), status: str(t.status), repo: str(t.repo), base: str(t.base),
      agent: str(t.agent), url: str(t.url), pr: str(t.pr), waitsFor: str(t.waits_for) },
    body: str(data.body), report: str(data.report), reported: str(data.reported), comments,
  }
}

// `## name` sections in order, outside code fences: [name, body]. Text before the first heading is under ''.
const splitHeadings = (text: string, level: string): [string, string][] => {
  const out: [string, string[]][] = [['', []]]
  let fence = ''
  for (const line of text.split('\n')) {
    const trimmed = line.trimStart()
    if (fence !== '') {
      if (trimmed.startsWith(fence)) fence = ''
    } else if (trimmed.startsWith('```') || trimmed.startsWith('~~~')) {
      fence = trimmed.slice(0, 3)
    } else if (line.startsWith(level)) {
      out.push([line.slice(level.length).trim(), []])
      continue
    }
    out[out.length - 1]![1].push(line)
  }
  return out.map(([n, b]) => [n, b.join('\n').trim()])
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

const count = (v: unknown): number | undefined => typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : undefined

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
  const extra: string[] = [] // `##` sections that are not task-hub's own: shown in Details
  for (const [name, part] of splitHeadings(text, '## ')) {
    if (name === '') continue
    if (name === 'Blocked') r.blocked = part
    else if (name === 'Report') {
      const subs = splitHeadings(part, '### ')
      const named = subs.some(([n]) => n !== '')
      const details: string[] = []
      for (const [sub, body] of subs) {
        if (sub === '' && !named) r.summary = body // an old report without ### headings: all of it is the summary
        else if (sub === '') details.push(body)
        else if (sub === 'Summary') r.summary = body
        else if (sub === 'How to check it yourself') r.howToCheck = body
        else if (sub === 'Details') details.unshift(body)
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

// The decision view's buttons are ACTIONS. Retry and Finish show only on the cards they apply to. Start and Cancel are
// the board row's buttons (ROW_ACTIONS): the same confirm, run and read-again, without the view.
export type Action = 'approve' | 'sendBack' | 'note' | 'retry' | 'finish' | 'start' | 'cancel'
export const ACTIONS: Action[] = ['approve', 'sendBack', 'note', 'retry', 'finish']
export const ROW_ACTIONS: Action[] = ['start', 'cancel']
export const LABELS: Record<Action, string> = {
  approve: '承認', sendBack: '差し戻し', note: 'メモ', retry: 'もう一度', finish: '完了にする', start: '始める', cancel: '取り消す',
}
// The only commands the extension runs for these: the id is checked before it gets here (validId in decide.ts).
const ARGS: Record<Action, (id: string) => string[]> = {
  approve: id => ['merge', id], sendBack: id => ['send-back', id, '-'], note: id => ['comment', id, '-'],
  retry: id => ['start', id], start: id => ['start', id], finish: id => ['done', id], cancel: id => ['done', id],
}
// The arguments after `task`. The text, when there is one, goes on stdin (`-`).
export const argsOf = (action: Action, id: string): string[] => ARGS[action](id)
// A note only adds a comment; the others change the card, so they ask first.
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
    : action === 'finish' ? `${t} を完了にしますか?` : action === 'cancel' ? `${t} を取り消しますか?`
    : `${t} を${LABELS[action]}しますか?`
}
export const yesOf = (action: Action): string => action === 'retry' ? 'もう一度動かす'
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
// Whether the view draws the button at all: Retry and Finish only where they apply, the others always (disabled if not).
export const shows = (action: Action, status: string, pr: string): boolean =>
  (action !== 'retry' && action !== 'finish') || applies(action, status, pr)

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
// The cards whose row has the decide button: those waiting on a person.
export const DECIDE = ['In review', 'wait for merge', 'Blocked']
export const decidable = (status: string): boolean => DECIDE.includes(base(status))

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
