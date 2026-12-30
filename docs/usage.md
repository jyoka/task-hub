# 使い方の詳細

[README](../README.ja.md) の続きです。タスクの頼み方、設定、役割、手元に残るものを書きます。セットアップは [setup.md](setup.md)、
全体の仕組みは [architecture/hld.md](architecture/hld.md) にあります。

## タスクの頼み方

### Goal に書くこと

エージェントが見るのは Goal(Issue の本文)とリポジトリだけです。会話で決まったことは、すべて Goal に書きます。

- 何をするか、なぜか。関係するファイル、決まったこと、制約、やらないこと
- **受け入れ条件**: エージェントと reviewer が 1 つずつ確かめられるチェックリスト
- **`### Ready conditions`**(任意): 開始前にそろっているべきこと。依存するタスクとそこから使うもの、決まっているべき
  仕様、`.env` のキーなど。エージェントは最初にこれを確かめ、足りなければ何も変えずに Blocked で止まります

Ready に移す前に `task check <番号>`(着手前チェック)を動かすと、文脈を持たないエージェント(Goldfish)が Goal とコードだけを読み、
実装に取りかかれるかを GO / NO-GO で判定します。NO-GO なら、Goal に足す文言案が Issue のコメントに付きます
([task-format.md](task-format.md#着手前チェックtask-check))。

### 大きさと分け方

1 つのタスクは、単独でレビュー・マージ・取り消しができる 1 つの関心ごとにします(10〜15 分でレビューできる PR が
目安)。性質の違う作業(機能、バグ、開発環境、ドキュメント)は分け、同じファイルを触る作業はまとめます(分けると
PR 同士が競合します)。`/task` と `/chief` はこの基準で分け方を提案し、分けたタスクには「PR #23 follow-up (1/3): ...」
のような共通の接頭辞を付けます。

新しいプロダクトを作るときや、作業先リポジトリに `docs/architecture.md` がないとき、`/chief` はカードに分ける前に
Architecture Brief の下書きを作って確かめます。Brief は、アーキテクチャの 7 つの関門(基盤リソース、IaC、パッケージング、
実行と編成、CI/CD、設定と秘密情報、可観測性)をどう決めたか、今はやらないなら理由と見直すきっかけを書く文書です。
Brief を書くこと自体を最初のカードにします([architecture-brief.md](architecture-brief.md))。

### 前後関係

前のタスクのコードや結論が必要なタスクには、GitHub の「Blocked by」を付けます。

```
task new --title "検索 API を使う画面" --repo owner/app --blocked-by 12 --goal-file goal.md
```

- 待っているタスクは Ready にしておいて構いません。#12 が完了として閉じる(PR のマージ、`task done`)と自動で始まります。
  開始時に最新のベースから作業を始めるので、#12 の PR がマージされていれば、その変更を前提に作業できます。
- 待ち先が「not planned」や「duplicate」で閉じた場合は、前提が届いていないので待ち続けます。不要ならリンクを外します。
- `/task` と `/chief` は、分けたタスクに前後関係があれば付けます。Issue の画面の Relationships から付けても同じです。
- 本文の `Blocked by` や `Ready conditions` の見出しの下にだけ書かれた番号(`task new` を通さずに作った Issue)も、
  ボード上の開いたカードなら開始を待たせ、`waits_for` に「only in the body: link it」と出します。
- to-prd や to-issues など、ほかのスキルからボードに作るときの手順は [docs/issue-tracker.md](issue-tracker.md) にあります。

### そのほかの頼み方

| やりたいこと | 方法 |
|---|---|
| 調べもの(コードを変えない)を頼む | `task new --research ...`、または `/task` や `/chief` に「調べて」と頼む。レポートが成果物になり、PR なしで In review になる。読み終えたら `task done` |
| main ではなく作業中のブランチから始める | カードの Base branch 欄にブランチ名を書く(push 済みのもの)。PR もそのブランチに向けて出る |
| このタスクだけ別のエージェントを使う | カードの Agent 欄に書く、または `task start --agent kiro` |
| 外出先のスマートフォンから登録する | `task intake` を常駐させ、ntfy アプリで `<合言葉> owner/name: やること` を送る。Backlog にでき、番号とリンクが返ってくる([operations.md](operations.md#スマートフォンからカードを作るtask-intake)) |
| エージェントを使わない雑務を管理する | Project の「+ Add item」で下書きのカードを作る。Issue ではないカードを task-hub は無視する |

## 設定

`~/.config/task-hub/config.ini` です。全体は [docs/setup.md](setup.md)、エージェントごとの設定は [docs/agents.md](agents.md) にあります。

```ini
[runner]
agent = claude          ; このマシンのデフォルトの worker
reviewer = agent        ; PR の前の自動レビュー。agent(既定。省略も同じ)= worker と同じエージェントを新しいコンテキストで。off で外す
replanner = agent       ; worker 自身の Blocked を仕分けて Issue にコメントする
parallel = 5            ; 同時に動かすタスクの数(既定 5)。性能の低い PC では 1 か 2 にする
review_retries = 2      ; needs changes で worker に差し戻す回数(既定 2。レビューは最大 3 回。0 で差し戻さない)
review_stop_blocking = 3 ; 差し戻しのあとの blocking がこの件数以下なら、差し戻さず人に回す(既定 3。0 で使わない)
review_mode = agent     ; reviewer に渡すもの。agent(既定。レポートも)/ goldfish(Goal とコードだけ。2 つの視点)。カードの Goal の `Review:` の行が優先
re_review = delta       ; 差し戻しの後のレビュー。delta(既定。前の指摘とその後の変更だけを 1 体で)/ full(PR の全部を読み直す)
light_review = docs     ; 文書だけの PR のレビュー。docs(既定。Goal と差分だけを 1 体で)/ off(ほかの PR と同じく全部を読む)
pre_start_check = warn  ; 着手前チェック。Ready のカードを始める前に task check の GO を求めるか。off / warn(既定)/ require。カードの Goal の `Pre-start check:` の行は、これより厳しくするときだけ効く。以前の名前の readiness も効く
checker =               ; task check の Goldfish のエージェント。空か agent = カードの Agent 欄
limit_resume = on       ; エージェントが利用の上限で止まったら、戻る時刻に再開する(既定 on。off で今までどおりの Blocked)

[env]
; テストに要る .env などを、実行のたびに worktree にコピーする(コミットはしない)
you/app = ~/code/app/.env, ~/code/app/voice/.env -> voice/.env

[comments]
; エージェントと reviewer が、あなたのほかに聞く人(GitHub の名前)。書かなければあなたのコメントだけ
from =                       ; alice, carol のように書くと、どのリポジトリでも聞く
you/app.from = bob           ; このリポジトリのカードだけで聞く

[setup]
; worker の前に worktree で実行する準備(仮想環境など)。失敗したら Blocked
you/app = uv venv -q .venv && uv pip install -q -r requirements.txt --python .venv/bin/python

[notify]
events = In review, Blocked, replan, Done, slow, reminder, checks failed, update, conflict, autopilot, over budget, agent fallback, change   ; 通知を出す出来事(これが既定)。空にすると出さない
ntfy =                    ; https://ntfy.sh/<トピック> を書くと、スマートフォンにも送る(既定は空)

[digest]
at =                      ; 08:00 のように書くと、task watch が毎日その時刻に ntfy でまとめを送る(既定は空)

[intake]
; task intake: スマートフォンから ntfy で送った文を Backlog のカードにする(docs/operations.md)
topic =                   ; 登録のトピック([notify] ntfy と同じサーバー、別の名前)
secret =                  ; 文の 1 語目に書く合言葉(16 文字以上)
repo =                    ; 文に owner/name: がないときの作業先

[triggers]
; task watch が自分でカードを作る(Backlog に入る)。詳しくは docs/triggers.md
ci = you/app                    ; 既定のブランチの CI が失敗した
issues = you/app                ; あなたに割り当てられた Issue
deps = weekly mon you/app Bump the dependencies   ; 毎週の目標
drift_report =                  ; 文書とコードの食い違いを調べる research カードにする繰り返しの目標の名前

[merge]
queue = off               ; on: 承認した PR(task merge、wait for merge の列)を base に追いつかせ、競合を解き、チェックが通ったらマージする
prefix = off              ; on: キューにない In review の PR も、競合したら承認の前に解いておく(マージはしない)
revert = on               ; キューのマージで base の CI が赤くなったら、revert の PR を作ってキューを止める
rerun = 1                 ; キューで落ちたチェックを同じコミットで 1 回だけ走らせ直す(既定)。0: すぐ Blocked。落ちたテストは task stats に出る。runner が付かなかったチェックは別に 3 回まで
; you/app.local_ci = python3 tests/ci/local.py   ; GitHub の runner が付かないときだけ、このマシンで代わりにテストするコマンド(既定はなし)
; you/app.local_ci_check = macos/test            ; その代わりになるチェック(ワークフロー名/チェック名)。docs/operations.md の「手元のマシンで代わりにテストする」

[autopilot]
repos = you/app           ; このリポジトリのカードは、承認(Ready)とマージを task-hub がする。[merge] queue = on と reviewer が要る

[resume]
; 止まった実行を、エージェント自身の会話の続きから再開するコマンド。組み込みの claude と pi は書かなくてよい(docs/agents.md の「止まった実行の再開」)
myagent = myagent --continue {prompt}

[balance]
; Goal の Budget に書いた有料 API の残高を、起動の前に確かめるコマンド。0 で終われば足りている(docs/operations.md の「予算と残高」)
openai = python3 scripts/check_openai_balance.py

[sandbox]
mode = user             ; Linux だけ。エージェントを専用のユーザーで動かす(既定 off)
user = task-agent       ; そのユーザー(これが既定)
```

| 設定 | 有効にすると | 人が決めること |
|---|---|---|
| `reviewer`(既定で有効) | 受け入れ条件を 1 つずつ根拠付きで確かめる。blocking の指摘があれば `review_retries` 回まで差し戻し、同じ指摘がまた出るか、変更が収束しないか、差し戻しのあとの blocking が `review_stop_blocking` 件以下なら早めに止める。通らなければドラフト PR で Blocked にし、次の実行への修正指示の下書きを Issue に書く。minor の指摘だけなら In review に進み、PR に「Known issues」として残す([task-format.md](task-format.md#自動レビューの差し戻し))。判定は Project の Review 欄にも入る。`review_mode = goldfish` では、レポートを読まない 2 つの視点が別々に見る([task-format.md](task-format.md#goldfish-のレビューrunner-review_mode))。差し戻しの後のレビューは、既定(`re_review = delta`)では前の指摘とその後の変更だけを読み、実装エージェントのレポートは渡さない(テストはレビュアーが自分で動かす)。変更が 300 行か 10 ファイルを超えるときと `re_review = full` では全部を読み直す。どちらで読んだかは、レビューの節の `Scope:` の行と `metrics.jsonl` に残る([task-format.md](task-format.md#差し戻しの後のレビューrunner-re_review))。文書だけを変えた PR は、既定(`light_review = docs`)では Goal と差分だけを読む軽い確かめにする。これも `Scope:` の行と `metrics.jsonl` に残る([task-format.md](task-format.md#docs-だけの変更の軽い確かめrunner-light_review)) | マージするかどうか。Blocked なら下書きを確かめて Ready に戻すかどうか |
| `pre_start_check`(既定は `warn`) | `warn`: 今の Goal への `task check` の GO がない Ready のカードも始めるが、`readiness` イベントと `task` の出力で知らせる。`require`: GO がなければ始めず(`waits_for` に理由)、オートパイロットも Ready に移さない。どちらも `task list` に `pre_start_check` の列が付く。`--research` のカードは対象外([task-format.md](task-format.md#開始の門-runner-pre_start_check)) | `task check` の NO-GO を見て Goal を直すか、Backlog に戻すか(task-hub はカードを動かさない) |
| `replanner` | リポジトリから答えられるものは根拠付きで答え(task-hub が根拠を実物と照合)、答えられないものは質問を 1 行にまとめる。コメントするだけで、カードは動かさない | Ready に戻すかどうか |
| `[env]` | 書いたリポジトリにだけ、ファイルをコピーで渡す | どのリポジトリに秘密情報を渡すか |
| `[comments]` | 書いた人の PR と Issue のコメントを、あなたのコメントと同じように次の実行に渡す。ほかの人の分は渡さず、レポートに名前とリンクを出す([task-format.md](task-format.md#聞く人を決めるcomments)) | 誰の文をエージェントへの指示にしてよいか |
| `[setup]` | 実行のたびに、worker の前に準備のコマンドを動かす。失敗や、コミットされてしまうファイルが残ったら Blocked | 何を準備するか |
| `[sandbox]` | エージェントと、worktree への git を専用の Linux ユーザーで動かし、あなたの HOME(ほかのリポジトリ、鍵、`gh` のログイン)に届かせない([sandbox.md](sandbox.md)) | そのユーザーを用意し、GitHub のトークンをどこまで許すか |
| `[triggers]` | `task watch` が CI の失敗、割り当てられた Issue、繰り返しの目標のカードを 1 回に 1 枚作る([triggers.md](triggers.md)) | Ready に移すかどうか(`ready` に書いた繰り返しの目標だけは Ready に入る)。`drift_report` に書いた目標は、文書とコードの食い違いを調べる research カードになる |
| `[merge] queue` | 承認した PR を 1 つずつ base に追いつかせ(競合はエージェントが解く)、チェックが通ったらマージする。解けない競合と、走らせ直しても落ちたチェックは Blocked。マージで base の CI が赤くなったら revert の PR を作り、そのリポジトリのキューを止める([operations.md](operations.md#マージで-base-が赤くなったときrevert)) | どの PR をマージしてよいか(`task merge`)、revert の PR をマージするか |
| `[merge] <repo>.local_ci` | GitHub の runner が付かなかったチェックを、このマシンで代わりにテストし、通ったらキューを進める([operations.md](operations.md#手元のマシンで代わりにテストする)) | どのリポジトリの PR のコードを、自分のマシンで動かしてよいか |
| `[autopilot]` | 書いたリポジトリの Backlog のカードを、待ち先が終わったら Ready に移す。自動レビューが `pass` の PR をマージキューに入れる([autopilot.md](autopilot.md)) | どのリポジトリを任せるか。任せたくないカードには Goal に `Autopilot: off` |

`reviewer` と `replanner` には `codex` などのエージェント名も書けます。`off` か空なら、その自動化は行いません。
省略したときは、`reviewer` は `agent`(自動レビューをする)、`replanner` は空(しない)です。

## チームのボードに出す(task share)

個人のボードのタスクのうち、選んだものだけをチームの GitHub(組織のリポジトリの Issue と、組織の Project のカード)に
出します。正本は個人のボードのままで、写す向きは個人 → チームだけです(設計は
[architecture/designs/team-sync.md](architecture/designs/team-sync.md))。

```
task share 12 --to org/app [--project org/7]
```

- チームのリポジトリに Issue を 1 つ作ります。タイトルは `[share]` の接頭辞 + 個人の Issue のタイトル、本文は
  「task-hub が上書きするので意見はコメントへ」という注意のあとに Goal をそのまま、担当はあなた(`--assignee @me`)です
- 個人の Issue にある task-hub のコメント(Report、Blocked の仕分け)も写します。人のコメントは写しません
- チームの Project(`--project`、なければ `[share]`。どちらもなければ Issue だけ)にカードを足し、Status と既定の欄を入れます
- 個人の Issue に、つなぎ先のコメント(`<!-- task-hub link -->` で始まる)を書きます。選んだ Project も残すので、あとから設定を変えてもその Project に写します。2 回目からは同じ Issue を出すだけです
- つなぎ先は、今 `gh` でログインしているアカウントが書いたコメントだけを読みます。ほかの人のコメントでは、別の Issue を書き換えたり閉じたりしません
- そのあとの実行の PR は、本文に `Closes` を 2 つ(個人の Issue とチームの Issue)持ちます。マージで両方が閉じます。
  開いている PR がすでにあれば、`task share` がその場で足します(実行中なら、終わってからもう一度 `task share`)
- 出したくない部分があるタスクは共有しません(本文を変えて出す方法はありません)。本文に同じリポジトリの Issue の
  URL や `#番号` があると、チームのリポジトリではその Issue への参照になります。個人の Issue へのリンクは、チームの人には開けません

つないだあとも、task-hub が変えたものはチームに写ります(向きは個人 → チームだけ)。

- Status が変わると、チームのカードを下の対応表の列に動かします。チームのカードがもうその列にあれば何もしません。
  スマホで Ready に移したときは写さず、実行が始まって In progress にするときに写します
- 実行を始めるたびに、チームの Issue のタイトルと本文を個人の Issue から写し直します。Goal に答えを書き足して Ready に
  戻したときも、次の実行で新しい Goal になります。チームの人が本文を直していても上書きします
- task-hub がコメント(Report、Blocked の仕分け)を書くと、同じ本文をチームの Issue にもコメントします。人のコメントは写しません
- `task done` でチームの Issue も閉じます。デフォルトブランチ以外へのマージで GitHub が閉じなかったときは、マージを見つけた
  同期がチームの Issue も閉じます
- 写すのに失敗しても、個人のカードと実行は止まりません。stderr(実行の中ならログ)に `warning: task <番号>: could not copy ...`
  を 1 行出します
- 実行中に共有したタスクは、その実行が終わるまで写しません(次の実行から写します)

```ini
[share]
org/app = org/7                      ; org/app に出した Issue を足すチームの Project
org/app.title = 【Sprint 3】          ; タイトルの接頭辞。末尾に空白を残すなら "[Sprint 3] " と引用符で囲む
org/app.field.Sprint = Sprint 3      ; カードに入れる単一選択の欄と値(いくつでも)
status.Blocked = Todo                ; 個人の列 = チームの列(すべての共有先)
org/app.status.In review = Review    ; この共有先だけの対応
```

チームの列は、`[share]` の対応、チームの同じ名前の列、次の既定の順で決めます。

| 個人の列 | チームの列(既定) |
|---|---|
| Backlog | Todo |
| Ready、In progress、In review、wait for merge、Blocked | In progress |
| Done | Done |

`[share]` に書いた列、欄、値がチームの Project になければ、何も作らずに `error:` で止まります。チームのリポジトリに
書けないとき(権限、別のアカウント)も、`error:` と `help:` を出して終わり、個人のカードと PR は変えません。

## チームをまたぐ変更(task change)

データの形(API の項目など)を変えると、それを読んでいるほかのチームのリポジトリも直すことになります。`task change` は、
変更の約束を 1 つの Issue に書き、その Issue を読んで動きます
(設計は [team-change.md](architecture/designs/team-change.md))。

約束の Issue は `[board] issues` のリポジトリにでき、ラベル `task-hub-contract` が付きます。Project には載らないので、
カードとして実行されることはありません。同じ名前のラベルがもうあれば、色も説明もそのまま使います。

```sh
task change new --repo shop/orders --goal "金額をセントにする"   # AI がコードを読んで下書きを作る。コードは変えない
task change find 120                                          # どのリポジトリが影響を受けるかを調べ、Affects に書く
task change start 120                                         # カードを順番どおりに作り、始める
task change show 120                                          # 何が足りないか、今どこか
task change clean 120 --unused "直近 7 日のログで 0 件"          # 古い形を消すカードを始めてよいことにする
task change allow 120 --commit 3fa9c1d2e4b7                   # テストの動かし方を変えたコミットを、見たうえで確認に進める
task change stop 120 --reason "価格チームと話し直す"              # 止める。マージ済みの PR も並べる
```

調べる相手は設定に書きます。

```ini
[change]
repos = shop/orders, shop/payments, shop/reports, shop/admin
shop/orders.check = make test
shop/orders.tests = tests/**
shop/payments.check = npm test
shop/payments.tests = test/**
```

| 設定 | 意味 |
|---|---|
| `repos` | 影響を調べるリポジトリ。自分のリポジトリが入っていてもよい |
| `<リポジトリ>.check` | そのリポジトリのテストを動かすコマンド。相手のリポジトリに書かれたコマンドは使わない。変える側(A)と、影響する相手の全部に要る |
| `<リポジトリ>.tests` | テストのファイルの場所。コンマで区切って複数書ける |
| `<リポジトリ>.guard` | テストの動かし方を決めるファイルが、下の一覧のほかにもあれば書く(`scripts/**` など) |
| `language` | 相手の PR に書く言葉。`en`(既定)か `ja` |
| `remind_days`、`escalate_days` | 返事がない PR に催促するまでと、`tie-break` の人に知らせるまでの営業日。既定は 3 と 5 |

本文は次の形です。GitHub の画面で直します。

```
## Change
注文の金額を整数のセントにする
## Old
{"amount": 12.50}
## New
{"amount_cents": 1250}
## Overlap
until: 2027-02-26
## Affects
- shop/payments | yes | src/refund.ts:41 | @sato
- shop/admin | no | amount で検索した
- shop/legacy | unchecked | 読む権限がない
## Decide
owner: @tanaka
tie-break: @yamada
budget: 10M tokens
```

- Old と New は、テストでそのまま使えるデータの例です。1 つずつ書きます
- `owner` と `tie-break` は別の人にします。`tie-break` は、相手の返事がないときに決める人です
- `budget` は、この変更のカード全部を合わせた上限です。ないと `start` は断ります。`new` が案(`proposed`)を書くので、使って
  よい量に直してください。`10M tokens`、`2h`、または両方を書きます。お金では書けません。
  使ったお金を記録しないエージェントがあるためです
- `search: amount, total` を Decide に足すと、`find` はその言葉で探します。なければ、Old の項目のうち、
  New にないもの、場所が変わったもの、値が変わったものの名前で探します(名前が同じでも、意味が変わることがあるためです)。
  100 語を超えた分は探さず、そのときの結果は `no` にせず `unchecked` にします
- 版は Change、Old、New、Overlap から決まります。担当者や Affects を直しても変わりません

### 影響する相手を調べる(find)

`find` は、`[change] repos` のリポジトリを 1 つずつ、まずプログラムが検索し、次に読むだけの AI が判断します。結果は
Affects の 1 行になります。行は自分で書いてもかまいません。名前はリンクでもよく、`- shop/payments (決済) | yes | src/refund.ts:41 | @sato`
のように、名前のあとのかっこにメモも書けます。どの相手のことか決められない行があると、`find` と `start` はその行を出して断ります。
説明の文や見出しに書いただけのリポジトリは、相手に数えません。`start` がその名前を出すので、影響があるなら行にしてください。

| 結果 | 意味 | 次にすること |
|---|---|---|
| `yes` | 影響がある。書いた場所(ファイルと行)が本当にあることを、task-hub が確かめた | 4 つ目の列に、相手の担当者を `@名前` で書く |
| `no` | 検索した言葉と件数が付く。AI も影響がないと答えた | 気になれば自分で見る |
| `unchecked` | 分からない。読む権限がない、AI が失敗した、など | 自分で調べて、`yes` か `no` に直す |

読めなかったものや失敗したものは、必ず `unchecked` です。`no` にはなりません。人が直した行は、もう一度 `find` しても
変わりません。調べ直させたいときは、その行を `unchecked` に戻します。

判定は、調べたときの版だけに効きます。Change、Old、New、Overlap を直すと、`start` は断り、見直すリポジトリを並べます。
もう一度 `find` してください。AI が書いた行は新しい結果に変わります。人が書いた行は、書いた内容を残したまま `unchecked` に
戻ります。新しい版でも同じなら、`yes` か `no` をもう一度書きます。それが確認になります。`[change] repos` にない相手の行も
同じです。そこは検索しないので、必ず人が決めます。

`find` を使わず、全部の行を自分で書いても `start` できます。その場合は「検索していない」ことが画面と Issue に残ります。

`no` でも、確実ではありません。バイナリファイルの中は検索しません。名前を組み立てて使うコードは、AI が見落とすことが
あります。

### カードを作って始める(start)

`start` は、足りないものがあれば全部まとめて表示し、カードを 1 枚も作りません。そろっていれば、次のカードを作ります。

| 部分 | すること | 始まるとき |
|---|---|---|
| A | 自分のリポジトリに新しい形を足す。古い形は残す | すぐ |
| B | 影響のあるリポジトリごとに 1 枚。両方の形を読めるようにする | A の PR がマージされたあと。B どうしは待たない |
| C | 自分のリポジトリから古い形を消す | A と全部の B がマージされ、`task change clean` をしたあと |

- 途中で止まっても、もう一度 `start` すれば続きから進みます。カードは増えません
- 順番は GitHub の Blocked by に加えて、task-hub が PR のマージも見て守ります。A の Issue を手で閉じても、B は始まりません
- `unchecked` の行が残っていると始まりません
- 影響する相手は 5 つまでです。6 つ以上に段階的に送る機能は、まだありません
- 始めたあとに影響する相手が見つかったら、Affects に行を足して、もう一度 `start` します。その相手のカードが増え、`clean` も
  C もそれを待ちます。C がもう動いているときは、先に `task change stop` します。C がマージ済みなら、新しい約束を作ります
- `task done` や `not needed:` で閉じたカードの相手が、やはり必要になったら、`start` がそのカードを開き直します
- 始めたあとでカードの Goal に書き足した内容は、版が変わると新しい Goal に置き換わります。前の文はカードのコメントに残り、
  カードは Backlog で待ちます。まだ要るところを Goal に写して、もう一度 `start` してください。C なら、それまで `clean` が断ります
- Affects から外した相手のカードは、もう始まりません。カードの番号が出るので、PR を閉じて `task done` します
- `budget` をトークンで書いたのに、使うエージェントがトークンを記録しないときは始まりません。時間で書きます

### PR を開く前の確認

A と B の PR を開く前に、task-hub が `<リポジトリ>.check` のコマンドを自分で動かします。AI の「テストは通りました」は使いません。

1. 変更前のコードで、相手の既存のテストが通る
2. 新しいテストを変更前のコードに置くと、落ちる
3. 変更後のコードで、全部のテストが通る。既存のテストを変えたり消したりしていたら、変える前の中身に戻してもう一度動かし、
   それも通る。テストの場所に、それまでなかった種類(拡張子)のファイルを足したときも、足したファイルを外してもう一度動かす
4. 新しいテストに、古い形と新しい形の両方がある。これは文字の確認だけで、本当に両方を通るかは分からない

修正が、テストの動かし方を決めるファイルを変えたときは、確認に進まずに Blocked になります。AI が自分の確認を必ず通る形に
書き換えられるためです。次のファイルが当てはまります。

- `<リポジトリ>.check` のコマンドに名前が出てくるファイル。そのファイルがさらに呼ぶものは分からないので、`<リポジトリ>.guard` に書く
- `<リポジトリ>.guard` に書いたファイル
- どの場所にあっても、次の名前のもの: `.github/`、`.circleci/`、`.buildkite/`、`ci/` の中、`.gitlab-ci.yml`、`Jenkinsfile`、
  `Makefile`、`GNUmakefile`、`justfile`、`package.json`、`jest.config.*`、`vitest.config.*`、`playwright.config.*`、`.mocharc.*`、
  `pyproject.toml`、`setup.cfg`、`tox.ini`、`noxfile.py`、`pytest.ini`、`conftest.py`、`Rakefile`、`.rspec`、`phpunit.xml*`、
  `pom.xml`、`build.gradle*`、`Cargo.toml`、`.cargo/`、`.mvn/`、`gradle.properties`、`settings.gradle*`、`.npmrc`、`.yarnrc*`、
  `.pnpmfile.cjs`、`bunfig.toml`、`deno.json*`、`karma.conf.*`、`cypress.config.*`、`.pytest.ini`、`pytest.toml`、`.pytest.toml`、
  `Taskfile.yml`、`go.work`

コミットを見て問題がなければ、コメントに出ている `task change allow <約束の番号> --commit <コミット>` を打ちます。そのコミット
だけが確認に進み、AI は動きません。通れば PR が開き、変えたファイルが PR のいちばん上に出ます。自分のリポジトリ(A)の既存の
テストを直す必要があるときも、同じコマンドで通せます。相手のリポジトリの既存のテストは、通せません。AI が質問を残して自分で
止まったカードも、作りかけかもしれないので通せません。

確認を 1 つでも満たさなければ PR は開きません。カードは Blocked になり、Issue のコメントに、どの確認が落ちたか、終了コード、ログの
場所が出ます。テストの出力は鍵を含むことがあるので、Issue には書きません。`task log <番号>` で読めます。やり直すときの AI には、
出力の終わりを渡します。AI が途中で止まったときも、相手には何も送りません。1 回のテストは 30 分で打ち切ります。

PR の本文は、約束の内容と、この確認で測ったことだけで書きます。既存のテストを変えたときと、変更が 300 行を超えるときは、
いちばん上に書きます。相手の既存のテストに、古い形を使うものが 1 つもなければ、それも上に書きます。そのときは、古い形が今も
動くことを示すのは 4 だけだからです。AI の報告は、自分のボードの Issue にだけ残ります。

相手のリポジトリに書く権限がないときは、確認の済んだ変更をパッチのファイルにして、場所をカードに書きます。相手は
`git am --keep-cr <ファイル>` で取り込めます。改行や文字コードも、確認したものと同じです。

C の PR がマージされると、約束の Issue は閉じます。

### 相手が決める

- task-hub は、B の PR をマージしません。`task merge`、wait for merge の列、マージキュー、autopilot、通知の Merge ボタンの
  どれでも断ります。カードの `Contract:` や `Part:` の行を直したり消したりしても同じです(ラベル `task-hub-change` と、約束の
  Issue の記録で見分けます)。行が消えたカードは始まりません。`task change start` が書き直します。相手のリポジトリの決まりで、相手がマージします
- 相手の返事を待つ PR は、`task` の「decide today」には出ません(「also: … pull requests wait for other teams」に数だけ出ます)。
  相手が PR に書くと、そこに出て、カードの Issue にもコメントが付きます。だれが書いたか、その言葉が次の AI に届くか、直しを
  何回使ったかが分かります。相手の言葉そのものは写しません
- 直しを頼まれたら、カードを Ready に戻すと AI が直し、4 つの確認をやり直します。2 回直しても終わらなければ、3 回目は
  始まりません。相手と話してください。相手のコメントを AI に渡すには、相手の名前を `[comments] from` に入れます
- 相手がマージせずに PR を閉じたら、断られたと見なします。まだ始めていないほかの B も止まります。約束を直して `start` し
  直すか、`tie-break` の人が約束の Issue に `not needed: shop/payments` と書くと進みます
- 返事がないときは、3 営業日で PR に 1 回だけ催促し、5 営業日で `tie-break` の人に 1 回だけ知らせます(`remind_days`、
  `escalate_days`)。土日は数えません。祝日は数えてしまいます。相手が 1 度でも PR に書けば、催促は止まります
- 期限(`until`)が過ぎても、マージも削除もしません

### 約束を途中で直したとき

カードは止まり、開いている PR には「まだマージしないで」と 1 回だけ書きます。マージ済みの PR は、約束の Issue に並べます。
元に戻すかは自分で決めます。`find` で調べ直して `start` すると、残りのカードが新しい版で続きます。PR は増えず、同じ PR が
新しくなります。マージ済みの A が新しい版に合わないときは、新しい約束を作ってください。

古い版の PR は、新しい版の分には数えません。レビュー待ちのカードは確認からやり直します。古い版でマージ済みの PR は、`show` に
`merged for @古い版` と出ます。中を見て新しい版でもそのままでよければ、`owner` か `tie-break` の人が、約束の Issue に
`confirmed: shop/payments` と書きます。それで数えます。A(自分のリポジトリ)も同じです。`start` のときに動いていたカードは、
終わったあとの `start` で続きます。

`not needed:` と `confirmed:` は、書いたときの版だけに効きます。版が変わったら、もう一度書いてください。最初の `find` か
`start` の前に書いたものは、下書きへの返事なので数えません。

1 行に、その言葉とリポジトリの名前だけを書きます。あとに付けられるのは、`not needed: shop/payments (サービスを終えた)` の
ような、かっこかダッシュのあとのメモだけです。コードブロックの中の例や、`not needed: shop/payments? まだ` のような文は
数えません。数えなかったときは、`show` などの画面にそう出ます。

### 古い形を消す(clean)

A と全部の B がマージされるまで、`clean` は断ります。見るのは、今の Affects にある全部の相手です。あとから足した `yes` や
`unchecked` の行も待ちます。同じことを、C が始まる直前、C の変更を push する前、`task merge` で C を入れるとき、マージキューが
C をマージする直前にも確かめます。C の PR が開いている間は 10 分ごとに見直し、また古い形が要るようになったら、カードを Blocked に
して、PR に「まだマージしないで」と書きます。解決したら、それも書いて In review に戻します。GitHub の画面から手でマージする
ときは、PR のコメントを先に見てください。task-hub はその操作を止められません。それでもマージされたら、約束の Issue を閉じずに、
どの相手がまだ要るかを書いて知らせます。片付いたら、その Issue は手で閉じてください。次の PR はマージ済みに数えません。

- 今の版の前に確認したもの、確認を通っていないもの(途中で止まった A の draft など)、既定のブランチ以外にマージされたもの
- マージのあとで取り消されたもの(revert)。見つけると約束の Issue に書き、ほかの相手のカードも始めません。
  git や GitHub の決まった文(`This reverts commit ...`、`Reverts owner/repo#12`、題名の `Revert "..."`)があるか、その PR が変えたファイルが
  全部もとに戻っているときに分かります。何も書かずに一部だけを戻した変更や、ほかの人が同じファイルを変えたあとで何も
  書かずに消した変更は、見つけられません。相手に聞いてください

中を見て問題がなければ、`owner` か `tie-break` の人が `confirmed: shop/payments` と書くと数えます。そのときの既定の
ブランチを見て認めた、という意味です。そのあとで、見たもの(直し直した分も)が取り消されたら、また数えません。PR を使わずに直した相手も、同じように書けば数えます。A と C は同じリポジトリなので、`clean` の
前に書いたものは A の分、あとに書いたものは C の分にもなります。ただし、`clean` のあとで A が取り消されていたら、そのあとに書いたものは A の分だけです。

`--unused` には、もう使われていないと分かる理由を書きます。理由は約束の
Issue に残り、C のカードが始まります。そのあとで `start` をして相手が増えたり、止めてから始め直したりしたら、もう一度 `clean` が
要ります。C を手で Ready にしても、autopilot でも、`clean` の前には始まりません。

### 使う量の上限(budget)

約束の `budget` は、その変更のカード全部の合計です。80% と 100% で 1 回ずつ知らせます。100% になると、新しい AI は
始まりません。動いている実行も、次の AI(レビューなど)を始める前に止まり、カードは Blocked になります。約束の `budget` を
増やすと続けられます。数えるのは、このマシンの実行の記録だけです。次は入りません。

- `new`、`find`、手で動かす `task check` の分
- 動いている途中の AI の分。終わってから数えるので、上限を少し超えることがある
- 強制終了された AI が、そのとき使っていた分

### 動かす人とマシン

`start` した GitHub アカウントの task-hub だけが、その変更を進めます。目印のコメントを、自分のアカウントのものだけ信じる
ためです。`task watch` を動かしていない間は、催促も止める動きもありません。

## 役割と分担

### 役割

task-hub が定義している役割は 5 つです。どれも Claude Code の sub-agent ではなく、役割ごとの指示書です。
ランナーが起動する 3 つは別プロセスの CLI として動くので、どのエージェントでも同じ形で使えます。

| 役割 | どこで動くか | 仕事 | 書いてよいもの | 指示書 |
|---|---|---|---|---|
| **worker** | task-hub が起動(タスクごと) | Goal を実装し、テストし、レポートを書く | worktree のファイル、`.task-report.md` | [worker/PROMPT.md](../worker/PROMPT.md) |
| **reviewer**(既定で有効。`reviewer = off` で外す) | task-hub が起動(worker の後、PR の前) | Goal の受け入れ条件を 1 つずつ、PR 全体と照らし合わせる | `.task-review.md` だけ | [worker/REVIEW.md](../worker/REVIEW.md) |
| **replanner**(任意) | task-hub が起動(worker が自分で Blocked と書いたとき) | 止まった理由を「リポジトリから答えられる / 人に聞く / Goal が矛盾」に仕分ける | 何も書けない(コメントの本文を返すだけ) | [worker/REPLAN.md](../worker/REPLAN.md) |
| **/task** | あなたのエージェントの会話 | 今の会話を Backlog のタスクとして登録する | ボードへの登録だけ | [skills/task](../skills/task/SKILL.md) |
| **/chief**(総指揮) | あなたのエージェントの会話(herdr のペイン) | ボードを見張って知らせる。作業を分けて提案し、「うん」で登録・開始する。名指しで頼まれたら開始・`task done`・マージを実行する | 登録・開始・`task done`・マージ(どれもあなたが頼んだときだけ。自分からはしない) | [skills/chief](../skills/chief/SKILL.md) |

### 分担

- **LLM が担うのは、判断が要る 3 か所だけです**: 実装する、評価する、止まった理由を仕分ける。
- **それ以外はコードが決めます**: いつ始めるか、git と PR、判定の読み取り、replanner の根拠(`path:行番号` と引用)が
  実物と合うかの照合、reviewer が勝手に書き換えた分の取り消し、前後関係の判定。エージェントとの約束は
  「ファイルを編集し、テストし、レポートを書く」だけなので、どのベンダーでも同じ動きになります。
- **エージェントがタスクを勝手に作ったり始めたりすることはありません。** 登録は `/task`(Claude Code では、会話で「タスクにして」と
  頼んだときも)・`task new`・`/chief`(あなたの「うん」のあと)だけ、開始は Ready に移したとき(または `task start`)だけです。

## 見え方と、手元に残るもの

**herdr のタブ。** herdr が動いていれば、Rex のタブに出るもの(下)のほかは、各タスクは "#<番号> <タイトル>" のタブで動きます。置き場所は次の順で決まります。

1. `/task` や `/chief` で登録した workspace
2. 登録時の記録がなければ、`task start` や `task` を手で実行した workspace(`task watch` は含まない)
3. そのリポジトリの checkout を開いているペインがある workspace
4. どれもなければ、タスク専用の workspace

In review で終わったタブは自動で閉じ、Blocked のタブは中身を見られるように残します。herdr がなくても、実行は
バックグラウンドで動き、`task log` で追えます。

**Rex のタブ。** Rex のペインで頼んだタスクは、同じ Rex のセッションに "#<番号> <タイトル>" のタブを開き、ログを流します。
頼んだ場所の記録がないタスク(スマートフォンやボードから作ったカードなど)も、Rex が動いていれば、herdr より先に Rex に開きます。
返事待ち(Blocked)、完了(In review)、失敗は、タブの印と Rex の通知でも分かります。タブは Done まで残ります。
実行はバックグラウンドで動くので、タブを閉じても止まりません。herdr で頼んだタスクは herdr に出ます。止め方、ほかの端末からのつなぎ方は [rex.md](rex.md) にあります。

**実行を止める。** `task stop <番号>` を打ちます。herdr のタブ、Rex、バックグラウンドのどれで動いていても使えます。herdr のタブの
Ctrl-C と同じ扱いで、途中までの変更は push され、カードは Blocked になります。動いていなければ何もしません。Windows では使えません。
詳しくは [operations.md](operations.md#実行中のタスクを止める) にあります。

**手元の記録。** GitHub に載るのは Issue、コメント、PR だけです。実行中の情報はこのマシンにだけ残ります。

| 内容 | 場所 |
|---|---|
| 実行のログ | `~/.local/state/task-hub/logs/<番号>.log`(`task log`) |
| 起きたこと(列の移動、replanner の判定、マージキューが走らせ直したときに落ちたテスト) | `~/.local/state/task-hub/events.jsonl`(`task events`、`/chief` が見張る。書くときに通知も出す。落ちたテストは `task stats` の `flaky_tests`) |
| 実行ごとの結果(レビューの判定、差し戻し、Blocked の理由、起動ごとの秒数とトークン数) | `~/.local/state/task-hub/metrics.jsonl`(`task stats`) |
| `task check` ごとの判定と、起動ごとの秒数とトークン数 | `~/.local/state/task-hub/checks.jsonl`(`task stats` の `checks:` 行)。ログは `logs/<番号>-check.log` |
| `task review --no-write` ごとの判定と、起動ごとの秒数とトークン数 | `~/.local/state/task-hub/review-trials.jsonl`。ログは `logs/<番号>-review-trial.log` |
| 最後に読んだ各カードの判定(`[runner] pre_start_check` が `off` 以外のとき) | `~/.local/state/task-hub/readiness.json` |
| worktree とリポジトリの clone | `~/.local/share/task-hub/` |
| task-hub の新しい版を確かめた結果(1 日 1 回まで) | `~/.local/state/task-hub/update.json` |

## 動かし方の補足

### 止まったとき

```
worker      「Stripe のテスト用キーが要る」と書いて止まる(選べる問いなら、選択肢とおすすめも書く)  Blocked
replanner   answered(リポジトリにある答えを根拠付きで)/ human(あなたへの質問を 1 行に)/ goal-conflict
あなた      Goal に答えを書き足すか Issue や PR にコメントして Ready に戻す → 同じブランチと PR で続きから(コメントも渡る)
            (コメントと Ready に戻すのは `task send-back <番号> "答え"` の 1 回でもできる。選択肢があれば `--choice <番号>`)
```

### スキルの呼び方、自動で始める、通知

`/task` と `/chief` は Claude Code と Kiro での呼び方です。Pi では `/skill:chief`、Codex では `$chief` のように
呼びます([docs/setup.md](setup.md#task-と-chief-スキルのインストール))。

Ready のカードを自動で始めるには、herdr のペインで `task watch` を動かしておきます(1 分ごとに確認)。
`[triggers]` を書いていれば、`task watch` はカードを自分で作ることもします([triggers.md](triggers.md))。
`task` を引数なしで実行しても、その場で 1 回確認して始めます。
`task watch` は、GitHub のエラー、動いている間に壊れた設定ファイル、始められないカードでは止まりません。
`error:` の行を出し(始められないカードは理由を書いて Blocked にし)、次の回にまた確かめます。
`task list` と `task` の先頭には、今日あなたが判断するカードが、待ち時間の長い順に出ます
([operations.md](operations.md#今日判断するカードを見る))。
最後に確認した時刻も `task list` と `task` に出ます。止まっていそうなときは、そこと Kiro のステータスバーで分かります
([operations.md](operations.md#task-watch-が動いているかを見る))。

In review、Blocked、replanner の仕分け、Done、長引いている実行(`slow`)、あなたを 2 時間待っているカード(`reminder`)、レビュー待ちの間に落ちたチェック(`checks failed`)、予算を超えた実行(`over budget`)は、task-hub 自身が通知で知らせます(herdr が動いていれば herdr の
通知、なければ macOS の通知。Rex のタブがあるタスクの Blocked と In review は [Rex の通知](rex.md#印と通知))。文面はタイトル、判定か理由、見てほしいこと、PR の URL で、LLM は使わないので
費用はかかりません。知らせを受けるためだけに `/chief` を開いておく必要はなく、相談したいときに開けば足ります。

### In review の PR の読み方

worker のレポートの Please review には、確認すべき場所に加えて学習ルートが 1 つ付きます
([task-format.md](task-format.md#エージェントのレポートファイル))。説明を読むだけで終わらせず、次の順に自分で探すと、
エージェントが書いたコードを理解したうえでマージを決められます。

1. Goal を読み、コードがどこにあるかを予想する
2. 自分で検索する(`rg`。候補を絞るなら `fzf`)。ルートの Search は答え合わせに使う
3. 見つけた場所の周りのコードと、タスクの差分を読む
4. ルートの Check にあるテストが何を確かめているかを理解する
5. Explain yourself の質問に自分で答えてから、マージするかを決める

これは人の習慣で、task-hub は何も確かめません(状態も、マージの条件も増えません)。`rg` と `fzf` は手元で使う
道具で、task-hub には要りません。エージェントは `fzf` を起動しません。

### 差し戻す(task comment、task send-back)

結果を読んで直してほしいところがあれば、GitHub の画面に行かずに、ターミナルから差し戻せます。

```sh
task comment 7 "メモ: 文言はあとで決める"      # Issue にコメントするだけ。カードは動かない
task send-back 7 "見出しを大文字にしてください"  # コメントしてから、カードをもう一度動かす
task send-back 7 --file review.md              # 何行もある文はファイルから
pbpaste | task send-back 7 -                   # 標準入力から(- のとき)
task send-back 7 --choice 2                    # Blocked の質問の選択肢 2 で答える
task send-back 7 --choice 2 "ただし新規だけ"     # 補足の文を足す
```

- どちらも、あなたの `gh` のアカウントで Issue にコメントします。task-hub の印(`<!-- task-hub`)は付けないので、
  次の実行はそれを人のコメントとして受け取り、レポートで 1 つずつ答えます([task-format.md](task-format.md))。
  コメントはすべて Issue に残ります
- ほかの人が PR に書いた指摘は、`[comments] from` に書いた人の分だけが渡ります。渡さなかった分は、レポートの
  コメントの `Comments not passed on:` の行に出ます。採るときは、読んでから
  `task send-back 7 "この指摘を反映: <リンク>"` と書きます([task-format.md](task-format.md#聞く人を決めるcomments))
- `task send-back` は In review、wait for merge、Blocked のカードを Ready に戻し、その場で始めます(空きがなければ
  `task watch` が空いたときに)。PR は開いたままで、同じブランチで続け、同じ PR を更新します。マージキューに入っている
  PR は、先にキューから出します(マージされないように)
- Backlog(`task start` で始める)、Ready、In progress(`task comment` で残し、終わってから差し戻す)、Done
  (`task new` で新しく)は断ります。動いている実行(Blocked のあとの replanner、競合の解消)があるときも断ります
- 文が空のとき、文と `--file` を両方渡したときはエラーで、何も書きません。`--` で始まる文は引数では渡せないので、
  `--file` か `-` を使います
- 出力はほかのコマンドと同じ `名前: 値` の形です(`send-back:` の下に `id`、`from`、`status`、`left_queue` など)
- `--choice <番号>` は、エージェントが `## Blocked` に番号付きの選択肢(2 つか 3 つ。おすすめは `Recommended: <番号>`)を
  書いたときの答え方です。選択肢は Issue と PR のレポート、通知の本文、`task events --digest`(`choices:`)に出ます。
  `Answer: 2. <選択肢の文>` と `Question: <質問>`(と補足)が、印のないあなたのコメントとして 1 つ残り、次の実行に渡って、
  同じブランチと PR で続きます。Goal は書き換えません。選択肢がない、番号が範囲の外、いちばん新しい質問でない(そのあと別の
  列に動いた、別の理由で Blocked になった)、カードが Blocked でないときは、何も書かずに断ります。そのときは、今までどおり
  文で答えます。選択肢の形が崩れていたら、選択肢なしの Blocked として文が Issue に残ります

GitHub に書いたコメントだけでは、カードは動きません(メモと指示を区別できないため)。動かしたいときは
`task send-back` か、カードを Ready に戻します。

### 任意の列 wait for merge

In review と Done の間に `wait for merge` の列を足せます。レビュー済みでマージ待ちのカードを置く列で、
マージされた PR はいつもどおり Done に移します。列のないボードでは使いません。

`[merge] queue = on` にすると、この列はマージキューの入口になります。カードをここに動かす(または `task merge <番号>`)と
承認したことになり、`task watch` が base に追いつかせて、チェックが通ったらマージします
([operations.md](operations.md#マージキュー))。

### ときどき落ちるテスト(task stats の flaky_tests)

マージキューは、落ちたチェックを同じコミットで 1 回だけ走らせ直します
([operations.md](operations.md#落ちたチェックを走らせ直す))。2 回目で通るとそのまま進むので、何もしなければ
ときどき落ちるテストは見えません。1 回落ちるたびに、CI 1 回分だけマージが遅れます。

そこで走らせ直すときに、落ちたジョブのログから落ちたテストの名前を読み、`ci-rerun` の出来事に残します。
`task stats` は、それを多い順に出します。

```
ci_reruns: 3 in the last 30 days (`--flaky-days`), 2 passed when run again, 1 named no failed test
flaky_tests[2]{test,repo,failed,passed_again,last}:
  test_task.TaskTest.test_watch_survives_a_crash,you/app,2,2,2026-10-29
  tests/test_web.py::test_login,you/web,1,0,2026-10-21
```

| 欄 | 意味 |
|---|---|
| `failed` | 走らせ直したときに、そのテストが落ちていた回数 |
| `passed_again` | そのうち、走らせ直して通った回数。`failed` と同じなら、ときどき落ちるテストの見込みが高い |
| `last` | 最後に落ちた日(UTC) |
| `named no failed test` | ログから名前を読めなかった走らせ直しの数 |

- 見る期間の既定は **30 日** です。`task stats --flaky-days 7` のように変えられます。30 日にした理由は 2 つです
  - 走らせ直しは少ない。2026-10-30 に調べた task-hub では、直近 200 回の CI で落ちたジョブは 20 本だった。
    1 週間では 1 つのテストが 1、2 回しか出ず、どれが繰り返し落ちるのか比べられない
  - 直したテストは、いずれ表から消えてほしい。期間を区切らないと、直す前の回数がいつまでも上に残る。
    30 日なら、直してから 1 か月で消える
- 表は上位 10 件です。並びは `failed` の多い順、同じなら新しい順です
- 名前を読めるテストの出力は、`tests/run.py` の `failed: <id>`、unittest の `FAIL: name (id)` と `ERROR: ...`、
  pytest の `FAILED <id>`、cargo test の `test <name> ... FAILED`、go test の `--- FAIL: <name>` です。
  1 回の走らせ直しで残すのは 20 件までです。それより多く落ちたなら、ときどき落ちるテストではなく、変更が壊れています
- 名前を読めなくても(ログが消えた、知らない形の出力、GitHub Actions でないチェック)、走らせ直しはいつもどおり動きます。
  `named no failed test` に数えるだけです
- `passed_again` は、走らせ直したチェックの結果です。結果が出なかった走らせ直しは `failed` にだけ数えます。
  たとえば結果が出る前にブランチに新しいコミットが入ったときや、走らせ直したチェックは通ったが、別のチェックが
  はじめて落ちて Blocked になったときです(同じ名前でも別の run のチェック、たとえば別の OS のジョブを含む)。
  2 回目に落ちたテストが 1 回目と違っても、残す名前は 1 回目のものです
- Blocked のカードを `task merge` でもう一度キューに入れると、同じコミットでもう 1 回走らせ直します。結果は、そのすぐ前の
  走らせ直しの分として数えます
- GitHub の呼び出しが増えるのは、チェックが落ちて走らせ直すときだけです。落ちたジョブ 1 本につき REST 1 回です
  (どう読むかは [LLD の外部の呼び出し](architecture/lld.md#7-外部の呼び出し))
- 数えるのは、このマシンの `events.jsonl` にある出来事だけです。ほかのマシンの task-hub が走らせ直した分は入りません

### 更新

`task` は、開発用とは別の clone(`~/.local/lib/task-hub`)から動かします。新しい版が出ると `task list` と
`task watch` が 1 行で知らせるので、`task update` で更新します(clone を最新のリリースまで進め、launchd の
`task watch` の再起動と Kiro IDE の定義のコピーし直しもまとめて行います。[docs/setup.md](setup.md#インストール))。
Windows でも同じで、常駐(タスク スケジューラ)の `task watch` も新しい版で始め直します。

かんたんセットアップ(Mac の `kiro/install.sh`、Windows の `windows\install.ps1`)で入れた人の clone は、リリースの
タグ(v0.12.0 以上)の上にあります。そのときの `task update` は、一番新しいリリースのインストーラを、その版の写し(手元の clone
から作るので、ダウンロードはしない)から動かします。Kiro のチャットで「セットアップして」ともう一度言うのと同じで、
スキル、フック、Slackトリアージの起動キーまで新しい版になります。常駐を入れていれば、そのまま新しい版で動きます。
知らせの行は、ブランチの上の clone と同じです(例 `update: v0.13.0 が出ています。`task update` で更新(今は v0.12.0)`)。
