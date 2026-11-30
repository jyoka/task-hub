import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { readFileSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'

import { ROOT } from '../scripts/build.mjs'
import { taskHubVersion } from '../scripts/package.mjs'

// task-hub's own VERSION, as `task --version` prints it
const VERSION = readFileSync(join(ROOT, '..', '..', 'bin', 'task'), 'utf8').match(/^VERSION = "(.+)"$/m)?.[1]

test('VSIX の版は task-hub の版(bin/task の VERSION): リリースのファイル名と、task update が比べる版', () => {
  assert.match(VERSION ?? '', /^\d+\.\d+\.\d+$/)
  assert.equal(taskHubVersion(), VERSION)
})

test('npm run package は task-hub-board-<VERSION>.vsix を書き、中の package.json と manifest もその版', {
  skip: process.platform === 'win32' ? 'the windows job packages it with tar.exe' : false,
}, () => {
  const said = execFileSync(process.execPath, ['--disable-warning=ExperimentalWarning', join(ROOT, 'scripts', 'package.mjs')],
    { cwd: ROOT, encoding: 'utf8' }).trim()
  const vsix = join(ROOT, `task-hub-board-${VERSION}.vsix`)
  try {
    assert.equal(said, `wrote ${vsix}`)
    const read = (entry: string) => execFileSync('unzip', ['-p', vsix, entry], { encoding: 'utf8' })
    assert.equal(JSON.parse(read('extension/package.json')).version, VERSION)
    assert.match(read('extension.vsixmanifest'), new RegExp(`Id="task-hub-board" Version="${VERSION}" Publisher="jyoka"`))
  } finally {
    rmSync(vsix, { force: true })
  }
})
