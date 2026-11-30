# Kiro の拡張の VSIX をリリースに付け、`task update` で入れ直す

設計メモです(2026-11-30)。実装と同じ PR で、hld.md、lld.md、kiro-ide.md、release.md、design.md も直します。

## 何を、なぜ

- 困っていること: 拡張(`kiro/board-extension/`)を新しくするたびに、利用者が Node 22.18 以上で `npm run package` して
  入れ直す必要がある。リリースノートにも毎回「作り直して入れ直す」と書くことになり、忘れると古い拡張のまま
- やること
  - リリースを出したら、GitHub Actions がそのタグから VSIX を作り、リリースに付ける
  - 拡張の版を task-hub の版(`bin/task` の `VERSION`)と同じにする。0.1.0 のままだと、IDE が新しい版と分からない
  - `task update` とかんたんセットアップのインストーラが、拡張の入っている IDE で版が古いときだけ入れ直す
- やらないこと: 拡張が入っていない IDE に入れる(入れるかどうかは人が決める)、Marketplace や Open VSX に出す、
  拡張から自分を更新する

## 変わる部品(HLD)

```mermaid
flowchart LR
    rel["gh release create(人)"] --> wf[".github/workflows/release.yml(新規)<br/>npm run package"]
    wf -- "gh release upload" --> asset[("リリースの<br/>task-hub-board-版.vsix")]
    upd["task update / インストーラの 9(変更)"] --> ke["kiro_extension(新規)"]
    ke -- "--list-extensions" --> ide["Kiro、VS Code の CLI"]
    ke -- "gh release download(古いときだけ)" --> asset
    ke -- "--install-extension --force" --> ide
```

- `bin/task_hub.py`: `ide_clis`、`installed_extension`、`kiro_extension`、内部コマンド `task _kiro-extension`。
  `cmd_update` の最後と、`update_by_installer` の「最新の版」のときに呼ぶ
- `kiro/install.sh`、`windows/install.ps1`: 9(Kiro との連携)の最後に `task _kiro-extension` を呼び、出た行を
  「ボードの拡張: ...」として 9 の行に足す。失敗しても止めない
- `kiro/board-extension/scripts/package.mjs`: 版を `bin/task` の `VERSION` から取る(`package.json` の `version` は
  `0.0.0`)
- `.github/workflows/release.yml`(新規): `release: published` と手動(タグを入れる)。ubuntu、Node 24。書く権限は
  このジョブだけで、actions はコミットで固定する

## 流れ(LLD)

```mermaid
sequenceDiagram
    autonumber
    participant U as task update
    participant C as IDE の CLI(kiro、code)
    participant G as gh
    U->>C: --list-extensions --show-versions
    C-->>U: jyoka.task-hub-board@0.16.0(なければ何もしない)
    U->>G: release download v0.17.0 -p task-hub-board-0.17.0.vsix(一時フォルダー)
    G-->>U: .vsix(取れなければ手で入れる案内の 1 行)
    U->>C: --install-extension <vsix> --force
    C-->>U: 終了コード
    U->>U: kiro_extension: 0.16.0 -> 0.17.0 in <CLI> の行、一時フォルダーを消す
```

- 枝の clone(`cmd_update`): 新しいリリースのタグの版を入れる。最新でも、拡張が古ければ入れる
- インストーラの clone(`update_by_installer`): 新しい版のインストーラの 9 が入れる(新しい版の `task _kiro-extension`)。
  最新の版なら `kiro_extension` だけ動かす

## データ

- 手元のファイルは増えない(一時フォルダーは終わったら消す)。GitHub の欄も増えない。task-rs への影響なし

## 外部の呼び出しと費用

- IDE の CLI: IDE ごとに `--list-extensions` 1 回(数秒)。`task update` のときだけ。`task watch` は呼ばない
- GitHub: 拡張が古い IDE があるときだけ、リリースのファイルの読み 1 回(gh。API の点数は使わない)
- Actions: リリースごとに ubuntu で 1 分ほど

## 失敗したとき

- `.vsix` が取れない(リリースに付く前、ネットワーク、gh のログインがない): `kiro_extension: could not download ...;
  install ... by hand` の 1 行。`task update` は成功のまま
- 入れられない(会社の方針、IDE の CLI が答えない。120 秒で止める): 同じく 1 行で、手で入れる案内
- workflow が落ちた: リリースに `.vsix` がないので上の案内が出る。人が Actions で走らせ直す(release.md)

## 互換性

- 0.1.0 の拡張(自分で作って入れたもの)は古い版として入れ直す
- v0.16.0 から上げるとき: 枝の clone は古い `cmd_update` が動くので、その回は入れない。もう一度 `task update` で入る。
  インストーラの clone は新しい版のインストーラが入れるので 1 回で済む
- 拡張の id(`jyoka.task-hub-board`)は変わらないので、設定と globalState(チェック)はそのまま
- Windows: `kiro.cmd`、`code.cmd` を引数のリストで動かす(引数は決まった語と一時フォルダーのパスだけ)

## 確かめ方

- `tests/test_task.py`: 古い拡張のある IDE にだけ入れ、ない IDE には `--list-extensions` だけ。2 回目は何もしない。
  リリースに `.vsix` がない、入れられないときも更新は成功して案内が出る。`task _kiro-extension` は拡張がなければ何も出さない
- `tests/test_install.py`: 9 の行に「ボードの拡張: ...」が出て、取れなくてもインストーラは止まらない。拡張がなければ出ない
- `tests/test_ci.py`: release.yml がリリースで動き、タグの版の `.vsix` を付け、actions がコミットで固定されている
- `kiro/board-extension/test/package.test.ts`: VSIX の名前、中の `package.json` と manifest の版が `VERSION`
- 本物で: 次のリリースで Actions が `.vsix` を付けること、`task update` で Kiro の拡張が上がること

## タスクの分け方

1 PR。workflow だけでは入れ直す人が要り、`task update` だけでは取ってくるものがないため。
