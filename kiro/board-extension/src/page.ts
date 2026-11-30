// The decision view's HTML, without `vscode`: src/decide.ts gives it what `task show --json` printed, split, and the
// Markdown already turned into HTML (by the IDE's Markdown extension, else shown as text). The page loads only the
// script and style shipped in media/ (CSP); its links go through the extension, which opens https ones in the browser.
import type { Action, Report, Shown } from './report.ts'
import { ACTIONS, LABELS, applies, takesText } from './report.ts'

export type Result = { kind: 'done' | 'failed' | 'notrun' | 'busy'; text: string }
export type Page = {
  shown: Shown; report: Report; ticked: string[]; draft: string; readAt: string; result?: Result; busy: boolean
}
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

// Every piece of Markdown the page shows, so decide.ts can render them all before building it.
export const markdownOf = (shown: Shown, r: Report): string[] => [
  r.blocked, r.summary, r.howToCheck, ...r.review, r.details, r.learningRoute, r.automatedReview,
  ...shown.comments.filter(c => c.body !== shown.report).map(c => c.body),
].filter(s => s.trim() !== '')

const section = (title: string, body: string, cls = ''): string =>
  body === '' ? '' : `<section class="${cls}"><h2>${esc(title)}</h2>${body}</section>`
const fold = (title: string, body: string): string =>
  body === '' ? '' : `<details><summary>${esc(title)}</summary><div class="fold">${body}</div></details>`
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

const WHY_NOT: Record<Action, string> = {
  approve: 'PR のある In review か Blocked のカードだけ承認できます',
  sendBack: 'In review、wait for merge、Blocked のカードだけ差し戻せます',
  note: '',
}

const resultLine = (r: Result | undefined): string => !r ? '<div id="result" class="result"></div>'
  : `<div id="result" class="result ${r.kind}"><span class="kind">${esc({ done: '済み', failed: '失敗', notrun: '動かしていません',
    busy: '実行中' }[r.kind])}</span><pre>${esc(r.text)}</pre></div>`

export const page = (p: Page, render: Render, a: Assets): string => {
  const { shown, report: r } = p
  const t = shown.task
  const md = (s: string): string => s.trim() === '' ? '' : `<div class="md">${clean(render(s))}</div>`
  const head = `<header>
<h1>#${esc(t.id)} ${esc(t.title)}</h1>
<p class="meta"><span class="status">${esc(t.status)}</span>${t.repo ? ` · ${esc(t.repo)}` : ''}${t.waitsFor ? ` · 待ち: ${esc(t.waitsFor)}` : ''} · ${esc(p.readAt)} に読んだ</p>
<p class="links">${[link(t.url, 'Issue'), link(t.pr || r.pr, 'PR')].filter(s => s).join(' · ')}
<span class="tools"><button data-cmd="reload" title="task show をもう一度">読み直す</button><button data-cmd="goal">Goal</button><button data-cmd="changes">変更</button><button data-cmd="log">ログ</button></span></p>
${verdictLine(r)}
</header>`
  const review = r.review.length === 0 ? '' : `<ul class="checks">${r.review.map((item, i) =>
    `<li><label><input type="checkbox" data-item="${i}"${p.ticked.includes(item) ? ' checked' : ''}><div class="md">${clean(render(item))}</div></label></li>`).join('')}</ul>`
  const others = shown.comments.filter(c => c.body !== shown.report)
  const comments = others.map(c => `<article class="comment ${c.kind}"><p class="who">${esc(c.author || '?')} · ${esc(c.createdAt)}${c.kind === 'human' ? '' : ` · ${c.kind === 'report' ? '前のレポート' : 'replanner'}`}</p>${md(c.body)}</article>`).join('')
  const body = shown.report === ''
    ? `<section class="empty"><p>まだレポートがありません。Issue のコメントは下にあります。</p></section>`
    : [section('Blocked', md(r.blocked), 'blocked'), section('Summary', md(r.summary)),
      section('How to check it yourself', md(r.howToCheck)), section('Please review', review)].join('\n')
  const buttons = ACTIONS.map(act => {
    const ok = applies(act, t.status, t.pr || r.pr)
    return `<button class="act ${act}" data-act="${act}" data-off="${ok ? '' : '1'}"${ok && !p.busy ? '' : ' disabled'}${ok ? '' : ` title="${esc(WHY_NOT[act])}"`}>${esc(LABELS[act])}</button>`
  }).join('')
  const needText = ACTIONS.filter(takesText).map(act => LABELS[act]).join('と')
  return `<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src https: data: ${a.csp}; style-src ${a.csp}; font-src ${a.csp}; script-src 'nonce-${a.nonce}';">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="stylesheet" href="${esc(a.style)}">
<title>#${esc(t.id)} 判断</title>
</head>
<body>
${head}
<main>
${body}
${fold('Details', md(r.details))}${fold('Learning route', md(r.learningRoute))}${fold('Automated review', md(r.automatedReview))}${fold(`コメント ${others.length} 件`, comments)}
</main>
<footer>
<textarea id="box" rows="4" placeholder="${esc(needText)}の文(Issue にあなたのコメントとして残ります)">${esc(p.draft)}</textarea>
<div class="buttons">${buttons}</div>
${resultLine(p.result)}
</footer>
<script nonce="${a.nonce}" src="${esc(a.script)}"></script>
</body>
</html>`
}

// Before `task show` answers, and when it fails.
export const notice = (title: string, text: string, a: Assets, retry: boolean): string => `<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src ${a.csp}; script-src 'nonce-${a.nonce}';">
<link rel="stylesheet" href="${esc(a.style)}">
<title>${esc(title)}</title>
</head>
<body>
<header><h1>${esc(title)}</h1></header>
<p class="notice">${esc(text)}</p>
${retry ? '<p><button data-cmd="reload">読み直す</button></p>' : ''}
<script nonce="${a.nonce}" src="${esc(a.script)}"></script>
</body>
</html>`
