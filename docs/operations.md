# 運用とトラブルシューティング

全体は GitHub Project のボードで見ます。手元では `task` を実行します。ボードと実行中のタスクと PR を確認し、
空きがあれば Ready のカードを開始し、あなたの対応が必要なタスクの数を表示します。herdr のペインで `task watch` を
動かしておけば、これを 1 分ごとに自動で行います。

## 実行の様子を見る

- **herdr**: 各実行は "#<番号> <title>" という名前のタブで動き、エージェントの出力をリアルタイムで確認できます。
  タブを置く workspace は、次の順で決まります。
  1. `/task` を頼んだ workspace(herdr のペインの中で登録したとき)。登録時の記録がなければ(`gh issue create`
     やほかのスキル、GitHub の画面で作った Issue)、`task start` や `task` を手で実行した workspace。`task watch` が
     始めたものは、watch の場所には置きません
  2. そのリポジトリの checkout を開いているペインがある workspace(スマホやボードから作ったカードなど。Rex が動いていれば、
     記録のないカードは herdr ではなく Rex に開きます)
  3. どちらもなければ、タスク専用の workspace "task <番号> · <リポジトリ名>: <title>" を作る

  In review で終わったタブは自動で閉じます(出力は `task log <番号>` で読めます)。Blocked で終わったタブは、
  何が起きたかを見られるように残し、`task done <番号>` か PR のマージで閉じます。task-hub が閉じるのは、自分が
  作ったタブだけです(herdr が同じ id を別のタブに使い回していないか、名前で確かめてから閉じます)。
- **Rex**: Rex のペインで頼んだタスクは、そのセッションにログを追うタブを開きます。頼んだ場所の記録がないタスク(スマートフォンや
  ボードから作ったカードなど)も、Rex が動いていれば、herdr より先に Rex に開きます。タブは In review と Blocked でも残り、Done か次の開始で閉じます。
  実行はバックグラウンドなので、タブの Ctrl-C では止まりません。`task stop <番号>` で止めます([rex.md](rex.md))。
- **herdr なしの場合**: `task log <番号>` で最後の 40 行を、`task log <番号> --full` ですべてを表示します。
- **ほかのマシンの実行**: 同じ `task log <番号>` で読めます。先に `[machines]` を書きます([setup.md](setup.md#ほかのマシンのログを読む止める))。
- **途中経過**: 組み込みのエージェント(claude、codex、pi、kiro)は、手順ごとに 1 行をログ(herdr のタブ、`task log`、
  task-rs の `l`)に出します。ツールの呼び出しは `· ツール名: 何を`、エージェントの文は先頭の 1 行、サブエージェントの
  手順は 2 字下げです。最後の結果の文は全部残ります。ツールの結果の中身は出さず、1 行は 200 字までです。
  ツール名は各 CLI のものです(claude は `Bash`、`Read`、codex は `shell`、`apply_patch`、pi は `bash`、`read`、
  kiro は `shell`、`read`、`write`)。
  ```
  == agent: claude
  I'll look at the TUI first.
  · Read: rust/src/tui.rs
  · Grep: "log_tail"
  · Edit: rust/src/tui.rs
  · Bash: cargo test -p task-rs
  ```
  `slow` が届いたら、最後の行がいつのものかで、進んでいるのか止まっているのかを判断します。`config.ini` でコマンドを
  自分で書いていて、組み込みと同じ出力のフラグ(claude と kiro は `--output-format stream-json`、codex は `--json`、
  pi は `--mode json`)がなければ、今までどおり出力をそのまま書きます
  ([agents.md](agents.md#エージェントの変更と追加))。そのとき claude と pi は最後の結果だけ、codex はツールの出力と
  プロンプトも含めた全部、kiro は `[tool] Running: ...` の行が出ます。
  エージェントが失敗で終わると、その理由が `ERROR: ...`(codex)、`== pi ended with error: ...`、
  `== kiro ended with an error: ...`、`== claude ended with ...` の行に出ます。
- **段階**: `task list` の status 列と `task show <番号>` の `status:` は、実行が生きている間、今の段階を
  `In progress › review` のように付けて出します。段階は `preparing`(worktree とタブの準備)、`setup`、`agent`、
  `review`、`retry`(差し戻しを受けた実装エージェント)、`finishing`(push、PR、コメント)、`replanning` です
  (詳しくは [design.md](design.md) の「In progress の段階」)。`Blocked › replanning` は、カードはもう Blocked でも
  replanner がまだ動いているという意味です。段階は手元の `runs/<番号>.json` の `stage` にだけあり、GitHub のボードと
  `events.jsonl` には出ません。実行が終わると何も付かなくなります。
- **生きている実行があるタスクは始まりません**: replanner が動いている間などに Ready に戻したカードは、`task` と
  `task list` の `waits_for` に `its last run, still running (replanning)` と出て待ち、その実行が終わったあとの確認
  (`task watch` なら 1 分以内)で始まります。同じ worktree で 2 つの実行が動かないようにするためです。`task done` も
  `still running` で断るので、急ぐときは `task stop <番号>` で止めてから実行します。
- エージェントに伝えた内容: `~/.local/share/task-hub/prompts/<番号>.md`。

### ボードを隣のペインに出し続ける(`task list --watch`)

`task list --watch` は、`task list` と同じ一覧を 1 分ごとに描き直し続けます。エージェントの隣のペイン(herdr、tmux、
ターミナルの別の窓)で動かしておけば、Claude Code でも kiro-cli でも、どのエージェントの横でも同じようにボードが見えます。
herdr なら、エージェントのペインを右に分けて(`herdr pane split --current --direction right` でも分けられます)、
新しいペインで次を実行します。

```sh
task list --watch
```

- 読み取り専用です。`task list` と同じく、カードの開始・移動・同期はしません。Ready のカードを自動で始めるのは
  `task watch` です
- 端末では画面を消して描き直し、見出しに最終更新の時刻(このマシンのローカル時刻、例: `2026-10-04 14:12:26 JST`)を出します。前の回から status 列が変わった行は太字の黄色で出ます
- パイプやファイルに流すと、ANSI の色や画面の消去を使わず、`== <時刻>` の行と `task list` と同じ行を毎回追記します
- GitHub のエラーでは止まりません。`error:` の行を出して、次の回にまた読みます。止めるときは Ctrl-C です

### 今日判断するカードを見る

`task list` と `task` の先頭に、あなたの判断を待っているカードだけが、待ち時間の長い順に出ます。

```
decide today: 2
 1. #12 In review  pass, waiting 26 h
 2. #13 Blocked    kiro is not logged in: log in, then start it again; waiting 4 min
also: Backlog 17 (start them when you like)
```

- **出るカード**: In review と Blocked だけです。Backlog は急がないので件数だけ、wait for merge は判断が済んでいるので出しません。
  1 枚もなければ `decide today: 0, nothing waits for your decision` と出ます
- **理由**: In review は自動レビューの判定、Blocked は止まった理由です。エージェントのログイン切れと、有料 API の残高不足は、
  理由の代わりに次にすることを出します。長い理由は、80 桁の端末で 2 行に収まるように切ります。全文は `task show <番号> --digest` で読めます
- **待ち時間**: 今の列に来たときから数えます。差し戻して、もう一度 In review になったら、数え直します
- **`waiting time unknown`**: GitHub の画面で動かしたなど、このマシンの `events.jsonl` に今の列に来た記録がない
  カードです。いちばん後ろに出ます。`[machine]` があれば、ほかのマシンや画面で動いたカードも次の確認で記録するので、待ち時間が出ます
- **チェックが落ちた In review と、長引いている実行** は、その旨が出ます([止まっているものを知る](#止まっているものを知る))
- **使用量の上限で止まった Blocked** も出ます。理由に `task-hub resumes it at ...` とあれば、待てば自分で再開します
- 手元のファイルから作るので、LLM も GitHub の呼び出しも増えません
- `needs_you:` の数は今までどおり Backlog も数えるので、`decide today:` の数とは違います

### `task watch` が動いているかを見る

`task watch` を動かしていると、`task list` と `task` に、最後の確認の時刻が 1 行で出ます。

```
watch: last check 14:32 (2 min ago)
```

5 分を超えて進んでいないと、次の 2 行に変わります。Kiro のステータスバーにも「見張りが止まっているかもしれません」と出ます。

```
watch: last check 2026-12-21 22:49 (3 days ago); it may have stopped
help: restart it with `launchctl kickstart -k gui/501/com.task-hub.watch`; if you stopped it on purpose, delete ~/.local/state/task-hub/watch.json
```

- **すること**: `help:` の行のとおりに動かし直します。自動では動かし直しません。次の確認が終わると、表示は元に戻ります
- **GitHub のエラーとの見分け方**: GitHub を読めなくても、`task watch` が回っていれば時刻は新しくなります。`task list` 自身が
  読めないときも、`error:` の前に `watch:` の行が出ます。時刻が新しければ GitHub の側、古ければ `task watch` の側の問題です
- **長い確認**: 大きな clone や GitHub の時間切れが続くと、1 回の確認が 5 分を超えることがあります。中の処理が進んでいる間は
  異常にせず、`; the next one is still going on` と付けます。clone は最長 10 分かかるので、その間は 11 分まで待ちます
- **スリープ**: スリープから戻った直後は異常と出ることがあります。1 分ほどで次の確認が終わると消えます。
  自動のスリープは `keep_awake` で防げます([実行中にマシンを眠らせない](#実行中にマシンを眠らせないkeep_awake))
- **やめたとき**: Ctrl-C で止めるか、アンインストールすると、何も出なくなります。ほかの止め方(`launchctl bootout`、
  ペインを閉じる)は、事故で止まったときと区別できないので、異常と出ます。`help:` の行のファイルを消せば、すぐに出なくなります。
  消さなくても、プロセスがなければ 7 日で出なくなります
- `task watch` を動かしたことがなければ、何も出ません

### ボードの読み取りを共有する(`--max-age`)

Claude Code の mod と Kiro の拡張は、窓ごとに 1 分おきに `task list` を実行します。Kiro の拡張は、手元のボードや
実行の記録が変わったときにも実行します。窓が増えても GitHub への
問い合わせが増えないように、`task list` は直近に読んだボードを共有します。

- task-hub のコマンドが GitHub から開いているカードを読むと、`~/.local/state/task-hub/board-cache.json` に書きます。
  `task watch` は 1 分ごとに書くので、動いていれば窓の `task list` は GitHub を呼びません
- `task list` と `task list --watch` は、これが 90 秒より新しければそれを出します。秒数は `--max-age <秒>` で変えられ、
  `0` なら必ず GitHub から読みます。古ければ 1 つの窓だけが GitHub を読み、ほかの窓はその結果を待って使います
- `task show <番号>` も、開いているカードなら、90 秒より新しいこのボードを使い、GitHub からは Issue だけを読みます。
  Done のカードなど、開いているカードにないときは、全部のカードを GitHub から読みます(1 回に 3 秒ほど)。
  `--json --files` を付けたときは、PR の大きさと変えたファイルも GitHub から読みます(100 ファイルまで)
- 共有するのは GitHub から読んだカードだけです。段階(stage)、`waits_for`、実行中かどうかは毎回このマシンで計算します
- task-hub がボードを変えたとき(開始、移動、`task new`、`task done` など)は、それより前に読んだボードを使いません。
  変更はすぐに出ます。GitHub の画面で動かしたカードやマージで閉じた Issue は、最大 90 秒遅れて出ます
- mod と拡張の「今すぐ更新」ボタンは `--max-age 0` で読みます
- 共有するのはボードだけです。Kiro の拡張は、判断を待つカードが増えたか列が変わると、窓ごとに `task show <番号> --json --files` で
  その Issue と PR を 1 回読んでおきます([kiro-ide.md](kiro-ide.md#カードを判断する承認差し戻しメモもう一度完了にする))
- Project の id と欄の id は `~/.local/state/task-hub/board-meta.json` に 1 時間取っておきます。ボードで欄や選択肢の名前を
  変えたら、`task list --max-age 0` で読み直します

### 並び順と、古い Done のアーカイブ

- **並び順**: task-hub はカードの Status を変えるたびに、そのカードを Project のいちばん上に置きます。列の上にあるのが、
  最後に動いたカードです(作った順ではありません)。`task list`、`task`、mod のペイン、Kiro のビューは、カードを最後に
  変えた時刻(GitHub の updatedAt)の新しい順に並べるので、GitHub の画面で動かしたカードも上に来ます。GitHub の画面で
  欄だけを書き換えたカードは、こちらでは上に来ても、GitHub の列では動きません。Board の表示に Sort を付けていると、
  GitHub の列はこの並びになりません([setup.md](setup.md) の「GitHub 側の準備」)
- **始める順番**: Ready のカードが枠より多いときは、表示の順ではなく、作った順(番号の小さい順)に始めます
- **アーカイブ**: タスクのカード(Issue リポジトリの Issue)が 100 枚を超えると、Done のカードを、動いたのが古い順に
  アーカイブして 100 枚に戻します。確かめるのは、`task watch` を始めたとき、`task done` のとき、このマシンで動いた
  タスクが Done になったとき(マージ)です。GitHub の画面だけで閉じた Issue では確かめないので、次のどれかまで 100 枚を
  超えたままのことがあります
  - アーカイブするのは、Done で Issue も閉じているカードだけです。開いているカード(Backlog、Ready、In progress、
    In review、Blocked)と、Issue を閉じずに Done へ動かしたカードは、古くてもアーカイブしません。開いているカード
    だけで 100 枚を超えることもあります
  - Issue は閉じたまま残ります。カードは Project の「Archived items」から戻せます
  - アーカイブしたカードは task-hub から見えません。`task show <番号>` も `not found on the board` になります。
    中身は Issue を直接見ます(`gh issue view <番号> --repo <Issue リポジトリ>`)

## 起きたことを受け取る(events.jsonl)

task-hub はカードの列を動かすたびに、`~/.local/state/task-hub/events.jsonl` に 1 行書きます。GitHub を見に行かなくても、
このファイルを見張れば、何かが起きた瞬間に分かります。`task events` は最近の 20 件を、`task events --follow` は
新しい出来事を起きるたびに 1 行ずつ出します。`task events --next` は次の出来事を待って出力し、続きから読むための
コマンドを `next: task events --next --after <n> ...` の行に出して終わります(`<n>` は events.jsonl の行番号なので、
2 回の実行の間に起きたことも取りこぼしません)。総指揮のエージェント(`/chief`)は、Claude Code では
`--next --after <n> --digest` をたどるシェルのループを Monitor で常駐させ、出来事と要点を 1 回の通知で受け取ります
(出来事ごとの動かし直しも、出力ファイルを読む手間もありません)。Monitor は最長でも 30 分ほどで切れるので、
`/chief` は最後に受け取った `next:` の `<n>` から張り直します。`--follow` はファイルの末尾から読み始めるため、
張り直すまでの間に起きた出来事を落とします。そのため `/chief` は `--follow` を使いません。`task` が失敗したとき
(PATH にない、`--after` の値が不正など)は、ループが `watch stopped: <エラー>` の行を出してコード 1 で終わり、
`/chief` は張り直さずに人に 1 行で知らせます。Monitor のないハーネスでは `--next --digest` を裏で動かし、終わって
起こされるたびに `next:` のコマンドで動かし直します。Pi では拡張機能が同じ `--next --digest` のループを回します。

待てない呼び出し側には、`--next` を付けない `task events --after <n>` があります。`<n>` 行目より後の出来事を出し、
最後に `next: task events --after <m> ...` の行を出して、**待たずに** 終わります(出来事がなくても `next:` の行は出し、
コード 0 で終わります)。`--only` と `--digest` もそのまま使えます。Kiro IDE の Prompt Submit フック
(`kiro/task-events-since`)はこれを使い、話しかけるたびに前回からの In review、Blocked、replan、Done、slow を文脈に足します。
Kiro Workflows の `watch` が呼ぶ `kiro/task-events-watch` も同じものを使い、`next:` の番号を Workflows のカーソルにします。

```json
{"time": "2026-09-26T14:05:00Z", "id": "41", "title": "保存できる項目に…", "repo": "you/app", "event": "In review", "pr": "https://github.com/you/app/pull/36", "digest": {"verdict": "pass", "review": ["api/save.py: 必須項目の判定", "マイグレーションの順番"], "pr": "https://github.com/you/app/pull/36"}}
{"time": "2026-09-26T14:20:00Z", "id": "32", "title": "検索の絞り込みと…", "repo": "you/app", "event": "Blocked", "reason": "前提の PR #26 がまだマージされていない", "digest": {"reason": "前提の PR #26 がまだマージされていない"}}
{"time": "2026-09-26T14:21:00Z", "id": "32", "title": "検索の絞り込みと…", "repo": "you/app", "event": "replan", "decision": "human", "digest": {"decision": "human", "question": "PR #26 を先にマージしてよいですか?"}}
```

`event` は列の名前(`Backlog`、`Ready`、`In progress`、`In review`、`Blocked`、`Done`)か、replanner が仕分けたときの
`replan`、カードのエージェントの準備ができておらず `[runner] fallback` のエージェントで始めたときの `agent fallback`([エージェントの代わり](agents.md#エージェントの代わりrunner-fallback))、実行がいつもより長引いているときの `slow`、あなたを待っているカードの `reminder` と、そのチェックの `checks failed`、`checks passed`([止まっているものを知る](#止まっているものを知る))、実行が予算を超えたときの `over budget`([予算と残高](#予算と残高))、
エージェントが利用の上限に当たったときの `limit`(`agent`、`stage`、`until`。[利用の上限で止まった](#利用の上限で止まった))、
止まった実行を続けたときの `resumed`、マシンの担当のことを知らせる `runs on`(実行中のカードの担当を元に戻した、担当も動かしているマシンもない In progress がある、担当のマシンの返事がない、戻ったマシンが実行を譲った。[2 台以上で使う](setup.md#2-台以上で-1-つのボードを使うmachine))、マージキューの出来事(`queued`、`updated`、`conflict-fix`、`ci-wait`、`ci-rerun`、
`ci-rerun-result`、`no-runner`、`local-ci-start`、`local-ci-passed`、`local-ci-failed`、`merged`、`conflict`、`reverted`、`base-unchecked`。[マージキュー](#マージキュー))、マージしたあとの GitHub のブランチの `branch`([マージしたあとのブランチ](#マージしたあとのブランチ))、片付けで変更を残したときの `cleanup`([片付けで残した変更](#片付けで残した変更))です。`reason`(Blocked の 1 行、`slow` では
`running 40 min, usually 8 min for kiro` のような経過時間といつもの時間)、`pr`、`decision`、`digest` は、あるときだけ
入ります。マシンごとのファイルで、そのマシンの task-hub が動かしたものだけが書かれます。
GitHub が Done にしたカード(PR のマージで Issue が閉じたときの「Item closed」や、GitHub 上で手で閉じたとき)も、
このマシンで動かしたカードなら、`task` の同期が気づいたときに Done を 1 回だけ書きます。

`slow` は、`task` の同期(`task watch` なら 1 分ごと)が、このマシンで生きている In progress の実行に出します。長引き続けると、
前に知らせたときの 2 倍の長さになるたびに(1 時間以上あけて)もう一度出します。
しきい値は、そのエージェントの終わった実行の所要時間の中央値の 3 倍で、最低 15 分、終わった実行が 3 件未満なら
30 分です。設定はありません。task-hub は実行を止めません。止めるなら `task stop <番号>` です
(途中までの変更は push され、カードは Blocked になります)。

### 止まっているものを知る

カードが長く動かないときは、**誰を待っているか**を通知で知らせます。LLM は使わず、設定もありません。

| 待っている相手 | 出来事 | いつ | 中身 |
|---|---|---|---|
| あなた(In review、Blocked) | `reminder` | 今の列に来て 2 時間後。そのあとは 1 日に 1 回 | 待ち時間と、すること。Blocked なら replanner の質問か、止まった理由。In review の PR が落ちたチェックや競合を抱えているか、マージせずに閉じられていれば、それ |
| エージェント(In progress) | `slow` | いつもの 3 倍かかったとき。そのあとは長さが 2 倍になるたび | いつもの時間と、今していること(`doing`)。サブエージェントを待っているか、最後の手順の道具の名前、それが何分前か |
| 誰も見ていないチェック(In review の PR) | `checks failed` | 全部のチェックが終わって、失敗か取り消しがあるとき(In review から 30 分たてば、終わらないチェックを待たない)。コミットごとに 1 回 | 落ちたチェックの名前と、差し戻し方 |

- 実行とレビューは PR のチェックを待たずに終わります。`checks failed` は、判定が `pass` のままチェックが落ちた PR に気づくためのものです。
  直すのはあなたの指示(`task send-back`)のあとです。task-hub は差し戻しも、走らせ直しもしません
- あとでチェックが通ると、`checks passed` を書きます(通知はしません)
- `task list` の先頭にも出ます。In review は `pass, but its checks: test failed`、長い実行は
  `also: #13 In progress for 73 min, longer than usual: ...` です
- `doing` に出すのは道具の名前だけです。コマンドにはキーが入りうるので、通知には出しません。中身は `task log <番号>` で読めます
- 出さないもの: 利用の上限が戻るのを待つ Blocked、マージキューに入っている PR(キューが知らせます)、
  今の列に来た記録がこのマシンにないカード、Backlog、Ready

### 判断用の要点(digest)

In review、Blocked、replan のイベントには、人が判断するための要点 `digest` が入ります。task-hub が Issue に書く
レポートや replanner のコメントと同じ内容から、書くその場で作るので、GitHub を読み直しません。読む側も
`task show <番号> --full` を読まずに、イベントだけで判断できます。

| キー | 入るとき | 中身 |
|---|---|---|
| `verdict` | 自動レビューがあるとき | 自動レビューの判定(`pass`、`needs changes`、`blocked`) |
| `reason` | Blocked | 止まった理由の 1 行(`## Blocked` の 1 行目。選択肢のある質問ではその質問) |
| `doing` | slow | エージェントが今していること([止まっているものを知る](#止まっているものを知る)) |
| `choices` | Blocked で、エージェントが選択肢を書いたとき | `1. ...`、`2. ...`(おすすめには `(recommended)`)。`task send-back <番号> --choice` で答える |
| `report` | PR のない In review(research タスク) | Report の要点(`### Summary` の箇条書きを 1 行にしたもの。要点のない古いレポートは、最初の `###` 見出しより前) |
| `check` | レポートに `### How to check it yourself` があるとき | その最初の手順(番号を取って 1 行にしたもの)。手順を書けない変更では、その理由の 1 行 |
| `review` | レポートに Please review があるとき | 項目を最大 3 つ。多いときは `(+N more)` を足す |
| `decision` | replan | replanner の判定(`answered`、`human`、`goal-conflict`) |
| `question` / `answer` / `goal_change` | replan | 人への質問、replanner の答え、Goal の変更案 |
| `pr` | PR があるとき | PR の URL |

長さには上限があります。1 項目 120 文字、`reason`・`report`・`check`・`question`・`answer`・`goal_change` は 240 文字で切り、
`choices` は 1 つ 100 文字までで、最大 3 つです。選択肢のない 1 件の要点は 1000 文字に収まります。

`task events` に `--digest` を付けると(`--next`、`--follow`、引数なしのどれでも)、イベントの行の下に要点を
`  review: ...` のように字下げして出します。行に出ている `reason`、`decision`、`pr` は繰り返しません。
要点を持たない古いイベントには ``digest: none, run `task show <番号> --digest` `` と出ます。`--digest` なしの出力は
これまでと同じです。`--next --digest` の `next:` の行には `--digest` も付くので、続きも同じ形で読めます。

`task show <番号> --digest` は、同じ形の要点を Issue の最新のレポートと replanner のコメントから作ります(こちらは
GitHub を読みます)。要点のない古いイベントや、あとから確かめたいときに使います。replanner のコメントは、
最新のレポートと同じ Blocked の理由のものだけを使います。

### 通知(LLM なし)

task-hub は出来事を書くその場で、同じ内容を通知として出します。文面はイベントとその要点(digest)から組み立てる
だけで、LLM も GitHub も使いません。知らせを受けるために `/chief` を開いておく必要はありません。

- 見出し: `#<番号> <出来事>: <タイトル>`(例: `#41 In review: 保存できる項目に…`)
- 本文: 要点を `verdict: pass`、`reason: ...`、`report: ...`、`review: ...`、`decision: human`、`question: ...` のように 1 行ずつ。
  最後の行が PR の URL(あれば)
- 出し方: herdr が動いていれば `herdr notification show`(Blocked と replan は `--sound request`、ほかは
  `--sound done`)。herdr がなければ macOS の通知(`osascript` の `display notification`)、Windows のトースト、
  Linux の `notify-send`(Blocked と replan は `--urgency critical`)の順で、このマシンにあるもの。どれもなければ出しません。
  Rex のタブがあるタスクの Blocked と In review は、Rex のアプリが自分で通知します。そのときは、このマシンの通知を省きます([rex.md](rex.md#印と通知))
- スマートフォンへ: `[notify] ntfy` を書くと、上のこのマシンの通知に**加えて**、同じ見出しと本文を
  [ntfy](https://ntfy.sh) のトピックにも送ります(下記)

通知はイベントを書いたプロセス(実行中の `task _run`、`task watch`、`task`、`task start` など)がそのまま出します。
見張り役のプロセスを別に動かす必要はなく、`task watch` を止めていても、実行が終わった瞬間に届きます。通知のコマンドは
待たずに切り離して起動するので、通知が出せない、失敗する、止まったままになる、のどれでも task-hub の処理は
そのまま続きます(その通知は出ないだけです)。

`update` はタスクの出来事ではなく、task-hub 自身の新しい版です。`task watch` が 1 日 1 回まで origin のタグを確かめ、
新しい版を見つけたときに、その版について 1 回だけ出します(見出し `task-hub v0.7.0`。events.jsonl には書きません)。
更新は `task update` です([setup.md](setup.md#インストール))。

どの出来事で通知するかは `~/.config/task-hub/config.ini` の `[notify]` で変えられます:

```ini
[notify]
events = In review, Blocked, replan, Done, slow, reminder, checks failed, update, conflict, autopilot, over budget, agent fallback, runs on   ; 既定。列の名前か replan、slow、reminder、checks failed、over budget、update、マージキューの出来事をカンマ区切りで。空にすると通知しない
ntfy = https://ntfy.sh/<トピック>   ; 既定は空(送らない)。自分の ntfy サーバーなら https://<サーバー>/<トピック>
ntfy_token = tk_...                ; 任意。アクセス制御のあるトピックのトークン(Authorization: Bearer で送る)
```

通知は、このマシンで task-hub が書いた出来事だけです(events.jsonl と同じ)。2 台以上で 1 つのボードを使うときは、それぞれのマシンが
自分の分を知らせます。macOS で通知が見えないときは、
システム設定の「通知」で、herdr または「スクリプトエディタ」(osascript の通知はこの名前で出ます)が許可されて
いるか確かめます。

Blocked や In review を席にいないときにも知るための方法(ntfy、GitHub の通知メールなど)を比べた結果は
[notifications.md](notifications.md) にあります。

#### スマートフォンに届ける(ntfy)

`ntfy` を書くと、`events` に入っている出来事を ntfy のトピックにも送ります。スマートフォンの ntfy アプリで
そのトピックを購読しておけば、席を離れていても届きます。このマシンの通知(herdr、macOS など)はそのまま出ます。

- 送り方: ntfy の JSON での送信(サーバーの URL に POST し、トピックは本文に入れる)。見出しに日本語が入っても
  そのまま届きます。使うのは Python 標準ライブラリの `urllib` だけです
- 優先度: Blocked と replan は高(4)、ほかは既定(3)
- タップしたときに開く URL: PR があれば PR、なければ Issue(`[board] issues` から作ります)。`update` には付けません
- ボタン: `task intake` を設定していれば、実行が終わって In review になった通知に Merge、Reject、View PR の
  ボタンが付きます([スマートフォンから PR を承認する](#スマートフォンから-pr-を承認するボタン))
- 値が空、または `<サーバー>/<トピック>` の形でないときは送りません(それまでと同じ動き)

送るのも、通知のコマンドと同じく切り離した別のプロセス(`python -I -c`、待つのは 10 秒まで)です。サーバーが
落ちている、名前が引けない、つながったまま答えない、のどれでも、`task _run`、`task watch`、ほかのコマンドは
待たずにそのまま続きます(その通知が届かないだけで、エラーも出しません)。トピックの名前は知っている人なら
誰でも購読できるので、ntfy.sh を使うときは推測されにくい名前にするか、トークンで守ります。

## 毎日のまとめ(LLM なし)

`task digest` は、このマシンの `events.jsonl` と `metrics.jsonl` から、朝に見るまとめを出します。ボードを
見張らなくても、何が終わり、何がレビューを待ち、何が止まっているかがわかります。LLM も GitHub も使いません。

```sh
task digest              # 直近 24 時間
task digest --since 7d   # 期間は 90m、24h、7d のように
```

- `done`: 期間のうちに Done になったタスク(PR があれば PR)
- `in_review`: 今 In review のタスクと PR。期間より前に In review になったものも、まだ待っているので出します
- `blocked`: 今 Blocked のタスク。replanner が人への問い(`question:`)を書いていればそれ、なければ止まった理由(`reason:`)
- `running`: 今 In progress のタスクと、始まった時刻
- `runs:` の行: 期間のうちに終わった実行の数、結果ごとの数、トークン数、クレジット、かかった時間の合計(`task stats` と同じ記録)
- `board:` の行: ボードの URL(このマシンが前に読んだもの)

「今」は、このマシンが書いた出来事でいちばん新しい Status です。GitHub でカードを手で動かしたことは出来事に
ならないので、そのぶんは古いまま出ます(`[machine]` があれば、次の確認で出来事になります)。各グループは新しい順に 10 件まで出し、残りは件数だけ出します。`--since` は
100 年(`36500d`)までで、それより長い期間は使い方のエラーになります。

### 毎朝スマートフォンに送る

`[digest] at` に時刻(このマシンの時計で `HH:MM`)を書くと、`task watch` が毎日その時刻を過ぎた最初の確認
(1 分ごと)で、直近 24 時間のまとめを `[notify] ntfy` のトピックに送ります。見出しは件数
(`task-hub digest: 1 done, 2 in review, 1 blocked, 0 running`)、本文は `task digest` と同じグループ、
タップするとボードが開きます。送り方は通知の ntfy と同じです(切り離したプロセス、待つのは 10 秒まで)。

```ini
[digest]
at = 08:00   ; 既定は空(送らない)
```

- 1 日に 1 回だけ: 送る前に、送った日を `~/.local/state/task-hub/digest.json` に書きます。`task watch` を
  再起動しても、その日はもう送りません。送るのに失敗しても送り直しません(その日のまとめが届かないだけ)
- `task watch` が `at` の時刻に止まっていたときは、その日のうちに次に動いた最初の確認で送ります
- `at` が空なら何も送りません。`[notify] ntfy` が空なら送らず、`task watch` のログに 1 行書くだけです
- `08:00` の形でない値は、`task watch` の開始時にエラーで止まります(動いている間に書き換えたときは、その確認では送らず、直すまで待ちます)
- 本文は UTF-8 で 4096 バイトまでです(ntfy.sh はそれより長い本文を添付ファイルにします)。日本語の題は 1 文字 3 バイトなので、入りきらない行は切って `...` で終えます
- まとめを作るときに思わぬエラーが起きても、`task watch` は止まりません。ログにエラーを 1 行書き、その日は送り直しません

## スマートフォンからカードを作る(`task intake`)

`task intake` は ntfy のトピックを購読し続け、スマートフォンから送った文を Backlog のカードにします。カードを
作ったら、`[notify] ntfy` のトピックにカードの番号とリンクを返します。LLM は使いません。常駐のさせ方(Linux の
systemd)は [setup.md](setup.md#スマートフォンから登録するtask-intake) にあります。2 台以上で 1 つのボードを使うときは、
[1 台だけが受け取ります](setup.md#通知と電話を受け持つマシン)。

```ini
[notify]
ntfy = https://ntfy.sh/<通知のトピック>   ; 必須。サーバー、トークン、返事の送り先をここから使う
ntfy_token = tk_...                       ; 任意。購読にも使う

[intake]
topic = <登録のトピック>   ; 必須。[notify] ntfy と同じサーバーの、通知とは別のトピック(推測されにくい名前に)
secret = <合言葉>          ; 必須。16 文字以上、空白なし。python3 -c "import secrets; print(secrets.token_urlsafe(16))"
repo = owner/name          ; 任意。文に owner/name: がないときの作業先(Target repo)
```

### 送る文の形

ntfy アプリで登録のトピックを開き、次の形で送ります:

```
<合言葉> owner/name: ログイン画面のボタンを直す
スマートフォンで下のフッターに重なる。
```

| 部分 | 意味 |
|---|---|
| 1 語目 | 合言葉(`[intake] secret`)。完全に同じでなければ、その文は捨てる |
| `owner/name:`(任意) | 作業先のリポジトリ。なければ `[intake] repo`。どちらもなければ登録しない |
| 残り全部 | Goal(Issue の本文)。最後に「From the phone (`task intake`, ntfy message <id>, <時刻>).」を足す。合言葉は本文に入れない |
| タイトル | ntfy アプリの見出し(Title)を書けばそれ。なければ Goal の 1 行目(72 文字まで。長ければ語の切れ目で `...`) |

`owner/name:` は 2 語目が `<英数字と . _ ->/<同じ>:` の形のときだけ作業先と見なします(`fix http://...:` は Goal の
一部です)。リポジトリがあるかは登録のときには確かめず、始めたときに clone できなければ Blocked になります。返事の
`repo:` を見て、違っていればカードの Target repo 欄を直します。

### 安全のための決まり

- カードは必ず **Backlog** に作ります。Ready には動かしません。始めるのは、あなたがボードで Ready に移すか
  `task start <番号>` を実行したときだけです
- 公開の ntfy.sh のトピックは、名前を知っていれば誰でも読み書きできます。合言葉のない文、違う文は、
  ログに `intake: ignored: no secret (message <id>, <文字数> chars)` や `ignored: wrong secret` と 1 行書くだけで、
  カードも返事も作りません(本文はログに残しません)
- 合言葉は送った文としてトピックに残り、購読できる人には読めます。トピックの名前も推測されにくくするか、
  アクセス制御のある自分の ntfy サーバー(`ntfy_token`)を使います。漏れたと思ったら `secret` を変えて再起動します
- `[intake] topic` は `[notify] ntfy` のトピックと同じにできません(返事を自分で読まないため)

### 返事と記録

| こんなとき | ntfy への返事(`[notify] ntfy` のトピック) | ログの 1 行 |
|---|---|---|
| 登録した | `#<番号> Backlog: <タイトル>`、本文に `repo:` と `task start <番号>`。タップで Issue が開く | `intake: #<番号> Backlog in <repo>: ...` |
| Goal が空、作業先がない | `task intake: not registered`(理由つき、優先度 4) | `intake: rejected: ...` |
| GitHub に登録できなかった | 同上(`GitHub: ...`) | `intake: error: ...` |
| 合言葉がない、違う | なし | `intake: ignored: ...` |

返事は `[notify] events` に関係なく送ります(送った人が待っているため)。送り方は通知と同じ、切り離した別のプロセスです。

### つながりと取りこぼし

- ntfy の JSON の購読(`GET <サーバー>/<topic>/json?since=...`)を開いたままにします。120 秒何も来なければ
  切れたと見なしてつなぎ直します(ntfy は 45 秒ごとに keepalive を送ります)
- サーバーが落ちている、トークンが違う(`HTTPError: HTTP Error 403`)などは、`intake: ... connecting again in 5s` と
  記録して待ちます。待つ時間は失敗が続くたびに倍にし、300 秒までです
- 扱った最後の文の id を `~/.local/state/task-hub/intake.json` に書き、つなぎ直しや再起動のあとはその次の文から
  受け取ります(ntfy.sh が文を持っている 12 時間のうち)。初めて起動したときは、起動したあとの文だけです
- 1 つの文からカードを 2 枚作らないよう、id はカードを作る前に書きます。GitHub の失敗で登録できなかった文は
  もう一度は試さないので、送り直します

## スマートフォンから PR を承認する(ボタン)

`task intake` を設定していると、実行が終わって In review になったときの ntfy の通知に、ボタンが 3 つ付きます。
外出先でも、通知を 1 回タップするだけでマージキューに入れたり、PR を閉じたりできます。LLM は使いません。

| ボタン | すること | 付くとき |
|---|---|---|
| Merge | その PR をマージキューに入れる(`task merge <番号>` と同じ) | `[merge] queue = on` のときだけ |
| Reject | PR を閉じ、カードを Blocked にする(下記) | いつも |
| View PR | PR をブラウザで開く(task-hub には何も送らない) | いつも |

Merge と Reject は、ntfy アプリが `[intake] topic` に 1 行の文を送るボタンです(ntfy の `http` アクション)。
`task intake` がそれを受け取り、確かめてから実行し、`[notify] ntfy` のトピックに結果を返します。設定は
`task intake` と同じで、増えるものはありません。`task intake` を設定していない(`[intake] topic` か `secret` が
正しくない)ときは、ボタンは付かず、今までの通知のままです。

ボタンが付くのは、`task _run` が push して In review にした通知だけです(`task merge --cancel` で In review に
戻したときの通知などには付きません)。

### Reject のあと

Reject は PR を閉じ(`gh pr close`、「Rejected from the phone」のコメントつき)、マージキューに入っていれば外し、
Issue に「Rejected」のコメントを書いて、カードを **Blocked**(`rejected from the phone: the PR was closed`)にします。
Done にしないのは、Reject は「この PR は要らない」であって、タスクが済んだかは分からないからです。Issue も
ブランチも残るので、あとで次のどちらかを選びます。

- 直してほしいことを Issue にコメントしてから `task start <番号>` で再実行する(同じブランチで続け、新しい PR を開きます)
- やめるなら `task done <番号>`

In review、wait for merge、Blocked 以外のカード、実行中のカードには Reject は効きません(理由を返します)。

### 安全の仕組み

ボタンの文は、公開の ntfy.sh なら名前を知っている人が誰でも送れるトピックに届きます。そこで、ボタンごとに
使い捨てのトークンを付け、`task intake` が確かめてから動きます。

- ボタンの文は `task-hub <merge|reject> <カードの番号> <owner/name>#<PR の番号> <PR の先頭のコミット> <トークン>` です。
  トークンは、これらの値(する事、カード、リポジトリ、PR、コミット)の HMAC-SHA256 の先頭 32 文字です
- HMAC の鍵は、このマシンだけにある `~/.local/state/task-hub/action.key` です(初めて要るときに作る。0600。
  どこにも送りません)。`[intake] secret`(合言葉)は通知に入れません。鍵を消すと、それまでのボタンはすべて効かなくなります
- トークンは 1 つのカード、1 つの PR、1 つのコミット、1 つの操作にしか合いません。Merge のトークンで Reject はできず、
  別の PR にも使えません
- **古いコミット**: `task intake` はボタンを受けると `gh pr view` で PR の今の先頭のコミットを読み、トークンのものと
  違えば断ります。PR に新しい push があれば(競合の修正、再実行、手での push)、その前の通知のボタンでは承認できません。
  最新のコミットを見たうえで、`task merge <番号>` で入れます
- **使い捨て**: 実行したトークンは `~/.local/state/task-hub/intake-actions.json` に記録し、同じボタンを 2 度押しても
  2 回目は断ります(新しい順に 2000 個まで覚えます)。断ったとき(古い、閉じた PR など)や GitHub の失敗では記録しないので、
  理由を直せば同じボタンをもう一度押せます
- **偽物**: トークンが合わない文、ボタンの形でない文は、ログに 1 行書くだけで、何もせず、返事もしません
  (合言葉の違う文と同じく、外から確かめられないように)
- ボタンが送る先は `[intake] topic` です。サーバーがトークンを求めるとき(`[notify] ntfy_token`)は、ボタンが
  `Authorization` ヘッダーにそのトークンを持ちます。通知のトピックを読める人にはそのトークンも見えるので、
  `ntfy_token` は通知と登録の 2 つのトピックにだけ使えるものにします。トークンが漏れても、ボタンの HMAC の鍵は
  漏れないので、勝手にマージや Reject はできません
- Merge は承認するだけです。マージするのは、チェックが通ったあとのマージキューです(`--match-head-commit` で、
  チェックを通ったコミットに限ります)

### 返事と記録

| こんなとき | ntfy への返事(`[notify] ntfy` のトピック) | ログの 1 行 |
|---|---|---|
| Merge した | `#<番号> PR queued: <タイトル>`、本文にキューの位置 | `intake: queued <PR> at position <n>: merge #<番号> (...)` |
| もうキューにある | `#<番号> already queued: <タイトル>` | `intake: already queued: ...` |
| Reject した | `#<番号> rejected: <タイトル>` | `intake: closed <PR>, the card is Blocked: reject #<番号> (...)` |
| 使ったボタン、古いコミット、閉じた PR、キューがオフ、カードがない、など | `#<番号> merge refused`(または `reject refused`)、本文に理由(優先度 4) | `intake: refused: <理由>: ...` |
| GitHub の失敗 | 同上(`GitHub: ...`) | `intake: error: ...` |
| トークンが合わない、ボタンの形でない | なし | `intake: refused: forged token: ...`、`intake: refused: not a button's message ...` |

ログの 1 行には、する事、カード、PR、コミットの先頭 7 文字、ntfy の文の id が入ります。トークンは書きません。

## マージキュー

いくつものタスクを並べて動かすと、1 つの PR がマージされるたびに残りの PR が古くなり、main と競合します。
`[merge] queue = on` にすると、あなたが承認した PR を `task watch` が 1 つずつ base に追いつかせ、競合はエージェントに
解かせ、チェックが通ったらマージします。既定はオフで、オフのときは今までと何も変わりません(wait for merge の列も、
人がマージするまで待つだけの列のままです)。

```ini
[merge]
queue = on          ; 既定は off。キューを動かす
prefix = off        ; on: キューに入れていない In review の PR も、競合したら承認の前に解いておく(マージはしない)
checks = all        ; all(既定): PR のチェックをすべて待つ。required: ブランチの保護で必須のものだけ
ci_minutes = 60     ; チェックを待つ長さ(分)。過ぎたら Blocked
rerun = 1           ; 既定は 1: 落ちたチェックを同じコミットで 1 回だけ走らせ直す。0: すぐ Blocked
revert = on         ; 既定は on。キューがマージしたあとの base の CI を見て、そのマージで赤くなったら revert の PR を作る
resume = green      ; green(既定): 止めたキューは base が緑に戻るか task merge --resume で再開。ack: task merge --resume だけ
```

GitHub の Mac が付かないときだけ、このマシンでテストして進める設定もあります([手元のマシンで代わりにテストする](#手元のマシンで代わりにテストする))。

### キューに入れる

キューに入るのは、あなたが承認した PR だけです。入れ方は 2 つです。

- `task merge <番号>`: In review(または wait for merge、Blocked)のカードの PR をキューの最後に入れます。ボードに
  wait for merge の列があればカードをそこに動かし、なければ In review のままです。Blocked のカードを直したあとに
  入れ直すときも同じです
- カードを wait for merge の列に動かす(GitHub の画面やスマートフォンで): 次の確認でキューの最後に入ります(動かした順)
- In review の通知の Merge ボタンを押す(`task intake` が要ります。[スマートフォンから PR を承認する](#スマートフォンから-pr-を承認するボタン))
- `[autopilot]` に書いたリポジトリでは、自動レビューが `pass` の In review の PR を、task-hub があなたの代わりに入れます
  ([autopilot.md](autopilot.md))

`task merge` は今のキューを、`task merge <番号> --cancel` はキューから外します(wait for merge のカードは In review に
戻します)。カードを wait for merge(列がなければ In review)から別の列に動かしても外れます。

### 1 つずつ進める

`task watch`(と `task`)は、確認のたびにリポジトリごとにキューの先頭の PR だけを 1 段進めます。1 つがマージされると、
次の PR が取り込む base が変わるからです。

1. PR のブランチに今の base をマージします(`git merge origin/<base>`。2 つの親を持つ本当のマージコミット)。
   きれいに入れば push します。もう追いついていれば何もしません。push が失敗したら、マージコミットを worktree に
   残したまま(捨てません)理由を付けて Blocked にします。直してから入れ直すと、残したコミットを push します
2. 競合したら、タスクの worktree(PR のブランチ)でエージェントに解かせます(`task _fix`、[worker/CONFLICT.md](../worker/CONFLICT.md))。
   手で登録していた「競合を解く」タスクと同じ手順です: 両方の機能を残し、両方が足した番号付きの一覧(設計の決定事項など)は
   base の番号を残してこちらの番号を付け直します。エージェントはファイルを直してレポートを書くだけで、マージコミットと
   push は task-hub が行います(push が失敗したときは 1 と同じく、マージコミットを残して Blocked)。解けなかったら(エージェントが `## Blocked` を書いた、競合の印が残った、エージェントが
   自分でコミットや中止をした)、マージを取り消してカードを Blocked にします
3. PR のチェックを待ちます(`gh pr checks`)。落ちたら、まず落ちたジョブだけを 1 回走らせ直します(下の
   [落ちたチェックを走らせ直す](#落ちたチェックを走らせ直す))。同じコミットでまた落ちたら、そのチェックのリンクを付けて
   Blocked にします。PR の最後の
   コミットから 2 分たつまでは、チェックがまだ 1 つも出ていなくても、出てくるのを待ちます。`checks = required` なら
   必須のチェックだけを見ます。必須でないチェックが動いている、または落ちていても待たず、止めません
4. `gh pr view --json mergeable,mergeStateStatus` が `CLEAN`(`checks = required` なら、必須でないチェックが通っていない
   ときの `UNSTABLE` も)なら、チェックが通ったコミットのまま
   (`--match-head-commit`)`gh pr merge --merge` でマージし、カードを Done にして、次の PR に進みます。
   その間に base が進んでいれば(`BEHIND`、`DIRTY`)、1 に戻ります。
   `UNSTABLE` で、チェックはどれも落ちても動いてもいないときは、待って次の確認で見直します。GitHub が最後に終わった
   チェックを数えるのは数秒遅れるので、通った直後は `UNSTABLE` のままのことがあるからです。待つのは 3 と同じく
   `ci_minutes` までで、過ぎても `UNSTABLE` なら Blocked にします

競合を解いている間も、カードは wait for merge(または In review)のままです。`task list` には
`wait for merge › conflict-fix` と出て、`task log <番号>` に経過が残ります。Blocked にしたときは、理由を
`merge queue: ...` で始まる 1 行にして、Issue に `<!-- task-hub merge -->` のコメントを書きます(タスクのレポートではないので、
再実行のプロンプトには入りません)。直したら `task merge <番号>` でもう一度入れます。

### 落ちたチェックを走らせ直す

揺れるテストが 1 回落ちただけで、カードが止まらないようにします。`[merge] rerun = 1`(既定)のとき、チェックが落ちたら:

1. その PR の先頭のコミットでまだ走らせ直していなければ、落ちたチェックの GitHub Actions の run を
   `gh run rerun <run id> --failed` で走らせ直します。落ちたジョブだけが動きます。キューの項目にそのコミットを記録し、
   `ci-rerun` の出来事を書いて、チェックの段のまま待ちます。待つ長さ(`ci_minutes`)は走らせ直したときから数え直します
2. 同じコミットでまた落ちたら、今までどおり Blocked にします。理由は
   `check <名前> failed twice: <2 回目のリンク> (ran again once on the same commit)` です。走らせ直したあとに
   はじめて落ちたチェックは `failed` のままです
3. ブランチに新しいコミットが入ったら(base を取り込んだ、push した)、新しいコミットでもう一度 1 回だけ走らせ直します

次のときは走らせ直さず、今までどおりすぐ Blocked にします。

- `[merge] rerun = 0`
- 落ちたチェックのリンクが GitHub Actions の run でない(ほかの CI)。task-hub には走らせ直せません
- `gh run rerun` が失敗した(権限がない、古すぎる run など)。理由の最後に `; rerun failed: <gh のことば>` が付きます

落ちたチェックと同じ run に、まだ動いているジョブがあるときは、それが終わるのを待ってから走らせ直します。GitHub は、
動いている run を走らせ直せないからです。`checks = required` でも、同じ run の必須でないジョブを待ちます。
`ci_minutes` までに終わらなければ、`its checks did not finish in N min: ...` で Blocked にします。走らせ直した直後は、GitHub がまだ前の落ちた結果を返すことがあります。
そのリンクが走らせ直したときと同じなら、2 回目の失敗とは数えずに待ちます。

`task merge` のキューの表示の `rerun` の欄に、走らせ直したコミットの先頭 7 文字が出ます(まだなら空)。
`ci-rerun` は `[notify] events` の既定には入れていません。通知がほしいときは足してください。

走らせ直すときは、落ちたジョブのログから落ちたテストの名前を読み、`ci-rerun` の `tests` に残します。走らせ直した結果
(通った、また落ちた)は `ci-rerun-result` に残します。`task stats` の `flaky_tests` が、ときどき落ちるテストを多い順に
出します([usage.md](usage.md#ときどき落ちるテストtask-stats-の-flaky_tests))。名前を読めなくても、走らせ直しは変わりません。

### runner が付かなかったチェック

GitHub の hosted runner が足りないと、ジョブは 1 つも動かないまま、約 15 分で `cancelled` になります。変更とは関係がないので、
task-hub は失敗に数えず、もう一度動かします。PR のチェックでも、マージのあとの base の CI でも同じです。

1. run を `gh run rerun <run id> --failed` で動かし直し、`no-runner` の出来事を書いて待ちます。待つ長さ(`ci_minutes`)は
   数え直します。同じ run に動いているジョブがあれば、先にそれを待ちます
2. また runner が付かなければ、run ごとに 3 回まで繰り返します。`[merge] rerun` とは別に数えます。`rerun = 0` でも動かし直し、
   動いてから落ちたチェックは、いつもどおり扱います
3. 3 回でも付かなければ人に知らせます。PR のチェックならカードを Blocked に、base の CI なら `base-unchecked` の通知を
   出します。base の CI では revert の PR を作らず、キューも止めません。その base の CI は確かめられていないので、手で動かし直してください

見分け方は次のとおりです。

- PR のチェック: `cancelled` のチェックの annotation に `The job was not acquired by Runner ...` がある
- base の CI: run は `failure` で、ジョブが `cancelled`、step も runner もない。動いて落ちたジョブが 1 つでもあれば、本当の失敗です

GitHub に聞くのは、結果ごとに 1 回だけです。新しい push の run が止めた `cancelled`(`concurrency`)の扱いは変わりません。
base が先に進んでいたら動かし直しません。新しいコミットの CI がこのマージも確かめるうえ、`concurrency` があると新しい方を止めてしまうからです。

### 手元のマシンで代わりにテストする

GitHub の Mac が足りないと、テストが始まらないまま、1 枚のマージが 1 時間以上止まることがあります。
リポジトリごとにコマンドを書いておくと、そのときだけ task-hub を動かしているマシンでテストし、通ればキューを進めます。
既定はオフです。macOS と Linux で、`[sandbox] mode = off` のときだけ使えます。

```ini
[merge]
queue = on
jyoka/task-hub.local_ci = python3 tests/ci/local.py   ; 動かすコマンド。リポジトリの一番上で動く
jyoka/task-hub.local_ci_check = macos/test            ; 代わりになるチェック(ワークフロー名/チェック名)
local_ci_minutes = 60                                 ; 時間の上限(分)。既定は 60
```

値の中の空白のあとの `;` と `#` は、設定ファイルのコメントになります。コマンドをつなぐときは `&&` を使います。

使う前に確かめること:

- コマンドが使う道具(task-hub なら `cargo`、`node`、`npm`、`ruff`)が、`task watch` の `PATH` にある。
  足りないと、手元のテストは失敗になります
- PR のコードを、あなたのマシンであなたの権限で動かしてよい。`gh` のログインなど、ホームのファイルはテストからも読めます

進み方:

1. キューの先頭の PR で、`local_ci_check` のチェックに runner が付かなかったら、手元のテストを始めます(`local-ci-start`)。
   GitHub の動かし直しは今までどおり同時に行い、先に緑が出たほうで進みます
2. 手元で通ったら、そのチェックだけを済んだものとします。ほかのチェック(`windows` など)は GitHub の緑を待ちます
3. 手元で落ちても Blocked にはしません。GitHub の結果を待ち、GitHub も 3 回で終わったら Blocked にして、
   手元で落ちたテストの名前を理由に足します
4. どちらの結果も、コミット、コマンド、件数、時間を PR に 1 回コメントします

次のときは、手元の結果を使いません。

- PR に新しいコミットが入った、または base が進んだ。GitHub の動かし直しにも runner が付かなければ、base を取り込んでやり直します
- そのチェックが、同じコミットで GitHub で動いて落ちた
- GitHub がマージを断った(ブランチの保護など)。GitHub の CI を待ちます

次の PR では始めません。理由は `task merge` の `local_ci` の表に出ます。

- fork からの PR、`task/<番号>` でないブランチの PR、`gh` にログインしている人のほかが作った PR
- `.github/` か `tests/ci/` を変えた PR。テストの決まりが変わるため
- worktree のパスに空白がある(ホームのパスに空白がある)とき

テストの動き方:

- `~/.local/share/task-hub/worktrees/local-ci-*` の専用の worktree で、低い優先度(`nice`)で動きます。1 台で同時に 1 つだけで、終わったら消します
- 環境変数は `PATH`、`HOME`、`LANG` など決めた名前だけを渡します。ほかに要るものはコマンドの中に書きます
  (`NAME=value command`。コメントでは値を `***` にします)。`TASK_LOCAL_CI_BASE` に base のコミットが入ります
- `task watch` を止めても続き、次の `task watch` が結果を使います。マシンの再起動などで消えたら、1 回だけやり直します
- 時間の上限を過ぎたとき、`task merge <番号> --cancel` のとき、GitHub が先に終わったときは、始めたプロセスを子も含めて止めます
- 出力は `~/.local/state/task-hub/logs/local-ci-<番号>.log` に残ります(カードごとに最後の 1 回)
- 件数は、出力の `4 passed, 0 failed, 2 skipped` の形の最後の行から読みます(pytest も同じ形)。通ったかは終了コードで決めます

マージのあとの base の CI の見方と revert は変わりません。手元の結果で base を緑とは数えません。

### 承認していない PR の競合

キューに入れていない In review の PR が base と競合したら、`conflict` の出来事を 1 回書いて通知します(PR のコミットごとに
1 回)。毎分すでに読んでいるマージの確認(REST)の `mergeable_state` を見るだけなので、GitHub の呼び出しは増えません。
`[merge] prefix = on` なら、そのまま競合を解いて push しておきます(カードは In review のまま。マージはしません)。

### 出来事

| `event` | いつ | `reason` |
|---|---|---|
| `queued` | キューに入った | キューの何番目か |
| `updated` | base をマージして push した(競合を解いたときも) | 何をどこにマージしたか、解いたファイル |
| `conflict-fix` | 競合を解くエージェントを始めた | 競合したファイル |
| `ci-wait` | チェックを待ち始めた(コミットごとに 1 回) | 待っているチェック(GitHub がまだ `UNSTABLE` のときは `waiting for GitHub to count its finished checks`) |
| `ci-rerun` | 落ちたチェックを走らせ直した(コミットごとに 1 回。`sha` にそのコミット) | 落ちたチェックとコミット |
| `no-runner` | GitHub の runner が付かなかった CI を、もう一度動かした(`sha` にそのコミット) | チェックかワークフローの名前、何回目か |
| `local-ci-start` | GitHub の runner が付かず、手元のマシンでテストを始めた(`sha` にそのコミット) | チェックの名前とコミット |
| `local-ci-passed`、`local-ci-failed` | 手元のテストが通った、落ちた(時間切れも。`tests` に落ちたテスト) | 件数、時間、落ちたわけ |
| `merged` | マージした(すぐあとに `Done` も出る) | マージ先。手元のテストで進めたときは、そのチェック |
| `Blocked` | 止めた(いつもの Status の出来事) | `merge queue: ...` |
| `conflict` | キューにない In review の PR が競合した | 競合した base |
| `reverted` | キューのマージで base の CI が赤くなり、revert の PR を作った(`pr` がその PR) | 落ちた base、元の PR、落ちた実行のリンク |
| `base-unchecked` | マージのあとの base の CI に runner が付かず、動かし直すのをやめた(revert はしない) | base、元の PR、実行のリンク |
| `branch` | マージした PR の `task/<番号>` を GitHub から消した、または残した(`action` が `deleted`、`kept`、`failed`) | 何をしたか、残したわけ |

どれも `task events`、`/chief`(`--only` に足したもの)、ntfy(`[notify] events` に足したもの)から見えます。通知の既定には
`conflict` と(いつもの)`Blocked`、`Done` が入っています(`ci-rerun`、`no-runner`、`local-ci-*` は入っていません)。`reverted` と `base-unchecked` は `[notify] events` に関係なくいつも通知します。

### 止まったとき

| 理由(`merge queue: ...`) | 対処 |
|---|---|
| `the conflict fixer could not resolve them: ...` | エージェントが人の判断を求めました。手で解くか、Goal に答えを書いて Ready に戻し、終わったら `task merge` |
| `conflict markers are left in ...`、`the conflict fixer ended the merge itself ...`、`the conflict fix did not resolve the conflicts ...` | 解けませんでした(マージは取り消してあります)。`task log <番号>` を読み、手で解いて push してから `task merge` |
| `check <名前> failed: <リンク>` | リンクのチェックを直します。PR に push すれば、`task merge` でまた入れられます |
| `check <名前> failed twice: <リンク> (ran again once on the same commit)` | 走らせ直しても落ちました。揺れるだけのテストでないか、リンクの 2 回目の結果を読んで直します。直して push してから `task merge` |
| `GitHub had no runner for <名前>, 3 reruns included; it never ran: ...` | GitHub の runner が足りず、チェックが一度も動いていません。[GitHub の状態](https://www.githubstatus.com/)を見て、時間をおいてから `task merge` |
| `...; tested on this machine meanwhile, it failed: ...` | 手元のテストも落ちました。`~/.local/state/task-hub/logs/local-ci-<番号>.log` を読み、環境の違いか、変更のせいかを確かめます |
| `...; rerun failed: ...` | 落ちたチェックを走らせ直せませんでした(権限、古すぎる run など)。手で `gh run rerun <run id> --failed` をするか、直して push してから `task merge` |
| `its checks did not finish in N min: ...` | チェックが止まっていないか確かめます。長いなら `[merge] ci_minutes` を延ばします |
| `GitHub does not allow the merge (BLOCKED: ...)` | 必須のレビューやブランチのルールが足りません。満たしてから `task merge` |
| `GitHub does not allow the merge (UNSTABLE: ...)` | チェックはどれも落ちていないのに、`ci_minutes` を過ぎても GitHub が `UNSTABLE` のままでした。PR の画面でチェックを確かめてから `task merge` |
| `its PR was closed without merging`、`its PR is a draft` | PR を開き直す、または Ready for review にしてから `task merge` |

チェックを待つ間や、GitHub がまだ計算中(`UNKNOWN`、チェックが通った直後の `UNSTABLE`)のときは、キューの同じリポジトリのほかの PR も待ちます。
別のリポジトリのキューは止まりません。

### マージで base が赤くなったとき(revert)

人が見ていない間にマージするので、悪いマージはすぐに、目に見える形で戻します。`[merge] revert = on`(既定)のとき、
キューがマージした PR ごとに、base のそのマージコミットの CI(GitHub Actions の実行、`gh run list --commit`)を
次の確認から見ます。

1. 実行が終わるまで待ちます(`ci_minutes` まで。過ぎたら見るのをやめます)。最初の確認で実行が 1 つもなければ、
   その base には CI がないとして見ません。ワークフローごとに一番新しい実行だけを数えます(再実行は前の実行の代わり)。
   `cancelled` は通ったとも落ちたとも数えません
2. すべて通れば(`skipped` は通ったと数えますが、1 つは `success` が要ります)終わりです。落ちたものがなく、
   `cancelled` のもの(新しいマージの実行が `cancel-in-progress` で止めた、など)があれば、何もせずに見るのをやめます。
   そのあとの実行は、あとのマージを見るときに数えます
3. 落ちた(`failure`、`timed_out`、`startup_failure`)ワークフローがあれば、まず `failure` の実行のジョブを 1 回読みます。
   runner が付かなかっただけなら、戻さずにもう一度動かします([runner が付かなかったチェック](#runner-が付かなかったチェック))。
   本当に落ちていれば、マージの直前のコミット(マージコミットの
   1 つ目の親)の同じワークフローを見ます。そこで動いていない、`cancelled`、`skipped`、runner が付かなかったなら、その前のコミットを見ます
   (1 つ目の親をたどって 10 コミットまで)。通ったか落ちたかが分かる一番近いコミットで落ちていたものは、このマージのせいでは
   ないので戻しません。落ちたワークフローがすべてそうなら、何もせずに見るのをやめます。そのコミットでまだ動いて
   いれば、終わるまで待ちます。10 コミットのどれでも通ったか落ちたかが分からないワークフローは、落ちていなかったと数えます
4. このマージで新しく落ちたなら、次をします
   - base の今の先頭から `task-hub/revert-<マージコミットの先頭 12 文字>` のブランチを作り、`git revert -m 1 <マージコミット>` を
     して push し、base への PR を開きます(タイトルは `Revert "<カードのタイトル>"`、本文に落ちた実行のリンク)。
     base には push しません。force-push もしません。マージするかは人が決めます
   - タスクの Issue(もう閉じています)に `<!-- task-hub merge -->` のコメントで、落ちた実行と revert の PR を書きます
   - `reverted` の出来事を書きます。`[notify] events` に関係なく通知し、ntfy には優先度 5(最高)で、元の PR と revert の
     PR の 2 つのリンクを付けて送ります
   - そのリポジトリのキューを止めます(下記)

revert の PR は 1 つのマージにつき 1 つだけです。途中で GitHub が失敗しても、次の確認でブランチから PR を探してから
作るので、2 つ目はできません。base が先に進んでいて `git revert` が競合したときは PR を作らず、理由を付けて同じように
知らせ、キューを止めます(手で戻します)。止めたあとにキューが続けてマージした PR は、直前のコミット(戻すマージ)で
もう落ちているので、2 つ目の revert にはなりません。

止めたキューのリポジトリでは、先頭の PR を進めず、`task watch` が `the queue of <リポジトリ> is paused: ...` と出します。
`task merge` の一覧にも `paused` として出ます。再開するのは次のときです。

| `[merge] resume` | 再開するとき |
|---|---|
| `green`(既定) | base の一番新しい実行のコミット(戻したマージ以外)のワークフローがすべて通った(revert の PR か直す PR をマージした)とき。または `task merge --resume <owner/name>` |
| `ack` | `task merge --resume <owner/name>` だけ(あなたが確かめてから) |

`green` のときは、止めたリポジトリごとに 1 分に `gh run list` を 1 回足します。
### マージしたあとのブランチ

カードを Done にするとき、マージ済みの PR の `task/<番号>` を GitHub から消します。リポジトリの設定
「Automatically delete head branches」がオフでも、ブランチが残らないようにするためです。消すのは次のときです。

- マージキューがマージしたとき
- 人が GitHub でマージした PR を、マージの確認(`task` の同期)が見つけて Done にしたとき
- PR の「Closes ...」で Issue が閉じ、GitHub がカードを Done にしたあと、同期が後片付けするとき(このマシンで動かしたカード)
- In review、wait for merge、Blocked のカードを `task done` したとき(PR がマージ済みなら)

次のときは消しません。マージは成功のままで、理由を出来事 `branch` に残します。

| `reason` | わけ |
|---|---|
| `kept task/<番号> on GitHub: it is at <コミット>, not at the merged PR's <コミット>` | マージのあとにコミットが足されました。消すとそのコミットが失われます |
| `kept task/<番号> on GitHub: an open PR is based on it` | そのブランチに向けた開いている PR があります。消すと GitHub がその PR を閉じます |
| `could not delete task/<番号> on GitHub: <gh のことば>` | 権限がない、ブランチのルールで守られているなど。手で消します |

マージしていない PR、開いている PR のブランチは消しません。消したときは `action: deleted` の `branch` を書きます。
すでにない(GitHub の設定が消した)ときは何も書きません。`branch` は `[notify] events` の既定には入れていません。

設定がオフのリポジトリは、`task` と `task watch` が 1 日に 1 回、次の 1 行で知らせます。対象は、In review か
wait for merge のカードのあるリポジトリと、`[autopilot] repos` のリポジトリです。

```
settings: <repo> keeps merged branches (GitHub's "Automatically delete head branches" is off); task-hub deletes task/<id> itself, but turn it on: https://github.com/<repo>/settings
```

## 実行の結果を集計する

`task stats` は、このマシンで終わった実行を集計します(0.6 から記録しています)。列ごとの件数、エージェントごとの
件数と所要時間の中央値、自動レビューの最初の判定と差し戻しで直った数、差し戻しをやめた理由(`review_stops`。
`limit`、`repeated`、`no change`、`not converging`、`few blocking`。[task-format.md](task-format.md#自動レビューの差し戻し))、
Blocked の理由、replanner の判定、
`slow` の出来事が出た実行の数(自動で止めるかを決める材料)、マージキューが走らせ直したときに落ちたテスト(`ci_reruns`、
`flaky_tests`。[usage.md](usage.md#ときどき落ちるテストtask-stats-の-flaky_tests))、PR の大きさ(ベースから分かれた時点からの変更行数の中央値と、大きい順の 3 件)、エージェントの使用量(下記)です。10〜15 分でレビューできる
数百行を大きく超えるタスクが続くなら、分け方を見直す合図です(基準は `/task` と `/chief` のスキルにあります)。
Blocked の理由は次のどれかです。

| 理由 | 意味 |
|---|---|
| `agent` | エージェント自身が `## Blocked` を書いた |
| `review` | 自動レビューが通らなかった(`blocked`、判定なし、差し戻しをやめたあとも `needs changes` など) |
| `no report` | エージェントがレポートを書かずに終わった |
| `no changes` | レポートはあるが、ファイルを変えなかった |
| `start` | 開始できなかった(Target repo、Base branch、`[env]` など) |
| `setup` | `[setup]` の準備が失敗した、または git が無視しないファイルを残した |
| `balance` | Goal の `paid api:` の残高が足りなかった、または `[balance]` の確認が失敗した([予算と残高](#予算と残高)) |
| `finish error` | 終了処理(push、PR、GitHub への書き込み)が失敗した |

### エージェントの使用量

実行の記録の `usage` は、エージェントを起動するたびに 1 件です(`role` は `agent` / `agent retry after review` /
`reviewer` / `replanner`)。`agent`(エージェント名)と `seconds` は必ず入ります。エージェントの CLI の記録を読めたときだけ、
Claude Code なら `calls`(API 呼び出しの数。サブエージェントの分を含む)、`input`、`cache_creation`、`cache_read`、
`output`(トークン数)、`subagent_calls`、`models` が、pi なら `calls`、`input`、`cache_creation`、`cache_read`、`output`、
`cost`(USD。pi がモデルの価格から計算した値)、`models` が、Kiro なら `calls`(リクエスト数)、`credits`(小数 2 桁)、`models`
が入ります。Kiro の記録にはトークン数がないので、トークンの欄はありません。ほかのエージェント(codex など)では秒数だけです。
読めたときは、ログ(herdr のタブと `task log`)にも起動ごとに 1 行出ます:

```
== agent used 42 calls, 1.2M tokens (18k out), 3 subagent calls, models claude-opus-5-5
== agent used 12 calls, 410k tokens (9.8k out), $0.4210, models gpt-5.5
== agent used 64 calls, 19.21 credits, models auto
```

pi の記録は `~/.pi/agent/sessions/` のセッションのファイルです(`PI_CODING_AGENT_SESSION_DIR` か `PI_CODING_AGENT_DIR` が
あればそちら。pi の `settings.json` の `sessionDir` は読みません)。最初の行の `cwd` がその worktree のファイルだけを開き、
時刻がその起動の間の、使用量のある行(assistant の返事、圧縮の要約、キャッシュの温め)を 1 回の呼び出しとして数えます。
pi は再開(`--session-id`)で同じファイルに書き足すので、前の起動の行は時刻で外れます。ChatGPT のアカウントで動かす
`openai-codex` でも pi は価格から `cost` を出します。実際の請求とは違うことがあります。

`task stats` の `tokens:` の行は、トークン数を測れた実行の数と、1 実行あたりのトークン数(input、cache_creation、
cache_read、output の合計)と呼び出し数の中央値です。測れなかった実行(記録を始める前のもの、Claude Code 以外)の数も
出します。Kiro の実行はトークン 0 としては数えず、`credits:` の行に、クレジットを測れた実行の数と 1 実行あたりの
クレジットの中央値を出します。`cost:` の行は、費用を測れた実行(今は pi だけ)の数と、1 実行あたりの費用の中央値です。
`over budget:` の行は、出来事 `over budget` の数です。`roles` は役割ごとの起動回数、トークンを測れた回数、秒数とトークン数の中央値、
`heaviest` はトークン数の多い 3 実行です。
起動の間にその worktree で動いた Claude Code と pi の呼び出しと kiro-cli の会話は、すべてその起動の分として数えます(エージェント自身が
起動したものも、あなたが同じ worktree で `claude` を開いたものも)。予算を超えたときは出来事を出すだけです(下記)。
止めるかどうかは、この数字と `over budget` の数を見て決めます。

### 予算と残高

**予算**: エージェントを起動し終えるたびに、その実行のここまでの使用量(`usage` の合計)を予算と比べます。
再開した実行では、再開のあとの分だけです(`metrics.jsonl` の `usage` と同じ。前の分は落ちた `task _run` のメモリにありました)。超えた
ものがあれば、出来事 `over budget` を出して通知します。測るものは 4 つで、出来事は測るものごとに実行 1 回につき 1 回です。
今は知らせるだけで、実行は止めません。

| 測るもの | 予算(Goal に `Budget` がないとき) |
|---|---|
| 時間(起動ごとの `seconds` の合計) | そのエージェントの終わった実行の中央値の 10 倍、最低 1 時間。実績が 10 件未満なら 3 時間 |
| トークン(Claude Code、pi) | 中央値の 5 倍、最低 200 万。実績が 10 件未満なら 2000 万 |
| 費用(USD、pi) | 中央値の 5 倍、最低 $1。実績が 10 件未満なら $10 |
| クレジット(Kiro) | 中央値の 5 倍、最低 5。実績が 10 件未満なら 20 |

- 実績は `metrics.jsonl` の、同じエージェント(カードの Agent)の実行です。エージェントが動かなかった実行
  (`blocked_by` が `start`、`setup`、`balance`)は数えません
- カードごとの予算は Goal の `Budget` の見出しに書きます([task-format.md](task-format.md#budget-予算と有料-api))。
  書いたものだけが上の表の代わりになります
- 値はコードの定数です。設定はありません(`slow` と同じ理由です。決定事項 19)
- 確かめるのは起動が終わったときです。1 回の起動が長いと、出来事はその起動が終わるまで出ません。
  長さは `slow` が実行中に知らせます
- `reason` は `used 25.1M tokens, over 20.0M tokens (5 x the median of 30 runs of claude)` のような 1 行です

**残高**: Goal の `Budget` に `paid api: openai` と書いたカードは、`[setup]` のあと、エージェントを起動する前に、
`[balance]` のその名前のコマンドで残高を確かめます。

```ini
[balance]
openai = python3 scripts/check_openai_balance.py   ; 例。worktree で動く。0 で終われば足りている
```

- コマンドは worktree で、`[setup]` と同じように動きます(`sh -c`、Windows は PowerShell。`[sandbox]` ではエージェントの
  ユーザー)。リポジトリの `.env`(`[env]` で写したもの)も読めます
- 0 で終われば足りています。0 以外なら、エージェントを起動せずに Blocked にします。理由には終了コードと見る場所だけが入ります
  (``not enough balance on openai ([balance] openai exited 3, see `task log 12`); add credit, then move the card to Ready again``)
- コマンドの出力は、手元の実行のログ(`task log <番号>`)だけに書きます。Issue、出来事、通知には出しません。
  ログでも、`pass_env` の値とキーの形をしたものは `***` にします
- 60 秒で終わらなければ止めて、Blocked にします
- `[balance]` にその名前がないと、開始の前に Blocked にします(`could not start: ...`)
- 再開した実行では、もう一度は確かめません(確かめるのは最初から始めるときだけです)

OpenAI には API キーで残高を読む公式の API が見当たりません(2026-10-26 に調べた範囲)。確かめ方は
リポジトリごとに決めます。たとえば、いちばん安いモデルに 1 トークンだけの要求を送り、429 の
`insufficient_quota` が返れば 0 以外で終わるスクリプトです。わずかに費用がかかります。

1 行が 1 回の実行の JSON なので、細かく見たいときは `metrics.jsonl` をそのまま読めます。replanner の自動で Ready に
戻す段階に進むか、reviewer をどのエージェントにするかは、この数字を見て決めます。

## 弱い PC で重くないか測る

`task watch` の常駐のメモリと CPU、`task list` の時間は `tests/bench.py` で測ります。手順、目安、今わかっている値は
[benchmark.md](benchmark.md) にあります。

## 保存場所

| 内容 | 場所 |
|---|---|
| タスク(ボード) | GitHub: Issue リポジトリと Project(非公開) |
| 設定 | `~/.config/task-hub/config.ini` |
| 実行中の情報 | `~/.local/state/task-hub/runs/<番号>.json`(このマシンだけ) |
| エージェントの利用の上限が戻る時刻([利用の上限で止まった](#利用の上限で止まった)) | `~/.local/state/task-hub/limits/<エージェント>.json` |
| マージキュー(キュー、CI を見ているマージ、止めたリポジトリ) | `~/.local/state/task-hub/merge-queue.json`(このマシンだけ) |
| 手元のマシンでのテスト([手元のマシンで代わりにテストする](#手元のマシンで代わりにテストする)) | `~/.local/state/task-hub/local-ci/`(動いている間と結果を読むまで)、`logs/local-ci-<番号>.log` |
| 作業先のリポジトリの「マージしたらブランチを消す」設定(1 日 1 回読む) | `~/.local/state/task-hub/repo-settings.json` |
| ログ | `~/.local/state/task-hub/logs/<番号>.log` |
| 実行ごとの記録(`task stats` が集計) | `~/.local/state/task-hub/metrics.jsonl` |
| トリガーが作ったものの記録([triggers.md](triggers.md)) | `~/.local/state/task-hub/triggers.json` |
| 毎日のまとめを送った日 | `~/.local/state/task-hub/digest.json` |
| `task watch` の最後の確認の時刻 | `~/.local/state/task-hub/watch.json` |
| `keep_awake` が効かないと最後に知らせた理由 | `~/.local/state/task-hub/keep-awake.json` |
| 直近に読んだボード(`task list` が共有) | `~/.local/state/task-hub/board-cache.json`、`board-meta.json` |
| リポジトリのクローン | `~/.local/share/task-hub/repos/<owner>/<name>` |
| worktree | `~/.local/share/task-hub/worktrees/<番号>` |
| プロンプト | `~/.local/share/task-hub/prompts/<番号>.md` |
| GitHub に書ききれなかったレポートと、Issue に出ないまま置き換わったレポートの全文([task-format.md](task-format.md#task-hub-のレポートコメント))。自動では消さない | `~/.local/share/task-hub/reports/<番号>-<中身のハッシュ>.md` |

## カードが Blocked になった

理由は Issue の最新の task-hub コメント(`task show <番号>` でも見られます)に書かれています。よくある理由:

再実行は元のリポジトリと worktree で続けます。最初の実行後に Target repo を変えると開始を拒否します。
元の値に戻すか、別のリポジトリの仕事を新しいタスクとして登録してください。`task done` の片付けは保存した
実行情報に従うので、カードの Target repo を変えても元の worktree とローカルブランチを片付けます。

| 理由 | 対処 |
|---|---|
| エージェント自身が書いた行(`## Blocked` から) | 求められたものを与えます。Issue の本文に答えを書き足すか、環境を修正します |
| `agent exited without a report (exit N)` | `task log <番号>` を読みます。多くの場合、エージェントがクラッシュした、ログインしていない、または予算を使い切ったのが原因です |
| `the watchdog stopped the agent: no output and no CPU used` | エージェントが 45 分以上黙っていて、その子孫も CPU を使っていませんでした(下の「黙って止まったコマンド」)。`task log <番号>` の `== watchdog:` の行の前を読みます |
| `agent wrote a report but changed no files` | エージェントはやることがないと判断しました。Goal を明確にします |
| `automated review did not pass after ...`、`automated review stopped after ...: <止まった条件>` | 自動レビューの `needs changes` が、差し戻しのあとも残りました([task-format.md](task-format.md#自動レビューの差し戻し))。Issue のレポートの最後の `## Suggested instructions` を読み、よければそのまま Ready に戻します。指摘が誤りなら、そのコメントを直すか、理由をコメントに書いてから戻します |
| `automated review: blocked: ...` | reviewer が、人にしか出せない情報が要ると判断しました。求められたものを Issue に書いてから Ready に戻します |
| `the run stopped unexpectedly again, after resuming once at <段階>` | `task _run` プロセスが予期せず止まり(クラッシュ、kill、Mac の再起動、herdr のペインを閉じた)、task-hub が 1 回だけ再開しましたが、再開した実行もまた止まりました。`task log <番号>` で止まったところを見てから Ready に戻します |
| `the run stopped unexpectedly; not resumed: <わけ>` | `task _run` プロセスが止まりましたが、再開しませんでした。わけは、Ctrl-C で止めた(`it was stopped with Ctrl-C`)、worktree が消えた、worktree で誰かがコミットした(`HEAD moved`)、続けるのに要る記録やプロンプトがない、などです。直してから Ready に戻します |
| `the run stopped unexpectedly; could not resume it: <わけ>` | 再開しようとしましたが、起動できませんでした(残ったエージェントが止まらない、herdr のタブが開かない、など)。わけを直してから Ready に戻します |
| `usage limit of <エージェント>; task-hub resumes it at <時刻>` | エージェントが利用の上限に当たりました。何もしなくてかまいません。時刻を過ぎると task-hub が止まった段階から続けます([利用の上限で止まった](#利用の上限で止まった)) |
| `the usage limit of <エージェント> reset, but the run does not go on: <わけ>`、`usage limit of <エージェント> (until <時刻>), after waiting for it 3 times: not resumed` | 上限は戻りましたが、続けられませんでした(worktree が消えた、誰かがコミットした、1 つの実行で 3 回より多く上限に当たった、など)。`task log <番号>` を見てから Ready に戻します |
| `the run stopped unexpectedly` | 実行は終わっていましたが、カードを動かす前に GitHub に届きませんでした。残ったレポートはこのコメントに載っています。再開した実行が終わったあとでも、この理由です |
| `no run of this task on this machine` | カードが手で In progress に移されましたが、このマシンでは何も動いていません。Ready に移してください。2 台以上で使っているのに `[machine]` を書いていないときにも出ます([setup.md](setup.md#2-台以上で-1-つのボードを使うmachine)) |
| `could not start: ...` | クローン、worktree の準備、カードの Target repo や Agent に問題があります。`gh auth status` とカードの欄を確認します |
| `could not start: git -C ... could not lock config file .git/config: File exists` | 別の git が、同じリポジトリのクローンの設定を 10 秒を超えて書いているか、途中で落ちた git がロックを残しています。`~/.local/share/task-hub/repos/<owner>/<name>` で動いている git がないことを確かめてから、その `.git/config.lock` を消して Ready に戻します。task-hub は、使用中かもしれないので消しません |
| `could not start: the run did not start in herdr tab ...` | herdr のペインが 16 秒の間に `task _run` を始めませんでした(シェルが立ち上がらない、など)。そのタブを見てから Ready に戻します(戻すと、そのタブは閉じます)。あとからそのタブで実行が始まることはありません |
| `could not start: branch X is not on GitHub ...` | Base branch が GitHub にありません(push していない、マージ後に削除された)。push してから Ready に戻します。別のブランチに変えたいときは、欄を書き換えます(すでに `task/<番号>` を push していたら次の行のとおり) |
| `could not start: Base branch was changed after the first run ...` | 前の実行が `task/<番号>` を GitHub に push した後で Base branch を書き換えました。そのブランチと PR は前のベースから作られているので続けられません。欄を元に戻すか、PR を閉じてブランチ `task/<番号>` を GitHub で削除してから Ready に戻します(新しいベースから作り直します) |

その後、カードを Ready に戻します(または `task start <番号>`)。再実行は同じブランチと PR で作業を続け、
エージェントには前回の実行が止まった理由が伝えられます。

## 利用の上限で止まった

Claude Code などのエージェントは、利用の上限(5 時間の枠など)に当たると `You've hit your session limit · resets 7:40am (Asia/Tokyo)`
のように言って止まります。task-hub はこの文から戻る時刻を読み、次のようにします。

1. カードを Blocked にし、理由に `usage limit of claude; task-hub resumes it at 07:42 JST` のように再開の時刻を書きます。
   時刻はエージェントの言った時刻の 2 分後を、このマシンのタイムゾーンで出します。出来事 `limit` も書きます
2. 上限の間は、同じエージェントの Ready のカードを始めません。`task` と `task list` の `waits_for` に
   `usage limit of claude (until 07:42 JST)` と出し、`limit: the usage limit of claude holds until 07:42 JST; ...` の行も出します。
   上限で待つカードの Status は `Blocked › usage limit, until 07:42 JST` と出ます。ほかのエージェントのカードは始まります。
   2 台以上で同じアカウントを使うときは、`shared_limits` でほかのマシンの上限でも待たせられます([setup.md](setup.md#どのマシンに割り当たるか))
3. 時刻を過ぎた最初の確認(`task watch` なら 1 分以内)が、止まった段階から続けます。カードは In progress に戻り、
   出来事 `resumed` を書きます。実装エージェントなら会話の続き(Claude Code の `--resume`)から、reviewer か Goldfish の視点なら
   レビューのやり直しからです。Issue のレポートには `Waited for the usage limit of claude once.` の 1 行が入ります

読むのは、実装エージェント、差し戻し、reviewer、Goldfish の各視点、replanner の出力のうち、失敗で終わった起動の最後の 10 行です。
replanner が上限に当たったときは、カードはすでにエージェント自身の理由で Blocked なので、仕分けをせずに上限だけを記録します
(新しいカードは時刻まで待ちます)。読む形は Claude Code の文で、ほかの形(時刻のない文、知らないタイムゾーン、Windows で
タイムゾーンのデータがない)は今までどおり `agent exited without a report` などの Blocked です。上限の待ちは、予期せず止まった
実行の 1 回だけの再開には数えません。1 つの実行が 3 回より多く上限に当たったら、読み違いの恐れがあるので人に渡します。

上限の前でも急ぐなら、カードの Agent 欄をほかのエージェントに変えるか、`task start <番号>` で最初からやり直します
(同じエージェントなら、時刻まで待ってから始まります)。この動きを止めるには、設定に書きます。

```ini
[runner]
limit_resume = off   ; 既定は on。off では上限の文を読まず、今までどおりの Blocked にする
```

## 作ったばかりのタスクが `task N not found on the board` になる

GitHub の Project の一覧への反映が遅れています。カードそのものは Project に載っています。まれに 20 分以上
遅れたことがありました。ブラウザで Project を開き、そのカードを別の列に動かす(Ready に移すなど)と、すぐに
一覧に出ました。

GitHub の障害で起きることがあります。ステータスページ([githubstatus.com](https://www.githubstatus.com/))を
確認してください。2026-09-23 には「Users may experience stale Project search results」という障害が出ていて、
その間は新しく追加したカードが何時間も一覧に出ませんでした。この場合は、GitHub の復旧を待ちます。

## `queue: N Ready task(s) waiting, all M slots busy`

正常な状態です。M は同時に動かすタスクの数(`[runner] parallel`、既定 5)です。実行中のタスクが終わると、次の確認(`task watch` なら 1 分以内)で開始されます。

## `error: GraphQL: API rate limit exceeded`

GitHub Projects は GraphQL API だけで操作でき、GraphQL には 1 時間あたり 5000 ポイントの利用上限があります
(アカウント全体で共有)。task-hub は必要な欄だけを取るので、`task` 1 回は約 2 ポイント、`task watch` は 1 時間で
約 60 ポイントです。mod や拡張の窓は直近に読んだボードを共有するので、窓が増えてもほとんど増えません
(「ボードの読み取りを共有する」)。上限に届くのは、ほかのツールやエージェントが重い呼び出しを繰り返しているときです。たとえば
`gh project item-list` と `gh project field-list` は 1 回で 101 ポイント使います。上限に届いても `task watch` は止まらず、
エラーを表示して次の確認を続けます。上限は区切りの時刻に回復します。残りと回復の時刻は次で分かります
(`gh api rate_limit` は上限中でも「残り 5000」と表示することがあり、当てになりません):

```
gh api graphql -f query='{rateLimit{used remaining resetAt}}'
```

## その他の GitHub のエラー

`gh` が GitHub を読み取れませんでした(ログインしていない、アクセス権がない、リポジトリ名が変わった)。
カードはそのまま保たれます。`gh auth status` を実行してください。

## `the Project is missing: ...` / `the board is not configured`

Project の欄や選択肢、または設定ファイルが足りていません。[setup.md](setup.md) の「GitHub 側の準備」を見て、
表示された名前のものを追加してください。追加したら `task list --max-age 0` で読み直します(欄の id は 1 時間取っておくため)。

## PR をマージせずに閉じた

task-hub はカードを動かしません(確認するのは PR がマージされたかどうかだけです)。
やり直すならカードを Ready に戻し、やめるなら Issue を閉じてください。

## 実行中のタスクを止める

`task stop <番号>` を打ちます。実行が herdr のタブ、Rex、バックグラウンドのどれで動いていても使えます。herdr のタブなら、
そのタブの Ctrl-C でも同じです。やめるなら、そのあと `task done <番号>` です(下の「タスクを取り消す」)。

| 止めたとき | どうなるか |
|---|---|
| エージェントが動いている | エージェントを止め、途中までの変更を push して、カードを Blocked にします |
| `[setup]` のコマンドが動いている | そのコマンドと、そこから始まったものを止めてから終わります(最大 20 秒ほど)。push はしません。次の確認でカードが Blocked になります |
| そのほか、エージェントの外(git、GitHub の呼び出し) | その場で終わります。push はせず、変更は worktree に残ります。次の確認でカードが Blocked になります |
| マージキューの競合の解消(`conflict-fix`) | マージを取り消します。何も push せず、カードを Blocked にします |
| 止めている途中(もう一度打った) | 何もしません(`is already stopping (no-op)`)。push の途中で切らないためです |
| 動いていない | 何もしません(`is not running on this machine (no-op)`)。終了コードは 0 です |
| 別のマシンで動いている(`[machine]` があるとき) | そのマシンに送ります。届いたか分からなければエラーで終わります([setup.md](setup.md#ほかのマシンのログを読む止める)) |
| 始まったばかりで、プロセスがまだない | `is only starting` のエラーです。数秒待ってもう一度打ちます |
| Windows | `task stop` は使えません。何も送らず、エラーで終わります([windows.md](windows.md#mac-との違い)) |

止めた実行は、自動では再開しません。

ペインを閉じても止まりません。予期せず止まった実行(クラッシュ、kill、Mac の再起動、ペインを閉じた)は、次の確認で
task-hub が 1 回だけ自動で再開します。カードは In progress のままで、続きは止まった段階(エージェント、レビュー、
差し戻し、finish)からです。新しいタブ(またはバックグラウンド)で動き、Issue のレポートに `Resumed once at <段階>` の
1 行が入ります。出来事 `resumed` も出ますが、既定では通知しません(`[notify] events` に `resumed` を足せば通知します)。
再開した実行もまた止まったら、`the run stopped unexpectedly again, after resuming once at <段階>` として Blocked になります。

### 黙って止まったコマンド

エージェントの出力が 45 分なく、エージェントが動かしたコマンド(その子孫)も前の確認から CPU を使っていなければ、
`task _run` がそのコマンドを止めます(SIGTERM、10 秒後に SIGKILL)。エージェント自身は止めないので、
コマンドの失敗を受け取って続けます。ログには次の行が出ます。

```text
== watchdog: no output for 45 min and no CPU used by what the agent started: stopping it (4242 sleep)
```

CPU を使って黙っているコマンド(出力しない長いテストやビルド)は止めません。止めたあと(止めるものがなければ 45 分から)
さらに 10 分黙っていて、子孫も CPU を使っていなければ、エージェントも止め(`== watchdog: no output for 55 min: stopping the agent`)、
その場で 1 回だけ再開します(上の予期せず止まった実行の再開と同じ 1 回に数えます)。再開したエージェントも止められると、
カードは Blocked になります。しきい値は設定できません(決定事項 19)。Windows では子孫の CPU が分からないので、watchdog は
何も止めません。

## タスクを取り消す

Issue を閉じるか、`task done <番号>` を実行します。そのタスクの herdr のタブ(またはタスク専用の workspace)を閉じ、worktree を削除し、
カードを Done にします。task-hub の clone の中のブランチ `task/<番号>` も消しますが、GitHub のブランチと PR は残ります。
必要であれば、GitHub 上で PR をクローズしてください。

このマシンにしかない変更が worktree に残っているときは、カードは Done になりますが、worktree とブランチは消しません
([片付けで残した変更](#片付けで残した変更))。

## 同時実行数の上限を変更する

`~/.config/task-hub/config.ini` の `[runner]` に `parallel = <数>` を書きます(1 以上、既定 5)。次の確認から
その数まで始めます。エージェントの CLI は 1 つで数百 MB のメモリを使うので、性能の低い PC では 1 か 2 にします。
0 や数でない値を書くと、`error: [runner] parallel must be a whole number, 1 or more` で止まります。

## 実行中にマシンを眠らせない(`keep_awake`)

`~/.config/task-hub/config.ini` の `[runner]` に `keep_awake` を書くと、マシンが自動で眠るのを防ぎます。画面は今までどおり消えます。

| 値 | 自動のスリープを防ぐ間 |
|---|---|
| `off`(既定) | 防がない |
| `runs` | カードの実行と、マージキューの競合の解消が動いている間 |
| `always` | `runs` の間に加えて、`task watch` が動いている間 |

- 実行ごとに 1 つずつ防ぐので、2 枚が同時に動くときは、両方が終わるまで続きます
- 実行や `task watch` を強制終了しても、防ぐプロセスは残りません
- 利用の上限で止まって待つ間、手元のマシンでの CI のテスト、`task check` と `task review` の間は、`runs` では防ぎません
- `task watch` は、書き換えた値を次の確認で読みます。動いている実行には効かず、次の実行から効きます
- マシンの電源の設定は変えません。`sudo` も使いません

効いているかは、実行中に次で見ます。

| OS | 使う命令 | 確かめ方 |
|---|---|---|
| Mac | `caffeinate -i` | `pmset -g assertions` に `caffeinate` の `PreventUserIdleSystemSleep` が出る |
| Linux | `systemd-inhibit` | `systemd-inhibit --list` に `task-hub` が出る |

### 効かない場合

| 場合 | 起きること |
|---|---|
| ノート PC のふたを閉じた | 眠ります。防ぐのは、操作がないときの自動のスリープだけです |
| 手でスリープを選んだ | Mac は眠ります。Linux の systemd 257 以上では、実行の間の `systemctl suspend` が断られます |
| systemd が 257 より古い Linux | デスクトップ(GNOME など)が自分で眠るときは、防げないことがあります。古い systemd は、同じユーザーが頼んだ防止を無視するためです |
| ログインの画面のないサービスから動かす Linux | systemd がスリープの防止を断ることがあります。そのときは弱い防止(`idle`)だけを使い、実行のログに 1 行書きます。systemd 自身の自動のスリープ(`IdleAction`)だけに効きます |
| Windows | 対応していません。Windows の電源の設定で、眠らないようにします |

Mac は本物で確かめました(macOS 26、2027-01-02)。**Linux は本物では未確認です。** 偽物の `systemd-inhibit` のテストと、
[systemd の変更履歴](https://github.com/systemd/systemd/blob/main/NEWS)(257 の節)、
[systemd の文書](https://systemd.io/INHIBITOR_LOCKS/)、systemd と GNOME のコードから書いています。

### `keep_awake: ...; this machine may sleep by itself while a task runs`

防げていません。実行はそのまま続きます。実行のログに 1 回出し、通知も出します。通知は、同じ理由なら 1 回だけです。
`[notify] events` に書いていなくても出ます。

| 文 | すること |
|---|---|
| `[runner] keep_awake must be off, runs or always; got ...` | 値を直します。直すまでは `off` と同じです |
| `... cannot be run` | その命令が `PATH` にあるかを見ます。systemd のない Linux では使えません |
| `... ended (...)` | かっこの中が理由です。その実行では、もう防ぎません。次の実行でまた試します。`task watch` の分は、再起動するとまた試します |
| `keep_awake works on macOS and Linux only` | Windows です。`keep_awake` の行を消します |

## ディスクの整理

worktree と、clone の中のブランチ `task/<番号>` は、タスクが完了すると削除されます。消せなかったときは
`cleanup: task <番号>: ...; trying again at the next check` と表示し、次の確認でやり直します(0.6 より前に完了したタスクの
ブランチは残っていることがあります。`git -C ~/.local/share/task-hub/repos/<owner>/<name> branch --list 'task/*'` で
確かめ、完了済みのものは `git branch -D` で消せます)。`~/.local/share/task-hub/repos/` 内のクローンは次の実行を
速くするために残されています。残した変更(次の節)がないことを確かめてから削除してください。

### 片付けで残した変更

カードが Done になる、アーカイブされる、Project から外されると、task-hub はその worktree とブランチを片付けます。
ただし、次のどれかがあるときは何も消しません。

- コミットしていないファイル(変えたもの、消したもの、新しいもの。git が無視するファイルは数えません)
- push していないコミット(`origin` のどのブランチにも、clone のほかのブランチにもなく、GitHub も持っていないもの)
- git が読めない worktree、GitHub に確かめられなかったコミット

`task` を動かすたびに `cleanup: task <番号>: kept <worktree>: 2 files not committed (...), only on this machine. ...` と
出します。`task watch` は、残したものが変わったときだけ出します。出来事 `cleanup`(`action` は `kept`)も同じときに
1 回書きます(`[notify] events` の既定には入れていません)。

どうするかは、次の 3 つから選びます。

- **残す**: worktree でコミットし、`task/<番号>` に push します。次の確認で片付きます
- **捨てる**: 出力にあるコマンド(`git ... worktree remove --force ...`)を動かします。次の確認で片付きます
- **続ける**: カードをボードに戻して Ready にします。残した worktree の続きから始まります
