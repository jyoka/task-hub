# 差し戻し(task comment、task send-back)

人のレビューの流れの 2 枚目(1: PM が確かめられるレポート、2: これ、3 と 4: task-gpui の判断の画面とその操作)。
4 枚目のデスクトップアプリは、ここで足すコマンドを呼びます。

## 何を、なぜ

- 困っていること: 結果を読んで直してほしいとき、(a) GitHub の画面でコメントし、(b) 別にカードを動かして走らせ直す、
  の 2 回の操作が要る。コメントだけでは何も起きない。エージェントの会話で頼むと、AI に写させない限りチケットに記録が残らない
- やること
  - `task comment <id> "文"`: 人の `gh` で Issue にコメントする(`<!-- task-hub` の印なし)。ほかは何も変えない
  - `task send-back <id> "文"`: 同じコメントをしてから、カードをそのコメントで走らせ直す。In review、wait for merge、
    Blocked から。PR は開いたまま、同じブランチで続け、同じ PR を更新する。キューにある PR は先にキューから出す
  - 文は引数、`--file パス`、`-`(標準入力)。複数行と日本語をそのまま通す。空はエラー
- やらないこと: GitHub のコメントに自動で反応する(毎分読む費用、メモと指示を区別できない)、ntfy の Send back ボタン(あとのカード)

## 変わる部品(HLD)

- コマンド(`bin/task_hub.py` の `COMMANDS`): `comment` と `send-back` を新規。部品の表は変わらない
- `StatusLifecycle`: `sendable_back` を新規。`transitions` に In review → Ready と wait for merge → Ready を足す
  (Blocked → Ready はもとからある)

```mermaid
flowchart LR
    you["あなた / task-gpui(カード 4)"] --> c["cmd_comment(新規)"]
    you --> sb["cmd_send_back(新規)"]
    c --> hc["human_comment(新規): gh issue comment"]
    sb --> hc
    sb --> q["queue_drop(既存)"]
    sb --> st["set_status(Ready) と sync(既存)"]
    st --> l["launch(既存): human_comments → build_prompt"]
    l --> f["finish → upsert_pr(既存): 同じ PR を gh pr edit"]
```

## 流れ(LLD)

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant C as cmd_send_back
    participant GH as GitHub
    participant Q as merge-queue.json
    participant S as sync → launch
    You->>C: task send-back 12 "文"
    C->>C: comment_text(空、両方渡す、印で始まる文はエラー。何も書かない)
    C->>GH: get(In review、wait for merge、Blocked のほか、生きている実行はエラー)
    C->>GH: human_comment(印なし)
    C->>Q: queue_drop(キューにあるときだけ)
    C->>GH: set_status(Ready)
    C->>S: sync(started_here=True)
    S->>GH: human_comments(since = 前の started)
    S->>S: build_prompt(Comments since the earlier run)
    Note over S,GH: finish の upsert_pr が開いている PR を探し、gh pr edit で更新
```

```mermaid
stateDiagram-v2
    state "In review" as InReview
    state "wait for merge" as WaitForMerge
    InReview --> Ready: task send-back(新規)
    WaitForMerge --> Ready: task send-back(新規)
    Blocked --> Ready: task start, task send-back
```

確かめたこと(コード):

- Blocked の再実行(`task start`)は `launch` → `ensure_worktree` が同じ worktree と `task/<id>` を使い、`finish` の
  `upsert_pr` が `find_pr` で開いている PR を見つけて `gh pr edit` する。In review からの再実行も同じ道を通るので、
  新しい分岐は要らない。`ahead` は base からの数なので、前の実行のコミットだけでも PR は更新される
- `human_comments` は `since`(前の実行の `started`)より後で、`<!-- task-hub` で始まらない、bot でないコメントを取る。
  `gh issue comment` の時刻は `started` より後なので入る

## データ

- 手元のファイルの形式は変わらない。`DATA/human-comment-<id>-<pid>.md` は投稿の間だけ置く一時ファイル
  (`comment()` の `comment-<id>.md` と分けるのは、同じタスクの実行がそのときレポートを書いていても重ならないため)
- `merge-queue.json`: 既存の `queue_drop` で項目を消すだけ
- GitHub: Issue のコメントが 1 つ増える。欄や設定は増えない

## 外部の呼び出しと費用

- `task comment`: ボードの読み 1(`get`)+ `gh issue comment` 1
- `task send-back`: 上に加えて Status の `item-edit` と `MOVE_TO_TOP`、そのあとの `sync` は `task start` と同じ
- `task watch` の 1 時間あたりの費用は変わらない(GitHub のコメントを読みに行かない)

## 失敗したとき

- 文の読み込みと列の確かめは、GitHub に書く前。失敗したら何も変わらない
- コメントを先に書く。そのあとキュー、Status、開始が失敗しても、記録は残る。もう一度動かすとコメントは 2 つになる
- `queue_drop` は `merge-queue.lock` を持って書く(`task merge --cancel` と同じ)。キューの同期がちょうどその PR を
  マージしている最中と重なりうるのも `--cancel` と同じ。`task _fix` が動いている間は `running` で断る
- 枠が埋まっていれば Ready のまま待つ。`[runner] readiness = require` で GO がなければ `waits_for` に出る(`task start` と同じ)

## 互換性

- 古い `bin/task`、mod、拡張: 新しいコマンドを使わなければ何も変わらない
- task-rs(`rust/`): 手元のファイルの形式は変えないので、直すところはない
- Windows: 標準入力はバイトで読み、`agent_text` で UTF-8(BOM あり、なし)と BOM 付きの UTF-16 を読む。`--file` は
  `read_agent_file`。書くファイルは UTF-8

## 確かめ方

- `tests/test_task.py`
  - `test_comment_records_the_text_as_yours_and_changes_nothing_else`: 引数、`--file`、標準入力(複数行と日本語)、
    印がないこと、列も実行も変わらないこと、空、両方、ないファイルのエラー
  - `test_send_back_from_in_review_reruns_with_the_comment_on_the_same_pr`: 次のプロンプトにコメント、PR は 1 つで
    `pr create` は 1 回、`pr edit` あり
  - `test_send_back_from_blocked_reruns_like_task_start`
  - `test_send_back_takes_a_queued_pr_out_of_the_merge_queue`: キューから出て、マージされない
  - `test_send_back_refuses_cards_that_have_no_result_to_send_back`: Backlog、Ready、In progress、Done を断り、コメントしない
  - `test_design_diagram_matches_the_transitions`: 新しい遷移が design.md の図にもある
- 守る約束: lld.md の 9 章の 26
- 実際のボードで: In review のカードを `task send-back` して、Issue のコメントが自分の名前で付き、同じ PR が更新されること

## タスクの分け方

このカード 1 枚で 1 PR。カード 4(task-gpui の操作)はこの出力(`send-back:` の下の `id`、`from`、`status`、`left_queue`)を読む。

## HLD・LLD に入れる変更

- hld.md 4.1: 差し戻しの段落
- lld.md: 1 章の commands と `StatusLifecycle` の図、3 章の表に 2 行、4.11 の流れ、7 章の呼び出し、9 章の 26
- design.md: 状態の図に 2 本の線、決定事項 41

## ドキュメントとのずれ

- `build_prompt` は前のレポートを「An earlier run of this task stopped」と書くが、In review からの再実行では前の実行は
  止まっていない。今のテストが文言を確かめているので、この PR では変えない

## 決めてほしいこと

- `task send-back` に `--agent` を付けるか(今はない。`task start --agent` で替えられる)
- 差し戻したことを `events.jsonl` の出来事にするか(今は Ready の出来事だけ。`task merge --cancel` も出来事を出さない)
