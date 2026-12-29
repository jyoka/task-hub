// The decision view's script, loaded by the page src/page.ts writes (the CSP lets in nothing else).
// It tells the extension what the reader does: a tick, the comment box's text as it is typed, an action button or its key,
// a tool button, a link. The extension runs `task`; this page only shows what it posts back ({type: 'status'}, {type: 'left'}).
// Plain browser JavaScript: the build does not touch media/.
(() => {
  const vscode = acquireVsCodeApi()
  const box = document.getElementById('box')
  const result = document.getElementById('result')
  const list = document.getElementById('keys') // the list of the keys; none on the page before the first read
  const acts = () => [...document.querySelectorAll('button[data-act]')]
  // Each message names this page's card: the tab may have gone on to another one by the time the extension reads it.
  const card = document.body.dataset.card
  const post = m => vscode.postMessage({ card, ...m })
  const draft = () => post({ type: 'draft', text: box.value, sent })

  // The extension draws the page again, or another card's in its place, by replacing its html, which loads this script
  // anew. VS Code keeps what setState was given over that, for the tab: where the reader was, the parts open, and the
  // comment box. It is used only on the same card's page, and the text only while it is not sent (`sent` counts those,
  // src/decide.ts). The page before the first read has no comment box, and keeps nothing.
  let sent = box ? box.dataset.sent : ''
  let saving
  const folds = () => [...document.querySelectorAll('details[data-fold]')]
  // The Please review item the keys are on: the first one until n, N or a click on another.
  const items = () => [...document.querySelectorAll('input[data-item]')]
  const reported = document.body.dataset.reported
  let at = 0
  const mark = i => {
    at = i
    items().forEach((el, n) => el.closest('li').classList.toggle('at', n === at))
  }
  const save = () => {
    clearTimeout(saving)
    saving = undefined
    if (!box) return
    vscode.setState({ card, sent, y: window.scrollY, open: folds().filter(d => d.open).map(d => d.dataset.fold), text: box.value,
      at, reported, keys: list.open, start: box.selectionStart, end: box.selectionEnd, typing: document.hasFocus() && document.activeElement === box })
  }
  const saveSoon = () => { if (saving === undefined) saving = setTimeout(save, 100) } // these come many a second
  const was = vscode.getState()
  mark(was && was.card === card && was.reported === reported ? was.at : 0) // a newer report has other items
  if (box && was && was.card === card) {
    for (const d of folds()) d.open = was.open.includes(d.dataset.fold)
    if (was.sent === sent) {
      if (box.value !== was.text) {
        box.value = was.text
        draft() // the page before was replaced before it told this
      }
      box.setSelectionRange(was.start, was.end)
    }
    if (was.typing) box.focus({ preventScroll: true })
    window.scrollTo(0, was.y)
    if (was.keys) list.showModal()
  } else if (was && was.card !== card) {
    // Another card was in the tab: this one from the top. Its text, which that page may not have told yet, is told for it.
    vscode.postMessage({ type: 'draft', card: was.card, text: was.text, sent: was.sent })
    // The IDE scrolls a new page that is at 0 to where the page before it was, whatever its card: so not quite 0.
    window.scrollTo(0, 1)
    if (window.scrollY === 0) window.addEventListener('load', () => window.scrollTo(0, 0)) // too short to scroll by now
  }
  save()
  // The last card's result, over this one for a few seconds. The line stays, empty: the text under it does not move.
  const flash = document.getElementById('flash')
  if (flash) setTimeout(() => { flash.textContent = '' }, Number(flash.dataset.ms))
  document.addEventListener('toggle', save, true) // it does not bubble
  document.addEventListener('selectionchange', saveSoon)
  document.addEventListener('focusin', save)
  window.addEventListener('blur', save) // the reader went elsewhere: the next page must not take the focus back
  window.addEventListener('scroll', saveSoon)

  document.addEventListener('change', e => {
    const el = e.target
    if (el instanceof HTMLInputElement && el.dataset.item !== undefined) {
      mark(items().indexOf(el))
      save()
      post({ type: 'tick', item: Number(el.dataset.item), on: el.checked })
    }
  })

  document.addEventListener('click', e => {
    const el = e.target instanceof Element ? e.target : null
    const a = el && el.closest('a[href]')
    if (a) {
      e.preventDefault()
      post({ type: 'open', url: a.getAttribute('href') || '' })
      return
    }
    const act = el && el.closest('button[data-act]')
    if (act && !act.disabled) {
      post({ type: 'act', action: act.dataset.act, text: box ? box.value : '' })
      return
    }
    const cmd = el && el.closest('button[data-cmd]')
    if (cmd) post({ type: 'command', name: cmd.dataset.cmd })
  })

  // The keys: the page's table says which key does what (KEYS in src/page.ts, only those that do something on this card);
  // these are the things they can do. An action says that a key asked for it: the extension then always confirms.
  const table = new Map((list ? JSON.parse(list.dataset.keys) : []).map(k => [k.key, k]))
  const showList = on => {
    if (on) list.showModal()
    else list.close()
    save()
  }
  const footer = document.querySelector('footer') // over the page's last lines
  const screen = () => (window.innerHeight - (footer ? footer.offsetHeight : 0)) * 0.9
  const DO = {
    act: action => {
      const b = acts().find(x => x.dataset.act === action)
      if (b && !b.disabled) post({ type: 'act', action, text: box.value, ask: true })
    },
    command: name => post({ type: 'command', name }),
    tick: () => {
      const el = items()[at]
      el.closest('li').scrollIntoView({ block: 'center' })
      el.click() // told as a click on it is
    },
    item: way => {
      const all = items()
      mark(Math.max(0, Math.min(all.length - 1, at + (way === 'next' ? 1 : -1))))
      all[at].closest('li').scrollIntoView({ block: 'center' })
      save()
    },
    fold: name => {
      const d = folds().find(x => x.dataset.fold === name)
      d.open = !d.open
      if (d.open) d.scrollIntoView({ block: 'start' }) // it may be far from what is on screen
    },
    box: () => box.focus(),
    scroll: to => {
      if (to === 'top') window.scrollTo(0, 0)
      else if (to === 'end') window.scrollTo(0, document.documentElement.scrollHeight)
      else window.scrollBy(0, { down: 40, up: -40, page: screen() }[to])
    },
    keys: () => showList(true),
  }
  const HELD = ['scroll', 'item'] // what a key held down goes on doing
  document.addEventListener('keydown', e => {
    if (!list || e.isComposing || e.ctrlKey || e.altKey || e.metaKey) return
    const k = table.get(e.key)
    if (list.open) { // nothing else until it is closed
      if (e.key !== 'Escape' && !(k && k.do === 'keys' && !e.repeat)) return
      e.preventDefault()
      showList(false)
      return
    }
    if (e.target === box) { // letters are text there
      if (e.key !== 'Escape') return
      e.preventDefault()
      box.blur()
      save() // so that the page drawn next does not put the focus back
      return
    }
    if (!k || (e.repeat && !HELD.includes(k.do))) return
    // Space presses the button the focus is on, and with Shift it is the browser's page up
    if (e.key === ' ' && (e.shiftKey || (e.target instanceof Element && e.target.closest('button, input, summary')))) return
    e.preventDefault()
    DO[k.do](k.arg)
  })
  if (list) list.addEventListener('close', save) // however it was closed

  // The extension keeps the text too, for the page it draws next. At once: the tab may be closed right after.
  if (box) {
    box.addEventListener('input', () => {
      save()
      draft()
    })
  }

  // {type: 'status', card, kind: 'busy' | 'done' | 'failed' | 'notrun', label, text, busy, clear, sent, focus}
  // {type: 'left', card, text}: how many other cards wait for a decision now
  window.addEventListener('message', e => {
    const m = e.data
    if (!m || m.card !== card) return
    const left = document.getElementById('left')
    if (m.type === 'left' && left) left.textContent = m.text
    if (m.type !== 'status' || !result) return
    // Right after a modal's answer: VS Code gives the focus back to the Webview, but not always to this page in it, and the
    // keys would do nothing until a click.
    if (m.focus) window.focus()
    result.className = `result ${m.kind}`
    result.textContent = ''
    const kind = document.createElement('span')
    kind.className = 'kind'
    kind.textContent = m.label
    const pre = document.createElement('pre')
    pre.textContent = m.text
    result.append(kind, pre)
    for (const b of acts()) b.disabled = m.busy || b.dataset.off === '1'
    if (box) {
      box.readOnly = m.busy
      if (m.clear) {
        box.value = ''
        sent = String(m.sent)
        save()
      }
    }
  })
})()
