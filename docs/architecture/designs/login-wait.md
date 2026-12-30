# ログイン切れのカードを Ready で待たせる

設計メモです(2026-12-25)。カードのエージェントも代わりもログアウトしているとき、Blocked にせず Ready で待たせます。
1 回だけ知らせ、ログインしたら `task watch` が始めます。コードはまだありません。

**このマシンだけなら、コードは要りません。** `[runner] fallback`(決定事項 45)で、記録にある 20 件は防げた見込みです。
fallback は #164 で入りました(リリースは 0.16.1 の次の版)。先に入れるのは「タスクの分け方」の 0 です。1 のコードは、Kiro しか使えない人のためのものです。

## 何を、なぜ

2026-12-25 に、このマシンの `events.jsonl` と `metrics.jsonl` で確かめました。

| 確かめたこと | 結果 |
|---|---|
| `kiro` のログアウトで Blocked になった開始 | 11/17〜12/13 に 20 件 |
| そのあと人が始め直した 17 件 | 16 件が `claude`、1 件が `kiro`(413 秒後に Ready)。claude の 16 件は 15 件が In review、1 件がレビューで Blocked |
| 残りの 3 件 | 走らせ直さず Done |
| そのとき `claude` は動いたか | 20 件とも、前後 283 秒以内に始まった別か同じカードの claude の実行が In review まで進んだ |
| 全部のエージェントがログアウトしていた例 | 見つからない |
| 入っている版 | v0.17.0(`7dd7920`)。`ready_agent` がない。fallback は 12/7 の `0f1a385` で、どのタグにも入っていない |

- 今の `config.ini` に `fallback` を書いても、v0.17.0 は読まない。`agent fallback` の出来事が 0 件なのもこのため
- 当時の `[check] claude` の結果は残っていない。「防げた見込み」は、claude の実行が進んだことからの推測
- コードが要るのは次の 2 つの場面
  - Kiro しか使えない人。Kiro 版のインストーラは `agent = kiro` と `[check] kiro` を書き、`fallback` は書かない
    (`kiro/install-board`)。ログインが切れるたびに Blocked になる。件数は未確認(手元の記録にない)
  - 全部のエージェントが同時にログアウトしたとき。このマシンでは 0 件
- やらないこと: 新しい列、常駐、コマンド、設定。始めたあとの認証切れ。reviewer と replanner のログアウト(理由は「入れないもの」)

## 変わる部品(HLD)

部品は増えません。「同期と開始」が、使用量の上限(`agent_limits`)と同じ形で、もう 1 つの待つ理由を持ちます。

```mermaid
flowchart TB
    recheck["login_checks(新規)<br/>同期の最初。待っているエージェントごとに ready_agent を 1 回"] --> board["tasks(変更)<br/>待つエージェントの Ready のカードの waits_for に足す"]
    board --> start["sync の開始のループ(変更)<br/>waits_for のないカードだけ"]
    start --> ready{"launch の ready_agent(既存)<br/>カードのエージェント → fallback の順"}
    ready -- "どれか通った" --> run["始める(今までどおり)"]
    ready -- "全部だめで、カードのエージェントが終了コード 1" --> wait["note_login(新規)<br/>Ready のまま。最初の 1 枚だけ出来事 login"]
    ready -- "ほかの失敗" --> blocked["Blocked(今までどおり)"]
    wait -. "次の同期" .-> recheck
```

## 流れ(LLD)

### どの失敗で待つか

`[check]` は人が書くコマンドで、出す文が決まっていません。文ではなく終了コードで分けます。

| `[check]` の結果 | 扱い |
|---|---|
| 終了コード 1 | 待つ。`check_ready` が `LoggedOut`(`RuntimeError` の子、`agent` を持つ)を投げる |
| ほかの終了コード、コマンドがない、引用符の間違い、60 秒の時間切れ | 今までどおり Blocked |
| `[agents]` や `fallback` にない名前 | 今までどおり Blocked(`[check]` より前に分かる) |

- 1 にするのは、ログアウト中の `kiro-cli whoami`(出来事の記録)と `claude auth status`(docs/agents.md)がどちらも 1 だから
- 見分けきれないものもある。`claude auth statuss` という書き間違いも 1 で終わる(2026-12-25 に確認)
- その守り: 通知、`task`、`task list`、`task start` の `login:` の行に、**動かしたコマンドと出力の最後の行**を必ず出す。
  書き間違いなら `unknown command` のような文がそこに見える

### 待つ、確かめ直す、始める

1. `ready_agent` は今の順のまま。カードのエージェント、`fallback` の順に確かめ、**全部だめなときだけ**待つ。
   カードのエージェントの失敗が `LoggedOut` なら、理由に代わりの名前を足して `LoggedOut` のまま投げ直す
2. `sync` の except は、`e.agent` がカードのエージェントなら `note_login` を呼び、カードを動かさない。
   コメントも metrics の `blocked_by: start` も書かない。同じ同期の残りの同じエージェントのカードは、確かめずに飛ばす
3. 次の同期から `tasks()` が `waits_for` に `login of kiro (since 18:02 JST)` を足す。待ち先のあるカードと同じ扱いになる
4. `login_checks` は、ボードを読む前に、待っているエージェントごとに `ready_agent` を 1 回呼ぶ。通ればファイルを消し、
   その同期でカードが始まる。`LoggedOut` なら待ち続ける。ほかの失敗でも消す(`launch` がいつもの理由で Blocked にする)
5. 同期の終わりに、そのエージェントの Ready のカードが 1 枚もなければファイルを消す。用のない確かめを続けず、
   次に切れたときにまた知らせるため

### 確かめの回数と時間

- Ready が 10 枚でも、同じエージェントの確かめは 1 回の同期に 1 回。代わりがあれば、その数だけ増える
- 次に確かめるのは、**かかった時間の 20 倍**が過ぎてから(`next`)。1.7 秒なら 34 秒後なので毎分、12 秒なら 4 分後。
  確かめが `task watch` の時間に占めるのは、待っているエージェントごとに約 5% まで
- 返事のないコマンドは 60 秒で切れる。手順 4 のとおり Blocked に進むので、毎分は繰り返さない
- 人が打った `task`、`task start`、`task send-back`(`started_here`)は `next` を待たずに確かめる

### 枠と順番

待つカードは `launch` の前に外れるので、枠を使いません。例外は切れたことに初めて気づいた同期です。開始の候補は先に枠の数だけ
切り出すので、別のエージェントのカードが次の同期(約 1 分後)に回ることがあります。1 回だけなので、ループは作り直しません。

### `task start` の出力

```text
task:
  id: 432
  status: Ready
  waits_for: login of kiro (since 18:02 JST) (it starts by itself once they are done)
login: agent "kiro" is not ready: `kiro-cli whoami` exited 1: Not logged in; its Ready cards wait. Log in with `kiro-cli login`: the next check of `task watch` (or `task`) starts them. To start one now: task start <id> --agent <name>
```

- `login:` は 1 行にする。Claude Code の mod は、空白 2 つで始まる行をカードとして読む(`parse.ts`)
- ログインのコマンドを出すのは `kiro`(`kiro-cli login`)と `claude`(`claude auth login`)だけ。ほかは「log <名前> in」
- すでに Ready のカードへの `task start <id>` は、**ログイン待ちのときだけ**、Status を書かずに `sync(started_here=True)` へ進む。
  `task watch` を動かしていない人が、ログインのあとに同じコマンドで始められる。ほかの Ready は今までどおり no-op。
  `--agent <名前>` は今も Ready のカードに使えるので、変えない

### 通知は 1 回

- `note_login` はファイルを新しく作れたときだけ(`open(..., "x")`)、出来事 `login` を出す。ファイルが残るので、
  `task watch` を再起動しても、`task start` と同時に気づいても 1 回。通ればファイルが消えるので、次に切れたらまた知らせる
- 通知は `[notify] events` に `login` か **`Blocked`** があれば出す。`events = In review, Blocked` と書いている人は、
  今は Blocked で知らされている。`login` を既定に足すだけだと、その人に何も届かなくなる
- `kiro/task-events-watch` の `WANTED` と `/chief` の `--only` に `login` を足す。どちらも今は Blocked で気づいている

## 入れないもの

| 場面 | 今の動き(コードで確認) | 入れない理由 |
|---|---|---|
| 名前で書いた reviewer と replanner | `launch` の `check_ready` で Blocked | 代わりがなく、確かめ直しを別に持つことになる。既定の `agent` はカードのエージェントに従うので、待つ対象に入る |
| 競合の解消(`launch_fix`) | 失敗は `sync` か `merge_queue` が受け、次の同期でまた試す。カードは動かない | もう待っている。足りないのは通知だけ |
| 再開(`relaunch`、`limit_relaunch`) | `[check]` を動かさずに起動する。ログアウト中ならレポートなしの Blocked になる見込み(推測) | 途中の作業がある。`resumed` は全部で 4 回だけ |
| `task check`、`task review` | その場で失敗を返す | 人が見ている |

始めたあとの認証切れは範囲の外です。見分けるには CLI ごとの文を読む必要があり、途中の変更や PR に重ねて走らせるおそれがあります
(agent-fallback.md と同じ判断)。claude の「no report」は 11/13 以降 9 件で、10〜14 秒で終わったものが 5 件です。
この 5 件は `[check] claude` があれば始める前に分かった見込みです(12/7 の 2 件のほかは、原因を確かめていません)。

## データ

| ファイル | 書く者 | 読む者 | 形式 |
|---|---|---|---|
| `state/logins/<エージェント>.json`(新規) | `sync` だけ(`note_login`、`login_checks`)。`task watch` と手で打った `task` が重なることはある | `tasks()`、`login_lines`(`task`、`task list`) | `{"since": "<ISO の時刻>", "next": "<ISO の時刻>", "said": "<失敗の 1 行>"}` |
| `events.jsonl` | `emit` | 今までどおり | `login`(`agent`、`reason`)が増える。`id` は最初に待ったカード |

- 更新は `write_atomic`。重なったときに起きうるのは、確かめが 1 回増えるか、待ちが 1 回の同期だけ延びること
- `said` は `check_ready` の文で、`[check]` のコマンドも出力も入らない
- 名前がファイル名に使えないエージェント(`note_limit` と同じ `[\w.-]+` の外)は、今までどおり Blocked

## 外部の呼び出しと費用

- GitHub の呼び出しは増えない。`task watch` は 1 時間約 60 ポイントのまま。待つ 1 枚ごとに、Blocked のコメントと Status の
  書き込みが減る。ログイン待ちの Ready に `task start` を打ったときだけ、同期のボードの読み取り(1 ポイント)が増える
- 手元では、待つ間だけ `kiro-cli whoami`(約 1.7 秒)が毎分 1 回。一晩 8 時間で約 480 回、合わせて約 14 分。
  `claude auth status` は 0.1〜0.5 秒(2026-12-25)。`kiro-cli whoami` を毎分呼んで制限にかからないかは未確認

## 失敗したとき

- ファイルを書けない: `OSError` として、今までどおり Blocked。読めないファイルは待ちなしとして扱い、`launch` が確かめる
- **いちばんの危険は、待っていることに気づかないこと。** 通知は失敗しても同期を止めないので、届かないことがある。Ready は `needs_you` に数えない。通知、`waits_for`、`login:` の行で補う

## 互換性

- `[check]` を書いていない人は何も変わらない。書いている人は、Blocked のかわりに Ready で待つ
- 古い `bin/task`: 新しいファイルを読まず、今までどおり Blocked にする
- task-rs: `state/limits/` と同じく読まない。Ready とだけ見える。`board-cache.json` と `runs/` の形式は変わらない
- Kiro の拡張と Claude Code の mod: `waits_for` をそのまま出すので、直さなくてよい
- Windows: `check_ready` は同じ関数。時刻は `shown_time` を使う

## 確かめ方

`tests/test_task.py` に、偽物の GitHub と `check_script` で足します。

- 終了コード 1: Ready のまま、コメントなし、エージェントは起動しない。通るようにして `task` を打つと In review
- 同じエージェントの Ready が 3 枚: 確かめは 1 回の同期に 1 回、`login` は 1 件。別のエージェントのカードは次の同期までに始まる
- もう一度 `task`(再起動の代わり): `login` は増えない。回復してからまた切れると 2 件目
- 終了コード 2 と、ないコマンド: Blocked。待っている間にコマンドがなくなった: Blocked
- 代わりが通る: 待たない。待っている間に代わりがログインした: 代わりで始まる
- 確かめが遅い: `next` の前の `task watch` は確かめない。手で打った `task start` は確かめる(`TASK_NOW`)
- ログイン待ちの Ready への `task start <id>` は始める。ほかの Ready は no-op。`events = In review, Blocked` でも通知が出る
- 終了コード 1 で Blocked を期待する今のテスト 2 つ(`test_failing_check_blocks_...`、`test_no_ready_fallback_blocks_...`)は書き直す

## タスクの分け方

| 順 | 中身 | 受け入れ条件 |
|---|---|---|
| 0(コードなし) | fallback の入った版をリリースして `task update`。自分の設定で `fallback = kiro, claude` にする | 入った版に `ready_agent` がある。次に kiro が切れたとき `agent fallback` が出て claude で始まる |
| 1(0 のあと。1 PR) | このメモの全部。コード、テスト、docs、`WANTED`、`/chief` | 上の「確かめ方」が通る。`[check]` のない設定で開始が変わらない |

1 は分けません。待たせるだけの PR は、通知がない間、気づかれずに止まるためです。大きさはコード 80 行くらいです(推測)。

## HLD・LLD に入れる変更

- hld.md: 「同期と開始」の責任に「ログアウトしたエージェントの Ready のカードを待たせる」
- lld.md: 4.1(`login_checks`、始めない条件)、4.2(`LoggedOut`)、5 章(`state/logins/`、出来事 `login`)、9 章(約束を 1 つ)
- design.md: 決定事項を 1 つ足す。45 のうち「代わりも全部だめなら Blocked」だけを変える。ほかの決定は変えない
- agents.md、setup.md、operations.md、usage.md、kiro-ide.md、kiro-quickstart.md、windows.md: 「失敗したら Blocked」の説明

## ドキュメントとのずれ

- lld.md の 9 章の 19 は `[runner] readiness` の既定を `off` と書いているが、コードは `warn`(`READINESS_DEFAULT`)

## 決めてほしいこと

1. **1 のコードを今作るか。** おすすめは、0 だけ先に入れて 1 は見送ること。このマシンの 20 件は 0 で足りる見込みのため。
   作るのは、Kiro だけを使う人が同じ Blocked で困っているか、0 のあとにも「not ready」の Blocked が出たとき。
   ほかの人に配る版の手間を今なくしたいなら、待たずに作ってよい
2. **`fallback = kiro, claude` にするか。** おすすめは、する。kiro が切れている間は Claude の使用量が増えるが、
   始め直した 17 件のうち 16 件は、人の手でも claude を選んでいた
