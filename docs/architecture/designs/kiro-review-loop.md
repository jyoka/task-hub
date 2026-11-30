# Kiro の拡張の判断の画面(承認、差し戻し、メモ)

設計メモです(2026-11-30)。人のレビューの流れ(1: PM が確かめられるレポート、2: `task comment` と `task send-back`、
3 と 4: task-gpui の判断の画面とその操作)を、Kiro の拡張(`kiro/board-extension/`)にも入れます。
実装と同じ PR で、hld.md、lld.md、kiro-ide.md、design.md、README も直します。

## 何を、なぜ

- 困っていること: Kiro で作業していると、In review や Blocked のカードを判断するのに、ターミナルで `task show` を読み、
  `task merge` や `task send-back` を打つか、task-gpui(Linux の実験)を別に開く必要がある。ボードは見えるのに、
  そこから判断できない
- やること
  - 要対応のカード(In review、wait for merge、Blocked)の行に「判断する」ボタン。押すと、そのカードの判断の画面
    (Webview のエディタのタブ)を開く
  - 画面の並びは task-gpui と同じ: Status、自動レビューの判定(blocking と minor の数)、PR、Blocked の理由、Summary、
    How to check it yourself、Please review(チェックを付けられる)。Details、Learning route、Automated review、
    人のコメントは畳んで下に
  - Please review のチェックはこのマシンだけに残す(Kiro の globalState)。カードごとに、最新のレポートの分だけ。
    新しいレポートが来たら古いチェックは捨てる(task-gpui と同じ)
  - 下に複数行のコメント欄と 3 つのボタン: 承認(`task merge <id>`)、差し戻し(`task send-back <id> -`)、
    メモ(`task comment <id> -`)。承認と差し戻しは確かめてから動かす。文は標準入力で渡す(シェルを通さない)
  - 動かしたあと、`task` が出したものを画面に出し、ボードとレポートを読み直す
- やらないこと: GitHub を拡張から直接読み書きする(`gh` を呼ばない。`task` だけ)、PR のコードのレビュー(GitHub の
  公式の拡張に任せる)、ntfy のボタン、Approve 以外のマージの方法、task-gpui のキー操作の写し

## 変わる部品(HLD)

- `bin/task_hub.py`: `task show <id> --json`(新規のフラグ)。今の `issue()` の 1 回の読みから、カード、Issue の本文、
  最新のレポート(印のまま)、その時刻、コメントの一覧を JSON で出す。GitHub の呼び出しは `task show` と同じ
- Kiro の拡張: `src/report.ts`(新規。`vscode` なし): `task show --json` の読み、レポートの分け方(task-gpui の
  `report.rs` の `parse` を写す)、どの操作がどの列で使えるか。`src/decide.ts`(新規): 判断の画面(WebviewPanel)、
  チェックの保存、`task` の子プロセス。`media/decide.js`、`media/decide.css`(新規): 画面のスクリプトと見た目
- hld.md の 3 章の表の「mod、Kiro の拡張」の行: 拡張は人が押したときだけ `task merge`、`task send-back`、`task comment`
  を動かす(書くのは `task` で、拡張は何も書かない、は変わらない)

```mermaid
flowchart LR
    card["ボードのカード(変更)<br/>判断するボタン"] --> decide["src/decide.ts(新規)<br/>WebviewPanel"]
    decide --> report["src/report.ts(新規)<br/>JSON の読み、レポートを分ける"]
    decide -- "読む" --> show["task show id --json(新規のフラグ)"]
    decide -- "人が押したとき" --> acts["task merge / send-back / comment(既存)"]
    decide -- "チェック" --> gs[("globalState<br/>taskHub.ticks")]
    decide -- "終わったら" --> refresh["ボードの更新(既存)"]
```

## 流れ(LLD)

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant V as 判断の画面(media/decide.js)
    participant D as src/decide.ts
    participant T as task(子プロセス)
    You->>D: カードの「判断する」
    D->>T: task show <id> --json
    T-->>D: {task, body, report, reported, comments}
    D->>D: parseReport、globalState のチェック(reported が同じものだけ)
    D->>V: HTML(Markdown は markdown.api.render、なければ文字のまま)
    You->>V: チェック、コメントを書く、差し戻す
    V->>D: {type: act, action: sendBack, text}
    D->>You: 確かめ(モーダル)
    D->>T: task send-back <id> -(標準入力に文)
    T-->>D: 終了コード、出力
    D->>V: 結果(済み / 失敗)、成功ならコメント欄を空に
    D->>D: ボードの更新(--max-age 0)、task show をもう一度
```

Status の遷移は増えません(`task merge` と `task send-back` がもとから持つもの)。

## データ

- `task show <id> --json` の出力(新規): `{"task": {id, title, status, repo, base, agent, url, pr, waits_for}, "body",
  "report"(最新のレポートのコメントの全文。なければ空), "reported"(その `createdAt`), "comments": [{author, createdAt,
  body}]}`。`status` は `task show` と同じ `shown_status`(段階つき)。古いコメントの順(GitHub の順)
- Kiro の globalState の `taskHub.ticks`(新規): `{"<id>": {"reported": "<createdAt>", "ticked": [項目の文]}}`。
  項目は文で覚える(task-gpui と同じ。項目の順が変わっても付いたまま)。最新のレポートの分だけで、ほかは捨てる
- 手元のファイルの形式は変わらない(task-rs への影響なし)。GitHub の欄も増えない

## 外部の呼び出しと費用

- 判断の画面を開いたとき、「読み直す」のときだけ `task show --json`: `issue()` の `gh issue view` 1 回(REST 相当)と
  ボードの読み(`get`。キャッシュがあれば使う)。1 分ごとの読みはしない
- 操作は `task merge`、`task send-back`、`task comment` と同じ費用。そのあとのボードの更新は更新ボタンと同じ
- `task watch` の費用は変わらない

## 失敗したとき

- `task show --json` が失敗した(番号がない、GitHub が答えない、`task` が古くて `--json` を知らない): 画面に理由を出す。
  古い `task` なら「`task update` で更新してください」と案内する。ボードはそのまま
- 操作の失敗: 終了コードが 0 でなければ「失敗」と `task` の出力(`error:`、`help:` は標準出力に出る)をそのまま出す。
  コメント欄の文は消さない。5 分で終わらなければ止めて、そう出す(task-gpui と同じ)
- 同じ画面で操作は 1 つずつ(動いている間はボタンを押せない)。画面を閉じても子プロセスは最後まで動かし、結果は
  通知で出す
- チェックを保存できない(globalState の書き込みの失敗): 画面のチェックは付いたまま、次に開くと消えている。止めない
- 書くのは `task` だけ。拡張は手元のファイルを書かない(lld.md の 6 章は変わらない)

## 互換性

- `--json` を知らない古い `bin/task`: 判断の画面は「`task update` で更新してください」と出す。
  一覧、Goal、変更、ログは今までどおり。`task comment` と `task send-back` は v0.16.0 から
- 判断の画面の HTML の中の Markdown は、IDE の Markdown の拡張(`markdown.api.render`)が描く。ない IDE では
  文字のまま出す。CSP で拡張に同梱したスクリプトとスタイルだけを読み、画像は https と data だけ
- リンクは画面の中で開かず、拡張が `https:` のものだけをブラウザで開く
- 信頼していないワークスペース: 判断の画面は git を動かさないので、出す。操作も `task` を動かすだけなので許す
  (`task list` と同じ。ワークスペースの中のファイルを読まない)
- Windows: `task.cmd` を `cmd.exe` で動かす(`task list` と同じ)。引数は決まった語と数字の番号だけ、文は標準入力

## 確かめ方

- `tests/test_task.py`
  - `test_show_json_gives_the_card_the_latest_report_and_the_comments`: In review のカードで、`report` が最新の
    レポートの全文(印つき)、`reported` がその時刻、人のコメントも入る。レポートのないカードは空。
    `--json` と `--full`、`--digest` は一緒に使えない
- `kiro/board-extension/test/report.test.ts`(新規): 新しい形、`###` のない古い形、Blocked だけ、知らない見出し、
  コードの囲みの中の `##`、判定の 1 行と `Verdict:` の行、Please review の入れ子と Learning route、PR の行、
  `task show --json` の読み(壊れた JSON、古い `task` のエラー)、操作が使える列
- `test/extension.test.ts`: 要対応のカードだけに「判断する」(`contextValue`)、画面を開くと `task show <id> --json`、
  チェックが globalState に入り、次に開いても付いていて、新しいレポートでは消える。承認は確かめで「やめる」なら動かない。
  差し戻しは空の文では動かない。文は標準入力にそのまま(複数行、日本語、引用符、`$HOME`)。成功でボードを読み直す。
  失敗は出力を出し、文を消さない
- 守る約束(lld.md の 9 章の 27): 拡張が動かす `task` は `list`、`show <id> --json`、`merge <id>`、`send-back <id> -`、
  `comment <id> -` だけ。文はいつも標準入力
- 実際のボードで: In review のカードを開き、メモを書いて Issue に自分のコメントが付くこと、チェックが次に開いても
  残ること。`node test/host/check.mjs` で、本物の VS Code で画面が開くこと

## タスクの分け方

1 PR(この変更)。`task show --json` は拡張しか使わないので、分けると片方だけが入って使い道がない時間ができるため。

## HLD・LLD に入れる変更

- hld.md 3 章の表「mod、Kiro の拡張」: 判断の画面と、人が押したときの 3 つの `task` のコマンド
- lld.md: 3 章のコマンドの表の `show` に `--json`、5 章の表に「Kiro の globalState(taskHub.ticks)」は手元のファイルでは
  ないので入れず、「Kiro の拡張がタスクの中身を読むところ」に判断の画面の節、外部の呼び出しの表に `task show --json` と
  3 つの操作、9 章に 27
- design.md の決定事項: Kiro の拡張は書く操作を持つ。ただし `task` のコマンドを呼ぶだけで、GitHub を直接触らない

## ドキュメントとのずれ

- task-inspection.md の「やらないこと: Issue やボードの書き込み」は、このメモで変わる(task-inspection.md は当時の
  設計として残し、先頭にこのメモへのリンクを足す)

## 決めてほしいこと

- 承認(`task merge`)は `[merge] queue = on` のときしか使えない。オフのときにボタンを出すか: 出して、押したら
  `task` のエラー(「the merge queue is off」と設定の案内)をそのまま見せる(task-gpui と同じ)、で始める
