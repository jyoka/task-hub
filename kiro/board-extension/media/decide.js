// The decision view's script, loaded by the page src/page.ts writes (the CSP lets in nothing else).
// It tells the extension what the reader does: a tick, the comment box's text as it is typed, an action button,
// a tool button, a link. The extension runs `task`; this page only shows what it posts back ({type: 'status'}, {type: 'left'}).
// Plain browser JavaScript: the build does not touch media/.
(() => {
  const vscode = acquireVsCodeApi()
  const box = document.getElementById('box')
  const result = document.getElementById('result')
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
  const save = () => {
    clearTimeout(saving)
    saving = undefined
    if (!box) return
    vscode.setState({ card, sent, y: window.scrollY, open: folds().filter(d => d.open).map(d => d.dataset.fold), text: box.value,
      start: box.selectionStart, end: box.selectionEnd, typing: document.hasFocus() && document.activeElement === box })
  }
  const saveSoon = () => { if (saving === undefined) saving = setTimeout(save, 100) } // these come many a second
  const was = vscode.getState()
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

  // The extension keeps the text too, for the page it draws next. At once: the tab may be closed right after.
  if (box) {
    box.addEventListener('input', () => {
      save()
      draft()
    })
  }

  // {type: 'status', card, kind: 'busy' | 'done' | 'failed' | 'notrun', label, text, busy, clear, sent}
  // {type: 'left', card, text}: how many other cards wait for a decision now
  window.addEventListener('message', e => {
    const m = e.data
    if (!m || m.card !== card) return
    const left = document.getElementById('left')
    if (m.type === 'left' && left) left.textContent = m.text
    if (m.type !== 'status' || !result) return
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
