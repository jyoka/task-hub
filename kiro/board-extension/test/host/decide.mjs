// The decision view in a real window: check.mjs starts the IDE as a user would (no extension tests: those refuse every
// modal), and this looks at it and presses keys and the mouse through the DevTools protocol (cdp.mjs). It fails if the page
// is not the stand-in board, before anything is pressed. The times are printed, against docs/architecture/designs/
// board-extension-parity.md's goals. The input is trusted, but made by DevTools: it is not an input method, and macOS
// does not see it.
import { appendFileSync, existsSync, mkdirSync, readFileSync, rmSync, statSync, utimesSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

import { connect, sleep, until } from './cdp.mjs'

const GOAL_MS = 300 // a card there is a copy of; the next card after an action
const BOARD_MS = 3000 // the board, after a file changed
const SHOW_S = 1.2 // how long the stand-in's `task show` takes, once the cards were read ahead

// ---------- the stand-in board ----------

const CARDS = [
  ['900', 'Demo task', 'In progress'], ['910', 'Host check A', 'In review'], ['911', 'Host check B', 'Blocked'],
  ['912', 'Host check C', 'In review'], ['913', 'Host check goal', 'Backlog'], ['914', 'Host check ready', 'Ready'],
]
const list = (moved = {}) => {
  const rows = CARDS.map(([id, title, status]) => `  "${id}",${title},${moved[id] ?? status},jyoka/demo,claude,""`)
  return `counts: In review=2, Blocked=1\ntasks[${rows.length}]{id,title,status,repo,agent,waits_for}:\n${rows.join('\n')}\n`
}
const long = Array.from({ length: 80 }, (_, i) => `Line ${i} of the details.`).join('\n\n')
const report = (id, status) => `<!-- task-hub report -->\n\n${status === 'Blocked' ? '## Blocked\n\nWhich one?\n\n' : ''}## Report\n\n` +
  `### Summary\n\n- Made **card ${id}** work.\n\n### How to check it yourself\n\n1. Open it: it opens\n\n### Details\n\n${long}\n\n` +
  '## Please review\n\n- first item\n- second item\n'

// What the stand-in `task` (check.mjs) prints, in `fake`; what it noted there before is gone.
export const writeCards = fake => {
  rmSync(fake, { recursive: true, force: true })
  mkdirSync(fake)
  writeFileSync(join(fake, 'list'), list())
  writeFileSync(join(fake, 'show-delay'), '0')
  for (const [id, title, status] of CARDS) {
    const reviewed = status === 'In review' || status === 'Blocked'
    writeFileSync(join(fake, `show-${id}.json`), JSON.stringify({ task: { id, title, status, repo: 'jyoka/demo', base: 'main',
      agent: 'claude', url: `https://github.com/jyoka/tasks/issues/${id}`, pr: reviewed ? `https://github.com/jyoka/demo/pull/${id}` : '',
      waits_for: '' }, body: `### Goal\n\nMake **demo** ${id} work.`, report: reviewed ? report(id, status) : '',
    reported: reviewed ? '2026-11-30T00:00:00Z' : '', comments: [{ author: 'someone', createdAt: '2026-11-30T00:00:00Z', body: `Comment on ${id}.` }],
    ...(reviewed ? { pr_files: { pr: '', additions: 120, deletions: 40, changed: 2, truncated: false, error: '',
      files: [{ path: 'src/a.ts', additions: 100, deletions: 40 }, { path: 'src/b.ts', additions: 20, deletions: 0 }] } } : {}) }))
  }
}

// ---------- the checks ----------

const KEY = { Enter: ['Enter', 13, '\r'], Escape: ['Escape', 27], ArrowDown: ['ArrowDown', 40], '?': ['Slash', 191, '?'] }

export const decide = async ({ user, home, check, shots }) => {
  const time = (name, ms, goal) => console.log(`time ${ms} ms (goal ${goal}${ms > goal ? ', OVER' : ''}): ${name}`)
  const fake = join(home, 'fake')
  const state = join(home, '.local', 'state', 'task-hub')
  const read = name => existsSync(join(fake, name)) ? readFileSync(join(fake, name), 'utf8') : ''
  const acts = () => read('acts').split('\n').filter(l => l !== '')
  const ide = await connect(user, 30_000)
  try {
    const window = await until(async () => (await ide.targets('page', 'workbench'))[0], 20_000)
    if (!window) throw new Error('no window')
    const main = window.session
    const look = expression => ide.evaluate(main, expression)
    // The window works as the one in front, wherever the user's own focus is
    await ide.send('Emulation.setFocusEmulationEnabled', { enabled: true }, main)
    const mouse = async at => {
      for (const type of ['mousePressed', 'mouseReleased']) {
        await ide.send('Input.dispatchMouseEvent', { type, ...at, button: 'left', clickCount: 1 }, main)
      }
    }
    const middle = element => look(`(() => { const e = ${element}; if (!e) return null
      const r = e.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 } })()`)
    const click = async element => {
      const at = await until(() => middle(element))
      if (!at) throw new Error(`not in the window: ${element}`)
      await mouse(at)
    }
    const press = async key => {
      const [code, windowsVirtualKeyCode, text] = KEY[key] ?? [`Key${key.toUpperCase()}`, key.toUpperCase().charCodeAt(0), key]
      await ide.send('Input.dispatchKeyEvent', { type: text ? 'keyDown' : 'rawKeyDown', key, code, windowsVirtualKeyCode, text }, main)
      await ide.send('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode }, main)
    }

    const shot = async name => { // to look at by eye: TASKHUB_HOST_SHOTS=<folder>
      if (shots) writeFileSync(join(shots, `${name}.png`), Buffer.from((await ide.send('Page.captureScreenshot', {}, main)).data, 'base64'))
    }

    // The board, and its rows by the card's number
    const ROWS = '[...document.querySelectorAll(".pane .monaco-list-row")]'
    const row = id => `${ROWS}.find(e => e.getAttribute('aria-label')?.startsWith('#${id} '))`
    const rowText = id => look(`${row(id)}?.textContent ?? ''`)
    await click('document.querySelector(\'.activitybar [aria-label*="task-hub"]\')')
    const mine = await until(async () => (await rowText('910')).includes('Host check A'), 20_000)
    check('window: the board shows the stand-in cards', mine, await look(`${ROWS}.map(e => e.textContent).join(' | ')`))
    if (!mine) return // not our board: nothing is pressed

    // The page in the tab: a Webview's own frame, and the page's inside it
    let page
    const inPage = expression => ide.evaluate(page, `((w, document) => document?.getElementById('box') ? (${expression}) : null)(
      ...[document.getElementById('active-frame')?.contentWindow].flatMap(w => [w, w?.document]))`)
    const text = () => inPage('document.body.innerText')
    const findPage = async () => {
      for (const t of await ide.targets('iframe', 'vscode-webview')) {
        const card = await ide.evaluate(t.session, 'document.getElementById("active-frame")?.contentDocument?.body?.dataset.card ?? ""').catch(() => '')
        if (card) return t.session
      }
    }
    const tabs = () => look('[...document.querySelectorAll(".editor-group-container .tab")].map(e => e.textContent.trim()).join(" | ")')
    const card = () => inPage('document.body.dataset.card')
    const readLine = () => inPage('document.querySelector(".read").textContent')
    const settled = () => until(async () => { const l = await readLine(); return l && !l.includes('読み直しています') })
    // Until the tab shows card `id`: how long after `since`, and its read line then
    const shown = async (id, since) => {
      const line = await until(async () => {
        page ??= await findPage()
        return page && await card() === id && readLine()
      }, 8000, 2)
      return { ms: Date.now() - since, line: line ?? '' }
    }
    const open = async id => {
      await until(() => middle(row(id)))
      const since = Date.now()
      await click(row(id))
      return shown(id, since)
    }

    // Opened by its row, from the copy that was read ahead, while `task show` is still running
    check('read ahead: each card to decide once', await until(() => read('shown').split('\n').filter(l => l).sort().join() === '910,911,912'), read('shown'))
    await sleep(100)
    writeFileSync(join(fake, 'show-delay'), String(SHOW_S))
    const first = await open('910')
    check('row: a click opens its card in the tab', (await tabs()).includes('#910 判断'), await tabs())
    check('copy: the first page is drawn before `task show` answers', first.line.includes('読み直しています'), first.line)
    time('a card there is a copy of, the first (the tab is made)', first.ms, GOAL_MS)
    const all = await text()
    for (const part of ['#910 Host check A', 'In review', '2 more to decide', '2 files, +120 −40', 'Summary', 'Made card 910 work.', 'How to check it yourself', 'Please review', 'second item']) {
      check(`page: ${part}`, all.includes(part), all.slice(0, 600))
    }
    check('page: Markdown is drawn', await inPage('document.querySelector(".md strong")?.textContent') === 'card 910')
    // the Markdown extensions of the IDE may put something of their own before the text
    const gap = await inPage('document.querySelector(".checks p").getBoundingClientRect().y - document.querySelector("[data-item]").getBoundingClientRect().y')
    check('page: an item is beside its checkbox, not under it', gap <= 0, `${gap} px under it`)
    const heights = await inPage(`(() => { document.body.style.width = '200px'; const all = [...document.querySelectorAll('button')].map(b => b.offsetHeight)
      document.body.style.width = ''; return all })()`)
    check('page: a button is one line in a narrow tab', Math.max(...heights) === Math.min(...heights), heights.join())
    check('page: its own style is in use', await inPage('w.getComputedStyle(document.querySelector("footer")).position') === 'sticky', await inPage('w.getComputedStyle(document.querySelector("footer")).position'))
    await shot('page')
    check('copy: drawn again once `task show` answered', await settled(), await readLine())
    for (const id of ['911', '912', '910', '911', '912']) {
      const o = await open(id)
      check(`copy: #${id} before \`task show\` answers`, o.line.includes('読み直しています'), o.line)
      time(`a card there is a copy of, #${id} in the same tab`, o.ms, GOAL_MS)
    }

    // Keys: right after the click on a row, without a click in the page
    const dialog = () => look('document.querySelector(".monaco-dialog-box")?.innerText ?? ""')
    const became = (what, ms = 3000) => until(async () => await what() === true, ms)
    const y = () => inPage('w.scrollY')
    // A key for the page, with no click in it before: the IDE gives it the focus a moment after a row, a modal or a new page
    const key = async name => {
      if (!await became(() => inPage('document.hasFocus()'))) throw new Error(`${name}: the page has not got the focus ${await look('document.activeElement.outerHTML.slice(0,200)+document.hasFocus()')} ${await ide.evaluate(page, '[document.activeElement.id, document.hasFocus()].join()')}`)
      await press(name)
    }
    const drawnBy = async name => { // a key that reads the card again: until it is drawn with what `task show` says now
      const calls = read('shown').length
      await key(name)
      await until(() => read('shown').length > calls)
      await settled()
    }
    await settled()
    check('keys: x ticks the item', await (await key('x'), became(() => inPage('document.querySelectorAll("[data-item]")[0].checked'))))
    check('keys: n goes to the next item', await (await key('n'), became(() => inPage('document.querySelectorAll(".checks > li")[1].classList.contains("at")'))))
    await key('?')
    check('keys: ? opens the list', await became(() => inPage('document.getElementById("keys").open')))
    await shot('keys')
    await key('a')
    await sleep(300)
    check('keys: a does nothing while the list is open', await dialog() === '' && await inPage('document.getElementById("keys").open'))
    await press('Escape')
    check('keys: Esc closes the list', await became(() => inPage('!document.getElementById("keys").open')))

    // Drawn again: the place and the open parts stay. Another card: from the top
    await key('d')
    check('keys: d opens Details', await became(() => inPage('document.querySelector("[data-fold=details]").open')))
    await key('j')
    await sleep(300)
    const place = await y()
    await drawnBy('r')
    await sleep(300)
    check('redraw: the place is kept', place > 100 && Math.abs(await y() - place) <= 1, `${place} → ${await y()}`)
    check('redraw: Details stays open', await inPage('document.querySelector("[data-fold=details]").open'))
    check('redraw: the tick is kept', await inPage('document.querySelectorAll("[data-item]")[0].checked'))
    await open('911')
    await sleep(300)
    check('another card: from the top, Details closed', await y() <= 1 && !await inPage('document.querySelector("[data-fold=details]").open'), await y())

    // Enter on a row of the board
    await look(`${row('911')}.closest('.monaco-list').focus()`)
    await press('ArrowDown')
    const focused = await until(() => look(`${ROWS}.find(e => e.classList.contains('focused'))?.getAttribute('aria-label')`))
    const next = /^#(\d+) /.exec(focused)?.[1]
    await press('Enter')
    check('row: Enter opens its card', next && next !== '911' && (await shown(next, Date.now())).line !== '', `${focused}: ${await card()}`)
    await settled()

    // The comment box: letters are text there; a composition as an input method makes one, but made by DevTools
    await open('912')
    await settled()
    await key('e')
    check('box: e goes to it', await became(() => inPage('document.activeElement.id === "box"')))
    for (const letter of ['a', 's', 'm']) await key(letter)
    check('box: letters are text, not actions', await became(() => inPage('document.getElementById("box").value === "asm"')) && await dialog() === '', await inPage('document.getElementById("box").value'))
    await inPage('void document.addEventListener("keydown", e => { w.lastKey = `${e.key} ${e.isComposing}` }, true)')
    await ide.send('Input.imeSetComposition', { text: 'にほん', selectionStart: 3, selectionEnd: 3 }, page)
    await ide.send('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 229 }, main)
    await until(() => inPage('w.lastKey'))
    check('box: Enter in a composition sends nothing', await inPage('w.lastKey') === 'Enter true' && await dialog() === '' && acts().length === 0, await inPage('w.lastKey'))
    await ide.send('Input.insertText', { text: '日本語' }, page)
    check('box: the composed text is in it', await became(() => inPage('document.getElementById("box").value === "asm日本語"')), await inPage('document.getElementById("box").value'))
    await press('Escape')
    check('box: Esc leaves it, with its text', await became(() => inPage('document.activeElement.id !== "box" && document.getElementById("box").value === "asm日本語"')))
    // drawn again in the middle of a composition: begun after the page says it is reading, and before that ends
    await key('r')
    await until(async () => (await readLine()).includes('読み直しています'))
    await key('e')
    await became(() => inPage('document.activeElement.id === "box"'))
    await ide.send('Input.imeSetComposition', { text: 'かな', selectionStart: 2, selectionEnd: 2 }, page)
    const composing = await inPage('document.getElementById("box").value') === 'asm日本語かな' && (await readLine()).includes('読み直しています')
    await settled()
    await became(() => inPage('document.hasFocus()'))
    check('box: drawn again in a composition, the text and the focus stay', composing && await inPage('document.getElementById("box").value') === 'asm日本語かな' &&
      await inPage('document.activeElement.id') === 'box', `${composing} ${await inPage('document.getElementById("box").value')}`)
    await press('Escape')
    const draft = await inPage('document.getElementById("box").value')
    await open('910')
    check('box: another card has its own', await inPage('document.getElementById("box").value') === '')
    await open('912')
    check('box: the text is back with its card', await inPage('document.getElementById("box").value') === draft, await inPage('document.getElementById("box").value'))
    await settled()

    // The keys' confirmation: No runs nothing
    const result = () => inPage('document.getElementById("result").innerText')
    for (const [name, line] of [['s', 'task send-back 912'], ['a', 'task merge 912']]) {
      await key(name)
      check(`confirm: ${name} asks first`, await until(async () => (await dialog()).includes(line)), await dialog())
      if (name === 's') check('confirm: s shows the text it would send', (await dialog()).includes(draft), await dialog())
      await shot(`confirm-${name}`)
      await press('Escape')
      check(`confirm: Esc runs nothing (${name})`, await until(async () => (await result())?.includes('やめました')) && await dialog() === '' && acts().length === 0, await result())
    }

    // The dialog open as long as a person reads it, then No: the page has the keys again, without a click. VS Code 1.146 gives the
    // focus back to the Webview, but mostly not to the page in it (it looks 50 ms later whether the Webview has it, and the
    // Webview tells that every 250 ms).
    const back = []
    for (const dwell of [400, 450, 500, 550]) {
      await key('a')
      await until(async () => await dialog() !== '')
      await sleep(dwell)
      await press('Escape')
      await until(async () => await dialog() === '')
      const has = await became(() => inPage('document.hasFocus()'), 1000)
      back.push(has ? 'yes' : 'no')
      if (!has) await click('document.querySelector(".editor-group-container .tab")').then(() => open('911')).then(() => open('912'))
    }
    check('confirm: the page has the focus again after No', back.every(b => b === 'yes'), back.join())

    const done = {}
    // Yes, by Enter: the next card in the same tab, before its `task show` answers
    const approve = async (id, to) => {
      writeFileSync(join(fake, 'after'), list(Object.assign(done, { [id]: 'wait for merge' })))
      const before = acts().length
      await key('a')
      await until(async () => (await dialog()).includes(`task merge ${id}`))
      await press('Enter')
      const n = await until(async () => { const c = await card(); return c && c !== id && c })
      const ms = Date.now() - statSync(join(fake, 'acts')).mtimeMs
      check(`approve: Enter runs task merge ${id}, once`, acts().length === before + 1 && acts().at(-1) === `merge ${id}`, read('acts'))
      check(`approve: then #${to} in the same tab, before \`task show\` answers`, n === to && (await tabs()).includes(`#${to} 判断`) && (await readLine()).includes('読み直しています'), `${n}, ${await tabs()}`)
      check(`approve: the line "✓ #${id} 承認: 済み" over it`, (await text()).includes(`✓ #${id} 承認: 済み`))
      time('the next card, after `task merge` ended', Math.round(ms), GOAL_MS)
    }
    await approve('912', '911')
    await shot('next')
    // with no click in between: the focus is in the page again
    await approve('911', '910')
    check('approve: the board follows', await until(async () => (await rowText('912')).includes('wait for merge'), BOARD_MS), await rowText('912'))
    await settled()

    // Backlog, to approve with its Goal; and a card that takes a note only
    await click(`${ROWS}.find(e => e.textContent.startsWith('Backlog'))`)
    await open('913')
    const backlog = await text()
    check('Backlog: the Goal, and 承認(Ready)', ['Make demo 913 work.', '承認(Ready)'].every(part => backlog.includes(part)), backlog)
    await open('914')
    check('Ready: a note only', await inPage('[...document.querySelectorAll("[data-act]")].map(b => b.dataset.act).join()') === 'note')

    // The last card to decide: the tab closes, the board and a notification say so
    writeFileSync(join(fake, 'list'), list({ ...Object.fromEntries(CARDS.map(([id]) => [id, 'Ready'])), 910: 'In review' }))
    utimesSync(join(state, 'board-cache.json'), new Date(), new Date())
    await until(async () => !(await rowText('911')).includes('wait for merge'), BOARD_MS)
    await open('910')
    await until(async () => (await text()).includes('no other card to decide'))
    await settled()
    await key('e')
    await key('z')
    await press('Escape')
    await key('m')
    check('note: m asks first', await until(async () => (await dialog()).includes('task comment 910')), await dialog())
    await press('Enter')
    check('note: sent on stdin', await until(() => acts().at(-1) === 'comment 910 -') && read('text') === 'z', `${read('acts')} ${read('text')}`)
    check('last card: the tab closes', await until(async () => !(await tabs()).includes('判断')), await tabs())
    check('last card: a notification says it is done', await until(() => look('[...document.querySelectorAll(".notifications-toasts")].some(e => e.innerText.includes("✓ #910 メモ: 済み"))')))
    await shot('last')

    // The board after a change of task-hub's files (the stand-in `task list` answers at once)
    for (const n of [1, 2, 3]) {
      writeFileSync(join(fake, 'list'), list().replaceAll('Demo task', `Changed ${n}`))
      utimesSync(join(state, 'board-cache.json'), new Date(), new Date())
      const since = Date.now()
      check(`board: change ${n} shows`, await until(async () => (await rowText('900')).includes(`Changed ${n}`), 10_000), await rowText('900'))
      time('the board, after board-cache.json changed', Date.now() - since, BOARD_MS)
      await sleep(300)
    }
    appendFileSync(join(state, 'events.jsonl'), JSON.stringify({ time: new Date().toISOString(), id: '900', title: 'Host check event',
      repo: 'jyoka/demo', event: 'In progress' }) + '\n')
    check('events: a new one shows in its view', await until(() => look(`${ROWS}.some(e => e.textContent.includes('Host check event'))`), BOARD_MS))
  } finally { ide.close() }
}
