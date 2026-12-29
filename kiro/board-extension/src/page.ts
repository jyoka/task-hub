// The decision view's HTML, without `vscode`: src/decide.ts gives it what `task show --json` printed, split, and the
// Markdown already turned into HTML (by the IDE's Markdown extension, else shown as text). The page loads only the
// script and style shipped in media/ (CSP); its links go through the extension, which opens https ones in the browser.
import type { Action, PrFiles, Report, Shown } from './report.ts'
import { ACTIONS, applies, buttonLabel, decidable, opensDecision, shows, takesText } from './report.ts'

export type Result = { kind: 'done' | 'failed' | 'notrun' | 'busy'; text: string }
// The last card's result over the card that came after it, shown for `ms` more.
export type Flash = { text: string; ms: number }
export type Page = {
  shown: Shown; report: Report; ticked: string[]; draft: string; readAt: string; result?: Result; busy: boolean
  reading?: boolean // `task show` is running again: this is what it said at readAt
  trouble?: string // why that failed: this is still what it said at readAt
  sent?: number // how often the comment box was emptied because its text was sent (media/decide.js)
  left?: string // leftText: how many other cards wait for a decision; none before the board was read
  flash?: Flash
}
export type CardLine = { status: string; repo: string; waitsFor: string }
export type Assets = { csp: string; nonce: string; script: string; style: string }
export type Render = (markdown: string) => string

export const esc = (s: string): string => s.replace(/[&<>"']/g, ch =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]!)

// What a comment's raw HTML must not bring into the page, whatever the Markdown renderer lets through: the CSP already
// stops scripts and outside loads, this keeps forms, frames and the like out too.
export const clean = (html: string): string => html
  .replace(/<(script|style|iframe|object|embed|form|template|noscript)\b[\s\S]*?<\/\1\s*>/gi, '')
  .replace(/<\/?(script|style|iframe|object|embed|form|template|noscript|meta|link|base|input|button|textarea|select)\b[^>]*>/gi, '')
  .replace(/\s(on\w+|formaction|srcdoc)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, '')
  .replace(/\s(href|src)\s*=\s*("\s*(?:javascript|vbscript|data:text):[^"]*"|'\s*(?:javascript|vbscript|data:text):[^']*')/gi, '')

// What the page shows of a card: a Backlog one (to approve) and one that takes only a note begin with the Goal (the
// Issue's body); one that takes only a note has no report sections: its last run's report is one of its comments.
const partsOf = (shown: Shown): { goal: boolean; report: boolean; comments: Shown['comments'] } => {
  const report = opensDecision(shown.task.status)
  return { goal: !decidable(shown.task.status), report,
    comments: report ? shown.comments.filter(c => c.body !== shown.report) : shown.comments }
}

// Every piece of Markdown the page shows, so decide.ts can render them all before building it.
export const markdownOf = (shown: Shown, r: Report): string[] => {
  const parts = partsOf(shown)
  return [
    ...(parts.goal ? [shown.body] : []),
    ...(parts.report ? [r.blocked, r.summary, r.howToCheck, ...r.review, r.details, r.learningRoute, r.automatedReview] : []),
    ...parts.comments.map(c => c.body),
  ].filter(s => s.trim() !== '')
}

const section = (title: string, body: string, cls = ''): string =>
  body === '' ? '' : `<section class="${cls}"><h2>${esc(title)}</h2>${body}</section>`
// `name` is what media/decide.js remembers an open one by: the title may change (the number of comments).
const fold = (name: string, title: string, body: string, open = false): string =>
  body === '' ? '' : `<details data-fold="${name}"${open ? ' open' : ''}><summary>${esc(title)}</summary><div class="fold">${body}</div></details>`
const link = (url: string, text: string): string =>
  /^https:\/\//.test(url) ? `<a href="${esc(url)}">${esc(text)}</a>` : ''

const verdictLine = (r: Report): string => {
  const v = r.verdict
  if (!v) return ''
  const counts = v.blocking !== undefined || v.minor !== undefined
    ? ` · blocking ${v.blocking ?? '?'} · minor ${v.minor ?? '?'}` : ''
  const how = [v.mode, v.attempt !== undefined ? `${v.attempt} 回目` : ''].filter(s => s !== '').join('、')
  const cls = v.verdict === 'pass' ? 'pass' : v.verdict === 'needs changes' ? 'changes' : 'other'
  return `<p class="verdict ${cls}">自動レビュー: <strong>${esc(v.verdict)}</strong>${esc(counts)}${how ? ` (${esc(how)})` : ''}</p>`
}

const cardLine = (c: CardLine): string =>
  `<p class="meta"><span class="status">${esc(c.status)}</span>${c.repo ? ` · ${esc(c.repo)}` : ''}${c.waitsFor ? ` · 待ち: ${esc(c.waitsFor)}` : ''}</p>`
// When this was read, on a line of its own that is always there, so the page does not move as it changes.
const readLine = (p: Page): string => p.trouble
  ? `<p class="read failed">${esc(p.readAt)} に読んだもの · 読み直せませんでした: ${esc(p.trouble)}</p>`
  : `<p class="read">${esc(p.readAt)} に読んだ${p.reading ? 'もの · 読み直しています' : ''}</p>`

// ---------- the PR's size and the files it changes ----------

const plusMinus = (x: { additions: number; deletions: number }): string =>
  `<span class="plus">+${x.additions}</span> <span class="minus">\u2212${x.deletions}</span>` // a minus sign, as task-gpui
// `3 files, +120 −40` in task-gpui's words, or why there is none; then, when the list under it is not all, that.
const sizeLines = (f: PrFiles | undefined): string => !f ? ''
  : f.error !== '' ? `<p class="size failed">PR の大きさを読めませんでした: ${esc(f.error)}</p>\n`
  : `<p class="size">${f.changed} ${f.changed === 1 ? 'file' : 'files'}, ${plusMinus(f)}</p>\n${f.truncated
    ? `<p class="cut">一覧は、変えたファイル ${f.changed} 個のうち最初の ${f.files.length} 個だけです</p>\n` : ''}`
const fileList = (f: PrFiles | undefined): string => !f || f.files.length === 0 ? ''
  : `<ul class="files">${f.files.map(x => `<li>${plusMinus(x)} <code>${esc(x.path)}</code></li>`).join('')}</ul>`

// ---------- the keys ----------

// What each key of the view does: the one table that the page carries as JSON (media/decide.js looks a pressed key up in
// it), that the list `?` shows and the line at the bottom are made from, and that docs/kiro-ide.md repeats
// (tests/test_docs.py reads it here, one row a line). `do` and `arg` are media/decide.js's: a message to the extension
// (act, tick, command), or something in the page itself. They are task-gpui's keys (gpui/src/keys.rs).
export type Key =
  | { key: string; do: 'act'; arg: Action } // asks first, also for a note: one letter is easily hit by mistake
  | { key: string; do: 'command'; arg: 'goal' | 'log' | 'browser' | 'reload' }
  | { key: string; do: 'fold'; arg: 'files' | 'details' | 'route' | 'comments' }
  | { key: string; do: 'scroll'; arg: 'down' | 'up' | 'page' | 'top' | 'end' }
  | { key: string; do: 'item'; arg: 'next' | 'previous' }
  | { key: string; do: 'tick' | 'box' | 'keys' }
// `short`: its word in the bottom line; without one only `?` lists it.
export type KeyRow = { keys: Key[]; does: string; short?: string }
export const KEYS: KeyRow[] = [
  { keys: [{ key: 'a', do: 'act', arg: 'approve' }, { key: 'a', do: 'act', arg: 'start' }], does: '承認(Backlog は承認(Ready))。確かめてから動かす', short: '承認' },
  { keys: [{ key: 's', do: 'act', arg: 'sendBack' }], does: 'コメント欄の文で差し戻し。確かめてから動かす', short: '差し戻し' },
  { keys: [{ key: 'm', do: 'act', arg: 'note' }], does: 'コメント欄の文をメモに残す。確かめてから動かす(ボタンは確かめない)', short: 'メモ' },
  { keys: [{ key: 'e', do: 'box' }], does: 'コメント欄に書く(Esc で出る。文は残る)', short: '書く' },
  { keys: [{ key: 'n', do: 'item', arg: 'next' }, { key: 'N', do: 'item', arg: 'previous' }], does: '次、前のチェックの項目', short: '項目' },
  { keys: [{ key: 'x', do: 'tick' }], does: 'その項目のチェックを付ける、外す', short: 'チェック' },
  { keys: [{ key: 'f', do: 'fold', arg: 'files' }], does: '変えたファイルの一覧を開く、畳む' },
  { keys: [{ key: 'd', do: 'fold', arg: 'details' }], does: 'Details を開く、畳む' },
  { keys: [{ key: 'L', do: 'fold', arg: 'route' }], does: 'Learning route を開く、畳む' },
  { keys: [{ key: 'c', do: 'fold', arg: 'comments' }], does: 'コメントを開く、畳む' },
  { keys: [{ key: 'i', do: 'command', arg: 'goal' }], does: 'Goal のタブを開く' },
  { keys: [{ key: 'l', do: 'command', arg: 'log' }], does: 'ログのタブを開く' },
  { keys: [{ key: 'b', do: 'command', arg: 'browser' }], does: 'PR(なければ Issue)をブラウザで開く' },
  { keys: [{ key: 'r', do: 'command', arg: 'reload' }], does: '読み直す' },
  { keys: [{ key: 'j', do: 'scroll', arg: 'down' }, { key: 'k', do: 'scroll', arg: 'up' }], does: '下、上へスクロール', short: 'スクロール' },
  { keys: [{ key: ' ', do: 'scroll', arg: 'page' }], does: '1 画面下へ' },
  { keys: [{ key: 'g', do: 'scroll', arg: 'top' }, { key: 'G', do: 'scroll', arg: 'end' }], does: '先頭、最後へ' },
  { keys: [{ key: '?', do: 'keys' }], does: 'キーの一覧を開く、閉じる(Esc でも閉じる)', short: 'キー' },
]
// The rows with only the keys that do something on this page; a row without any is left out.
const rowsFor = (works: (k: Key) => boolean): KeyRow[] =>
  KEYS.map(r => ({ ...r, keys: r.keys.filter(works) })).filter(r => r.keys.length > 0)
const keyNames = (r: KeyRow): string[] => [...new Set(r.keys.map(k => k.key === ' ' ? 'Space' : k.key))]
const kbd = (name: string): string => `<kbd>${esc(name)}</kbd>`
// The list, closed. It comes first in the page: its id is then its own, whatever a comment's HTML has.
const keyList = (rows: KeyRow[]): string => `<dialog id="keys" class="keys" aria-label="キーの一覧" data-keys="${esc(JSON.stringify(rows.flatMap(r => r.keys)))}">
<table>${rows.map(r => `<tr><td>${keyNames(r).map(kbd).join(' ')}</td><td>${esc(r.does)}</td></tr>`).join('')}</table>
</dialog>
`
const keyHint = (rows: KeyRow[]): string =>
  `<p class="hint">${rows.filter(r => r.short).map(r => `${keyNames(r).map(kbd).join('/')} ${esc(r.short!)}`).join(' · ')}</p>`
// What `b` opens: the card's PR, else its Issue; '' when neither is an https link.
export const browserUrl = (shown: Shown, r: Report): string =>
  [shown.task.pr || r.pr, shown.task.url].find(u => /^https:\/\//.test(u)) ?? ''

// How many other cards wait for a decision, in task-gpui's words.
export const leftText = (n: number): string => n > 0 ? `${n} more to decide` : 'no other card to decide'
const leftLine = (left: string | undefined): string => left === undefined ? '' : `<p id="left" class="left">${esc(left)}</p>\n`
// media/decide.js empties it after `ms`; its line stays, so that the page does not move under the reader.
const flashLine = (f: Flash | undefined): string =>
  f ? `<p id="flash" class="flash" role="status" data-ms="${f.ms}">${esc(f.text)}</p>\n` : ''

const WHY_NOT: Record<Action, string> = {
  approve: 'PR のある In review か Blocked のカードだけ承認できます',
  sendBack: 'In review、wait for merge、Blocked のカードだけ差し戻せます',
  note: '',
  retry: 'Blocked のカードだけもう一度動かせます',
  finish: 'PR のない In review のカードだけ完了にできます',
  start: '', cancel: '',
}

const resultLine = (r: Result | undefined): string => !r ? '<div id="result" class="result"></div>'
  : `<div id="result" class="result ${r.kind}"><span class="kind">${esc({ done: '済み', failed: '失敗', notrun: '動かしていません',
    busy: '実行中' }[r.kind])}</span><pre>${esc(r.text)}</pre></div>`

export const page = (p: Page, render: Render, a: Assets): string => {
  const { shown, report: r } = p
  const t = shown.task
  const md = (s: string): string => s.trim() === '' ? '' : `<div class="md">${clean(render(s))}</div>`
  const parts = partsOf(shown)
  const files = fileList(shown.prFiles)
  const head = `${flashLine(p.flash)}<header>
<h1>#${esc(t.id)} ${esc(t.title)}</h1>
${cardLine(t)}
${opensDecision(t.status) ? leftLine(p.left) : ''}${readLine(p)}
<p class="links">${[link(t.url, 'Issue'), link(t.pr || r.pr, 'PR')].filter(s => s).join(' · ')}
<span class="tools"><button data-cmd="reload" title="task show をもう一度">読み直す</button><button data-cmd="goal">Goal</button><button data-cmd="changes">変更</button><button data-cmd="log">ログ</button></span></p>
${parts.report ? verdictLine(r) : ''}
${sizeLines(shown.prFiles)}${fold('files', `変えたファイル ${shown.prFiles?.changed} 個`, files)}</header>`
  const review = r.review.length === 0 ? '' : `<ul class="checks">${r.review.map((item, i) =>
    `<li><label><input type="checkbox" data-item="${i}"${p.ticked.includes(item) ? ' checked' : ''}><div class="md">${clean(render(item))}</div></label></li>`).join('')}</ul>`
  const comments = parts.comments.map(c => `<article class="comment ${c.kind}"><p class="who">${esc(c.author || '?')} · ${esc(c.createdAt)}${c.kind === 'human' ? '' : ` · ${c.body === shown.report ? 'レポート' : c.kind === 'report' ? '前のレポート' : 'replanner'}`}</p>${md(c.body)}</article>`).join('')
  const goal = parts.goal ? section('Goal', md(shown.body) || '<p class="notice">本文がありません。</p>') : ''
  const body = parts.goal && (!parts.report || shown.report === '') ? '' : shown.report === ''
    ? `<section class="empty"><p>まだレポートがありません。Issue のコメントは下にあります。</p></section>`
    : [section('Blocked', md(r.blocked), 'blocked'), section('Summary', md(r.summary)),
      section('How to check it yourself', md(r.howToCheck)), section('Please review', review)].join('\n')
  const buttons = ACTIONS.filter(act => shows(act, t.status, t.pr || r.pr)).map(act => {
    const ok = applies(act, t.status, t.pr || r.pr)
    return `<button class="act ${act}" data-act="${act}" data-off="${ok ? '' : '1'}"${ok && !p.busy ? '' : ' disabled'}${ok ? '' : ` title="${esc(WHY_NOT[act])}"`}>${esc(buttonLabel(act))}</button>`
  }).join('')
  const details = md(r.details)
  const route = md(r.learningRoute)
  const rows = rowsFor(k => k.do === 'act' ? applies(k.arg, t.status, t.pr || r.pr)
    : k.do === 'item' || k.do === 'tick' ? parts.report && r.review.length > 0
    : k.do === 'fold' ? (k.arg === 'files' ? files : k.arg === 'comments' ? comments : parts.report ? { details, route }[k.arg] : '') !== ''
    : k.do === 'command' && k.arg === 'browser' ? browserUrl(shown, r) !== '' : true)
  const needText = ACTIONS.filter(act => takesText(act) && shows(act, t.status, t.pr || r.pr)).map(buttonLabel).join('と')
  return `<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src https: data: ${a.csp}; style-src ${a.csp}; font-src ${a.csp}; script-src 'nonce-${a.nonce}';">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="stylesheet" href="${esc(a.style)}">
<title>#${esc(t.id)} 判断</title>
</head>
<body data-card="${esc(t.id)}" data-reported="${esc(shown.reported)}">
${keyList(rows)}${head}
<main>
${goal}${body}
${parts.report ? fold('details', 'Details', details) + fold('route', 'Learning route', route) + fold('review', 'Automated review', md(r.automatedReview)) : ''}${fold('comments', `コメント ${parts.comments.length} 件`, comments, !parts.report)}
</main>
<footer>
<textarea id="box" rows="4" data-sent="${p.sent ?? 0}"${p.busy ? ' readonly' : ''} placeholder="${esc(needText)}の文(Issue にあなたのコメントとして残ります)">${esc(p.draft)}</textarea>
<div class="buttons">${buttons}</div>
${resultLine(p.result)}
${keyHint(rows)}
</footer>
<script nonce="${a.nonce}" src="${esc(a.script)}"></script>
</body>
</html>`
}

// Before the first `task show` of the card `id` answers, and when it fails: what the board says of the card, and `text`.
export const notice = (id: string, text: string, a: Assets, retry: boolean, card?: CardLine & { title: string }, flash?: Flash): string => {
  const title = card ? `#${id} ${card.title}` : `#${id} 判断`
  return `<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${a.csp}; script-src 'nonce-${a.nonce}';">
<link rel="stylesheet" href="${esc(a.style)}">
<title>${esc(title)}</title>
</head>
<body data-card="${esc(id)}">
${flashLine(flash)}<header><h1>${esc(title)}</h1>${card ? cardLine(card) : ''}</header>
<p class="notice">${esc(text)}</p>
${retry ? '<p><button data-cmd="reload">読み直す</button></p>' : ''}
<script nonce="${a.nonce}" src="${esc(a.script)}"></script>
</body>
</html>`
}
