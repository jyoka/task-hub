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

  // The extension keeps the text, so a page drawn again (after reading the card again) still has it.
  if (box) {
    box.addEventListener('input', () => {
      clearTimeout(pending)
      pending = setTimeout(() => vscode.postMessage({ type: 'draft', text: box.value }), 200)
    })
  }

  // {type: 'status', kind: 'busy' | 'done' | 'failed' | 'notrun', label, text, busy, clear}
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
      if (m.clear) box.value = ''
    }
  })
})()
