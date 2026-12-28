// The decision view's script, loaded by the page src/page.ts writes (the CSP lets in nothing else).
// It tells the extension what the reader does: a tick, the comment box's text as it is typed, an action button,
// a tool button, a link. The extension runs `task`; this page only shows what it posts back ({type: 'status'}).
// Plain browser JavaScript: the build does not touch media/.
(() => {
  const vscode = acquireVsCodeApi()
  const box = document.getElementById('box')
  const result = document.getElementById('result')
  const acts = () => [...document.querySelectorAll('button[data-act]')]
  let pending // the comment box's text, posted a moment after typing stops
  const draft = () => vscode.postMessage({ type: 'draft', text: box.value })

  // The extension draws the page again by replacing its html, which loads this script anew. VS Code keeps what setState
  // was given over that, for the tab: where the reader was, the parts open, and the comment box. It is used only on the
  // same card's page, and the text only while it is not sent (`sent` counts those, src/decide.ts). The page before the
  // first read has no card.
  const card = document.body.dataset.card
  let sent = box ? box.dataset.sent : ''
  let saving
  const folds = () => [...document.querySelectorAll('details[data-fold]')]
  const save = () => {
    clearTimeout(saving)
    saving = undefined
    if (!card || !box) return
    vscode.setState({ card, sent, y: window.scrollY, open: folds().filter(d => d.open).map(d => d.dataset.fold), text: box.value,
      start: box.selectionStart, end: box.selectionEnd, typing: document.hasFocus() && document.activeElement === box })
  }
  const saveSoon = () => { if (saving === undefined) saving = setTimeout(save, 100) } // these come many a second
  const was = vscode.getState()
  if (card && box && was && was.card === card) {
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
  }
  save()
  document.addEventListener('toggle', save, true) // it does not bubble
  document.addEventListener('selectionchange', saveSoon)
  document.addEventListener('focusin', save)
  window.addEventListener('blur', save) // the reader went elsewhere: the next page must not take the focus back
  window.addEventListener('scroll', saveSoon)

  document.addEventListener('change', e => {
    const el = e.target
    if (el instanceof HTMLInputElement && el.dataset.item !== undefined) {
      vscode.postMessage({ type: 'tick', item: Number(el.dataset.item), on: el.checked })
    }
  })

  document.addEventListener('click', e => {
    const el = e.target instanceof Element ? e.target : null
    const a = el && el.closest('a[href]')
    if (a) {
      e.preventDefault()
      vscode.postMessage({ type: 'open', url: a.getAttribute('href') || '' })
      return
    }
    const act = el && el.closest('button[data-act]')
    if (act && !act.disabled) {
      clearTimeout(pending) // the action carries the text; a late draft would bring it back after it is cleared
      vscode.postMessage({ type: 'act', action: act.dataset.act, text: box ? box.value : '' })
      return
    }
    const cmd = el && el.closest('button[data-cmd]')
    if (cmd) vscode.postMessage({ type: 'command', name: cmd.dataset.cmd })
  })

  // The extension keeps the text too, for the page it draws next.
  if (box) {
    box.addEventListener('input', () => {
      save()
      clearTimeout(pending)
      pending = setTimeout(draft, 200)
    })
  }

  // {type: 'status', kind: 'busy' | 'done' | 'failed' | 'notrun', label, text, busy, clear, sent}
  window.addEventListener('message', e => {
    const m = e.data
    if (!m || m.type !== 'status' || !result) return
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
