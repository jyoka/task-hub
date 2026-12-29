// The decision view's data and page, without `vscode`: the report split as task-gpui splits it (the same cases as
// gpui/src/report.rs's tests), `task show --json` read, which actions a status allows, the ticks, and the page.
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  ACTIONS, ROW_ACTIONS, applies, nextCard, nextToDecide, opensDecision, shows, startNote, argsOf, asTicks, commandLine, confirms, decidable, parseReport, parseShow, prIn, prStays, takesText, tickedOf,
  withTick,
} from '../src/report.ts'
import type { Action } from '../src/report.ts'
import { clean, markdownOf, page } from '../src/page.ts'

const NEW = `<!-- task-hub report -->

## Report

### Summary

- Decide: should an empty name block saving? Today it does.
- People filling in the signup form now see which field is missing.

### How to check it yourself

1. Open the signup page, leave the name empty and press Send: a red line under Name says it is required

### Details

\`forms/signup.py\`: added the check.

\`\`\`markdown
## Blocked
not a real heading: inside a fence
\`\`\`

## Please review

- \`forms/signup.py\` \`validate\`: the empty-name rule.
  - It also trims spaces.
- The error text is English only.

- Learning route:
  - Question: how is a missing field found?
  - Entry point: \`forms/signup.py\` \`validate\`

## Automated review

<!-- task-hub review: {"verdict": "needs changes", "blocking": 2, "minor": 1, "mode": "goldfish", "attempt": 1, "scope": "full"} -->
Verdict: needs changes

Two findings.

PR: https://github.com/you/app/pull/41
`

test('レポートを分ける: 今の形(Summary、How to check、Details、Please review、Learning route、判定、PR)', () => {
  const r = parseReport(NEW)
  assert.equal(r.blocked, '')
  assert.match(r.summary, /^- Decide: should an empty name/)
  assert.match(r.howToCheck, /^1\. Open the signup page/)
  assert.ok(r.details.includes('added the check') && r.details.includes('## Blocked\nnot a real heading'))
  assert.deepEqual(r.review, ['`forms/signup.py` `validate`: the empty-name rule.\n\n- It also trims spaces.',
    'The error text is English only.'])
  assert.match(r.learningRoute, /^- Question: how is a missing field found\?/)
  assert.deepEqual(r.verdict, { verdict: 'needs changes', blocking: 2, minor: 1, mode: 'goldfish', attempt: 1 })
  assert.ok(r.automatedReview.includes('Two findings.'))
  assert.equal(r.pr, 'https://github.com/you/app/pull/41')
  assert.deepEqual(parseReport(NEW.replace(/\n/g, '\r\n')), r) // Windows line ends
})

test('レポートを分ける: How to check のない形、### のない古い形と Verdict の行', () => {
  let r = parseReport('<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- What you did: x\n\n### Details\n\nd\n\n## Please review\n\n- one\n')
  assert.deepEqual([r.summary, r.howToCheck, r.details, r.learningRoute], ['- What you did: x', '', 'd', ''])
  assert.deepEqual(r.review, ['one'])
  r = parseReport('<!-- task-hub report -->\n\n## Report\n\nDid the thing.\nAll tests pass.\n\n## Please review\n\nCheck a.py.\n\nCheck b.py.\n\n## Automated review\n\nVerdict: pass\n\nPR: https://x/pull/1')
  assert.equal(r.summary, 'Did the thing.\nAll tests pass.')
  assert.deepEqual([r.howToCheck, r.details], ['', ''])
  assert.deepEqual(r.review, ['Check a.py.', 'Check b.py.'])
  assert.deepEqual(r.verdict, { verdict: 'pass', mode: '' })
  assert.equal(r.pr, 'https://x/pull/1')
})

test('レポートを分ける: task-hub が止めたとき(Blocked だけ)と、エージェントの Blocked のあとのレポート', () => {
  let r = parseReport('<!-- task-hub report -->\n\n## Blocked\n\nagent exited without a report (exit 1), see `task log 25`\n')
  assert.deepEqual(r, { blocked: 'agent exited without a report (exit 1), see `task log 25`', summary: '', howToCheck: '',
    details: '', review: [], learningRoute: '', automatedReview: '', pr: '' })
  r = parseReport('<!-- task-hub report -->\n\n## Blocked\n\nNeed the Stripe test key.\n\n## Report\n\n### Summary\n\n- Stopped.\n\n## Please review\n\n- nothing\n\nPR: https://x/pull/2\n')
  assert.deepEqual([r.blocked, r.summary, r.pr], ['Need the Stripe test key.', '- Stopped.', 'https://x/pull/2'])
  // a "PR:" line that is not the last one is the agent's own text
  assert.equal(parseReport('<!-- task-hub report -->\n\n## Report\n\nPR: mine\n\nmore').pr, '')
  assert.equal(parseReport('').summary, '')
})

test('レポートを分ける: 日本語、入れ子、知らない見出しは Details へ', () => {
  const r = parseReport('<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- 保存の前に、必須の欄を確かめるようにした。\n\n### How to check it yourself\n\n1. 申し込みの画面で名前を空にして送る: 「名前は必須です」と赤く出る\n\n### Details\n\n`フォーム.py` を直した。\n\n## Please review\n\n- 空の名前を誤りにするかどうか(今は誤り)\n  - 空白だけの名前も同じ\n- Learning route:\n  - Question: 欠けた欄はどう見つかるか\n\n## Automated review\n\n<!-- task-hub review: {"verdict": "pass", "blocking": 0, "minor": 3, "mode": "agent", "attempt": 2} -->\nVerdict: pass\n')
  assert.equal(r.summary, '- 保存の前に、必須の欄を確かめるようにした。')
  assert.equal(r.howToCheck, '1. 申し込みの画面で名前を空にして送る: 「名前は必須です」と赤く出る')
  assert.equal(r.details, '`フォーム.py` を直した。')
  assert.deepEqual(r.review, ['空の名前を誤りにするかどうか(今は誤り)\n\n- 空白だけの名前も同じ'])
  assert.equal(r.learningRoute, '- Question: 欠けた欄はどう見つかるか')
  assert.deepEqual([r.verdict?.blocking, r.verdict?.minor, r.verdict?.attempt], [0, 3, 2])
  assert.equal(parseReport('<!-- task-hub report -->\n\n## Report\n\n### Summary\n\n- s\n\n### Notes\n\nn\n\n## Extra\n\ne\n').details,
    '#### Notes\n\nn\n\n#### Extra\n\ne')
})

test('レポートを分ける: 決まりにない ## の見出しがあっても、本文が欠けない', () => {
  // as an older task-hub, or its own stop, wrote it: the agent's headings at the level of the sections
  const r = parseReport(['<!-- task-hub report -->', '## Report', '### Summary', '- s', '### Details',
    '````markdown', '## Please review', '```', '## Blocked', '```', '````', '1. ```sh', '   run', '   ```', '- see: ```sh', '  ## Report', '  ```',
    '## 1. What and why', 'memo one', '## Summary', 'memo two', '## Report', 'again',
    '## Please review', '- a', '```', '## Report', 'in the fence', '```', '- b', '## Afterword', 'memo last',
    '## Automated review', 'Verdict: pass', '## Suggested instructions', 'fix it', 'PR: https://x/pull/3'].join('\n'))
  assert.equal(r.blocked, '')
  assert.equal(r.summary, '- s')
  for (const kept of ['## Please review\n```\n## Blocked\n```\n````', 'run', '#### 1. What and why\n\nmemo one',
    '#### Summary\n\nmemo two', '#### Report\n\nagain', '#### Suggested instructions\n\nfix it']) {
    assert.ok(r.details.includes(kept), kept)
  }
  assert.equal(r.review.length, 2)
  assert.ok(r.review[0]!.includes('## Report\nin the fence'))
  assert.ok(r.review[1]!.startsWith('b') && r.review[1]!.includes('### Afterword\n\nmemo last'))
  assert.deepEqual([r.verdict?.verdict, r.pr], ['pass', 'https://x/pull/3'])
})

test('レポートを分ける: 閉じていないコードの囲みは、あとの節を隠さない。目印と最初の節の間の文も残す', () => {
  const r = parseReport('<!-- task-hub report -->\n\nbefore\n\n## Report\n\n```\ncode\n\n## Please review\n\n- r')
  assert.deepEqual([r.summary, r.review, r.details], ['```\ncode', ['r'], 'before'])
  assert.equal(parseReport('<!-- task-hub report -->\n\n## Report\n\none\n\n### \n\ntwo').summary, 'one\n\ntwo') // an empty heading
})

const SHOW = {
  task: { id: '12', title: 'Add hello', status: 'In review', repo: 'you/app', base: 'main', agent: 'claude',
    url: 'https://github.com/you/tasks/issues/12', pr: 'https://github.com/you/app/pull/41', waits_for: '' },
  body: 'Say hello.', report: NEW, reported: '2026-11-03T00:00:00Z',
  comments: [
    { author: 'you', createdAt: '2026-11-01T00:00:00Z', body: '<!-- task-hub report -->\n\n## Blocked\n\nold' },
    { author: '', createdAt: '2026-11-02T00:00:00Z', body: 'Please add the key.' },
    { author: 'you', createdAt: '2026-11-03T00:00:00Z', body: NEW },
  ],
}

test('task show --json を読む: カード、レポート、コメントの種類。古い task と失敗は理由に', () => {
  const s = parseShow(0, JSON.stringify(SHOW))
  assert.ok(!('reason' in s))
  assert.deepEqual(s.task, { id: '12', title: 'Add hello', status: 'In review', repo: 'you/app', base: 'main',
    agent: 'claude', url: 'https://github.com/you/tasks/issues/12', pr: 'https://github.com/you/app/pull/41', waitsFor: '' })
  assert.deepEqual(s.comments.map(c => c.kind), ['report', 'human', 'report'])
  assert.equal(s.reported, '2026-11-03T00:00:00Z')
  assert.deepEqual(parseShow(2, 'error: unknown flag --json for `show`\nhelp: usage: task show <id> [--full | --digest]\n'),
    { reason: 'インストールされている task が古く、task show --json を知りません。`task update` で更新してください', old: true })
  assert.deepEqual(parseShow(1, 'error: task 99 not found on the board\n'), { reason: 'task 99 not found on the board' })
  assert.deepEqual(parseShow(1, ''), { reason: 'task show が終了コード 1 で終わりました' })
  assert.deepEqual(parseShow(0, 'task:\n  id: 12\n'), { reason: 'task show --json の出力が JSON ではありません' })
  assert.deepEqual(parseShow(0, '{"body": "x"}'), { reason: 'task show --json の出力にカードがありません' })
})

test('task show --json --files を読む: 欄がない、読めない形、読めなかった理由、一部だけの一覧', () => {
  const read = (pr_files: unknown) => {
    const s = parseShow(0, JSON.stringify({ ...SHOW, pr_files }))
    assert.ok(!('reason' in s))
    return s.prFiles
  }
  const whole = { pr: 'https://github.com/you/app/pull/41', additions: 120, deletions: 40, changed: 1, truncated: false, error: '',
    files: [{ path: 'a.py', additions: 120, deletions: 40 }] }
  const { pr: _, ...kept } = whole
  assert.deepEqual(read(whole), kept)
  for (const none of [undefined, null, [], 'x', {}, { ...whole, changed: -1 }]) assert.equal(read(none), undefined)
  assert.equal(read({ error: 'HTTP 502' })?.error, 'HTTP 502') // whatever else is missing
  assert.equal(read({ ...whole, truncated: true, changed: 250 })?.truncated, true)
  // a file it cannot read is left out, and the list then says that it is not all of them
  const broken = read({ ...whole, changed: 2, files: [...whole.files, { path: 'b.py' }] })
  assert.deepEqual([broken?.files, broken?.truncated], [whole.files, true])
})

test('操作: 引数、確かめ、文、どの列で使えるか(task send-back と同じ列)', () => {
  const all: Action[] = ['approve', 'sendBack', 'note', 'retry', 'finish', 'start', 'cancel']
  assert.deepEqual([...new Set([...ACTIONS, ...ROW_ACTIONS])].sort(), [...all].sort())
  assert.deepEqual(all.map(a => argsOf(a, '12')), [['merge', '12'], ['send-back', '12', '-'], ['comment', '12', '-'],
    ['start', '12'], ['done', '12'], ['start', '12'], ['done', '12']])
  assert.deepEqual(all.map(confirms), [true, true, false, true, true, true, true])
  assert.deepEqual(all.map(takesText), [false, true, true, false, false, false, false])
  assert.equal(commandLine('sendBack', '12'), 'task send-back 12 - < コメント欄')
  assert.equal(commandLine('retry', '12'), 'task start 12')
  const pr = 'https://github.com/you/app/pull/41'
  // approve, sendBack, note, retry, finish, start, cancel
  const table = ['In review', 'wait for merge', 'Blocked', 'Blocked', 'In review', 'In progress › agent', 'Ready', 'Backlog']
    .map((status, i) => [status, ...all.map(a => applies(a, status, i === 3 || i === 4 ? '' : pr))])
  assert.deepEqual(table, [
    ['In review', true, true, true, false, false, false, false],
    ['wait for merge', false, true, true, false, false, false, false],
    ['Blocked', true, true, true, true, false, false, true],
    ['Blocked', false, true, true, true, false, false, true], // a research card: no PR to merge
    ['In review', false, true, true, false, true, false, false], // no PR: Finish
    ['In progress › agent', false, false, true, false, false, false, false],
    ['Ready', false, false, true, false, false, false, false],
    ['Backlog', false, false, true, false, false, true, true]])
  assert.deepEqual(['In review', 'wait for merge', 'Blocked', 'In review › merging', 'In progress', 'Ready'].map(decidable),
    [true, true, true, true, false, false])
  assert.deepEqual(['retry', 'finish', 'approve'].map(a => shows(a as Action, 'In review', pr)), [false, false, true])
})

test('取り消す: カードの PR は events.jsonl の最後のもの。revert の PR、ほかのカード、壊れた行は数えない', () => {
  const url = (n: number) => `https://github.com/you/app/pull/${n}`
  const events = [{ id: '12', event: 'In review', digest: { pr: url(40) } }, { id: '12', event: 'Blocked', pr: url(41) },
    { id: '12', event: 'In progress' }, { id: '12', event: 'reverted', pr: url(50) }, { id: '13', event: 'Blocked', pr: url(60) },
    { id: '12', event: 'Blocked', pr: 'not a url' }].map(e => JSON.stringify(e)).join('\n') + '\n{"id": "12", "pr'
  assert.equal(prIn(events, '12'), url(41))
  assert.equal(prIn(events, '14'), '')
  assert.match(prStays('Backlog', url(41)), /^PR #41 は閉じません/) // moved back to Backlog after a run
  assert.equal(prStays('Backlog', ''), '')
  assert.match(prStays('Blocked', ''), /^PR があれば、閉じずに残ります/)
})

// The same cases as gpui/src/data.rs's tests of next_to_decide.
test('次のカード: 今の次の判断を待つカード。最後のあとは先頭へ。ほかになければなし', () => {
  const needs = [true, true, true, false, true]
  assert.equal(nextToDecide(needs, 0), 1)
  assert.equal(nextToDecide(needs, 2), 4, 'the one between does not wait')
  assert.equal(nextToDecide(needs, 4), 0, 'round to the top')
  assert.equal(nextToDecide(needs, 3), 4, 'from a card not to decide (Backlog)')
  assert.equal(nextToDecide([false, true, false], 1), undefined, 'only the card itself')
  assert.equal(nextToDecide([false, false], 0), undefined)
  assert.equal(nextToDecide([], undefined), undefined)
  assert.equal(nextToDecide([false, true, true], undefined), 1, 'the card left the board: the first from the top')
})

test('次のカード: 並びは操作を始めたときのボード、Status は今のボードで決める。新しいカードはそのあと', () => {
  const now = [{ id: '9', status: 'In review' }, { id: '3', status: 'Blocked' }, { id: '1', status: 'wait for merge' }, { id: '2', status: 'Ready' }]
  const waits = (c: { status: string }) => decidable(c.status)
  assert.equal(nextCard(['1', '2', '3'], now, '1', waits), '3', '2 waits no more')
  assert.equal(nextCard(['1', '2', '3'], now, '3', waits), '9', 'the new one comes after those shown')
  assert.equal(nextCard(['1', '2', '3'], now, '9', waits), '1')
  assert.equal(nextCard(['1'], [{ id: '1', status: 'Blocked' }], '1', waits), undefined)
  assert.equal(nextCard(['1', '2'], [], '1', waits), undefined)
})

test('判断の画面のボタン: 列ごとに出すもの', () => {
  const shown = (status: string) => ACTIONS.filter(a => shows(a, status, 'https://github.com/you/app/pull/1'))
  assert.deepEqual(shown('Backlog'), ['start', 'note'])
  assert.deepEqual([shown('Ready'), shown('In progress › agent'), shown('Done')], [['note'], ['note'], ['note']])
  assert.deepEqual(shown('Blocked'), ['approve', 'sendBack', 'note', 'retry'])
  assert.deepEqual(shown('wait for merge'), ['approve', 'sendBack', 'note'])
  assert.deepEqual(['Backlog', 'In review', 'wait for merge', 'Blocked', 'Ready', 'In progress', 'Done'].map(opensDecision),
    [true, true, true, true, false, false, false])
})

test('始める: task start の出力から、始まったかどうかを 1 行で言う', () => {
  assert.equal(startNote('task:\n  id: 5\n  status: In progress\n'), '始まりました')
  assert.equal(startNote('task:\n  status: Ready\n  waits_for: #3, #4 (it starts by itself once they are done)\n'),
    'Ready にしました。まだ始まっていません(待ち: #3, #4)')
  assert.match(startNote('task:\n  status: Ready\n'), /まだ始まっていません/)
  assert.match(startNote('task: #5 already Ready (no-op)\n'), /何も変えていません/)
  assert.equal(startNote(''), '')
})

test('チェック: カードごとに最新のレポートの分だけ、文で覚える。新しいレポートは何もない状態から', () => {
  let all = asTicks(undefined)
  assert.deepEqual(tickedOf(all, '12', 't1'), [])
  all = withTick(all, '12', 't1', 'one', true)
  all = withTick(all, '12', 't1', '二つ目', true)
  all = withTick(all, '13', 't9', 'other', true)
  assert.deepEqual(tickedOf(all, '12', 't1'), ['one', '二つ目'])
  all = withTick(all, '12', 't1', 'one', false)
  assert.deepEqual(tickedOf(all, '12', 't1'), ['二つ目'])
  assert.deepEqual(tickedOf(all, '12', 't2'), [], 'a newer report starts unticked')
  all = withTick(all, '12', 't2', 'three', true)
  assert.deepEqual(all['12'], { reported: 't2', ticked: ['three'] }, 'the older report\'s ticks are replaced')
  assert.deepEqual(tickedOf(all, '13', 't9'), ['other'], 'other tasks are kept')
  assert.deepEqual(asTicks({ 12: { reported: 't', ticked: ['a', 3] }, 13: 'broken', 14: { ticked: [] } }),
    { 12: { reported: 't', ticked: ['a'] } }, 'what is not one reads as nothing')
})

const ASSETS = { csp: 'vscode-webview://x', nonce: 'n0nce', script: 'vscode-webview://x/decide.js', style: 'vscode-webview://x/decide.css' }

test('画面: task-gpui の順、チェック、畳んだ部分、使えないボタンは押せない、CSP は同梱のものだけ', () => {
  const shown = parseShow(0, JSON.stringify(SHOW))
  assert.ok(!('reason' in shown))
  const report = parseReport(shown.report)
  const pieces = markdownOf(shown, report)
  assert.ok(pieces.includes('Please add the key.') && !pieces.includes(NEW), 'the latest report is shown in parts, not again as a comment')
  const html = page({ shown, report, ticked: ['The error text is English only.'], draft: '下書き <b>', readAt: '10:05', busy: false },
    md => `<p>${md.length}</p>`, ASSETS)
  const at = (s: string) => html.indexOf(s)
  const order = ['自動レビュー', '<h2>Summary', '<h2>How to check it yourself', '<h2>Please review', '<summary>Details',
    '<summary>Learning route', '<summary>Automated review', '<summary>コメント 2 件', '<textarea']
  assert.deepEqual(order.map(at).filter(i => i >= 0).length, order.length)
  assert.deepEqual([...order.map(at)].sort((a, b) => a - b), order.map(at), 'in task-gpui\'s order')
  assert.match(html, /<strong>needs changes<\/strong> · blocking 2 · minor 1 \(goldfish、1 回目\)/)
  assert.match(html, /<input type="checkbox" data-item="0">/)
  assert.match(html, /<input type="checkbox" data-item="1" checked>/)
  assert.match(html, /<textarea[^>]*>下書き &lt;b&gt;<\/textarea>/)
  assert.match(html, /<a href="https:\/\/github\.com\/you\/app\/pull\/41">PR<\/a>/)
  assert.match(html, /content="default-src 'none'; img-src https: data: vscode-webview:\/\/x; style-src vscode-webview:\/\/x; font-src vscode-webview:\/\/x; script-src 'nonce-n0nce';"/)
  assert.match(html, /<script nonce="n0nce" src="vscode-webview:\/\/x\/decide\.js"><\/script>/)
  assert.equal((html.match(/<script/g) ?? []).length, 1)
  assert.match(html, /data-act="approve" data-off="">/)
  // wait for merge: approved already, so Approve cannot be pressed and says why
  const waiting = { ...shown, task: { ...shown.task, status: 'wait for merge' } }
  const w = page({ shown: waiting, report, ticked: [], draft: '', readAt: '10:05', busy: false }, md => md, ASSETS)
  assert.match(w, /data-act="approve" data-off="1" disabled title="PR のある In review か Blocked/)
  assert.match(w, /data-act="sendBack" data-off="">/)
  // while an action runs, nothing can be pressed
  const busy = page({ shown, report, ticked: [], draft: '', readAt: '10:05', busy: true, result: { kind: 'busy', text: 'task merge 12' } }, md => md, ASSETS)
  assert.equal((busy.match(/data-act="\w+" data-off="" disabled/g) ?? []).length, 3)
  assert.match(busy, /<textarea[^>]* readonly /)
  assert.doesNotMatch(html, /<textarea[^>]* readonly /)
  assert.match(busy, /class="result busy"><span class="kind">実行中<\/span><pre>task merge 12<\/pre>/)
  // no report yet
  const none = page({ shown: { ...shown, report: '', reported: '' }, report: parseReport(''), ticked: [], draft: '',
    readAt: '10:05', busy: false }, md => md, ASSETS)
  assert.match(none, /まだレポートがありません/)
})

test('画面: コメントの HTML から、スクリプト、フォーム、枠、on 属性、javascript: のリンクを除く', () => {
  const dirty = '<p onclick="x()">a</p><script>alert(1)</script><iframe src="https://e"></iframe><form action="https://e"><input></form>' +
    '<a href="javascript:alert(1)">l</a><a href="https://ok">ok</a><img src="https://i/x.png" onerror="y()"><meta http-equiv="refresh" content="0">'
  assert.equal(clean(dirty), '<p>a</p><a>l</a><a href="https://ok">ok</a><img src="https://i/x.png">')
})
