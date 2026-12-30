# チームをまたぐ変更(task change)

設計メモです(2026-12-30)。第 1 版の範囲です。

## 何を、なぜ

- 困っていること: 1 つのデータの形(API の項目など)を変えると、それを読んでいるほかのチームのリポジトリも直すことに
  なる。どこが影響を受けるかを人が聞いて回り、相手の修正を待ち、全員が済んだかを手で数えている。1 つ見落とすと、
  古い形を消したときに壊れる
- やること: 変更の約束(古い形、新しい形、両方を残す期限、影響する相手)を 1 つの Issue に書く。そこから、
  自分のリポジトリに新しい形を足すカード(A)、相手のリポジトリごとの修正のカード(B)、古い形を消すカード(C)を
  作り、順番に動かす
- 守ること: 調べていない相手を「影響なし」と書かない。AI の「テストは通った」を信じず、task-hub が自分で確かめる。
  相手のリポジトリの PR はマージしない。返事がないことを同意とみなさない。使う量に上限を置く
- やらないこと(第 1 版): 6 つ以上の相手への段階的な送信、相手の PR の自動マージ、両方の形を同時に残せない変更、
  データベースにある既存データの移行、GitHub でないリポジトリ、会社をまたぐ変更

## 変わる部品(HLD)

```mermaid
flowchart LR
    owner(["変更する人"]) -- "task change new / find / start / clean / stop" --> cli["cmd_change(新規)"]
    contract[("約束の Issue<br/>ラベル change<br/>Project には載せない")]
    cli -- "本文と目印のコメント" --> contract
    cli -- "find: 検索と読むだけの AI" --> repos[("[change] repos の<br/>リポジトリ")]
    cli -- "start: カード A、B、C" --> board[("Project")]
    sync["sync(既存)"] --> gate["change_gate(新規)<br/>始めてよいか"]
    sync --> watch["change_watch(新規)<br/>版の変化、断り、催促、使用量"]
    gate & watch -. "読む" .-> contract
    finish["finish(既存)"] --> checks["change_checks(新規)<br/>4 つの確認"]
    checks -- "通ったときだけ PR" --> partner[("相手のリポジトリ")]
    merge["enqueue、merge_queue、<br/>autopilot_merge、ntfy(既存)"] -- "B なら断る" --> no["never_merged(新規)"]
```

- 約束の Issue は `[board] issues` のリポジトリに置き、ラベル `change` を付ける。Project に載せないので、カードとして
  実行されることはない。だれかが載せても `launch` が断る
- 新しい正本は手元に置かない。進み具合は、約束の本文、gh にサインインしている人が書いた目印のコメント、カードから
  毎回求める

## 流れ(LLD)

```mermaid
sequenceDiagram
    autonumber
    participant P as 変更する人
    participant T as task-hub
    participant I as 約束の Issue
    participant B as カード
    participant R as 相手のリポジトリ
    P->>T: task change new --repo --goal
    T->>I: 下書き(AI)。人が直す
    P->>T: task change find 120
    T->>R: git grep(プログラム)、読むだけの AI
    T->>I: Affects に yes / no / unchecked
    P->>T: task change start 120
    T->>T: 約束を確かめる(足りなければ始めない)
    T->>B: A、B(A を待つ)、C(A と全部の B を待つ)
    Note over T,B: A の PR がマージされたら B が始まる
    T->>R: 4 つの確認が全部通ったら PR
    R-->>T: 相手がマージする
    P->>T: task change clean 120 --unused
    T->>B: C が始まる
```

### 版

`Change`、`Old`、`New`、`Overlap` の 4 つの節から求めた SHA-256 の先頭 8 桁です。行末と節の前後の空白は無視します。
`Affects` と `Decide` は入りません。担当者や調べた結果を直しても、版は変わりません。

### カードの本文

どのカードの Goal も、先頭に `Contract: #120@3fa9c1d2` と `Part: A`(または `Part: B shop/payments`、`Part: C`)の行を
持ちます。約束の文は 1 行ずつ `> ` を付けて引用します。約束に `Review: goldfish` や `## Budget` のような行があっても、
カードの設定にはなりません。

### 始めてよいか(change_gate)

`readiness_gate` と同じく、始めない理由を `waits_for` に足します。どの道で Ready になっても同じです。

1. 約束が読めない、閉じている、止めてある
2. 約束の版がカードの版と違う
3. B と C: A の PR がマージされていない。Issue が閉じただけでは足りない
4. B: ほかの相手が PR を断った(約束を直すか、決める人が `not needed: owner/name` と書くまで)
5. B: 同じ PR をもう 2 回直した
6. C: マージされていない B がある。`task change clean` の記録が今の版にない
7. 使用量が上限に着いた

### 4 つの確認(change_checks)

B の実行が終わり、commit したあと、push の前に動きます。コマンドは設定ファイルの `[change] <repo>.check` だけです。
1 つごとに新しい worktree を作り、`[env]` と `[setup]` を入れてから動かします。

| | 何を | どう確かめるか |
|---|---|---|
| 1 | もとのコードで既存のテストが通る | 分岐元のコミットでコマンドが 0 で終わる |
| 2 | 新しいテストが、直す前のコードでは落ちる | 分岐元に、変えたテストのファイル(`<repo>.tests`)だけを置く。0 でない値で終わる |
| 3 | 直したコードで全部通る | 実行のコミットでコマンドが 0 で終わる |
| 4 | 新しいテストが古い形と新しい形の両方を扱う | テストに足した行に、片方の形にしかない項目名が全部ある。項目名が同じなら、違う値がある |

4 は文字の確認です。コメントに書いただけの例とは区別できません。テストが本当に両方を通るかは、プログラムには
分かりません。PR には「文字だけを確かめ、動かしてはいない」と書きます。値が約束の例と違うときは、そのことも書きます。

1 つでも落ちたら push も PR もせず、カードを Blocked にして出力を付けます。実行が Blocked で終わったときも、
B では draft の PR を作りません。

## データ

- 設定 `[change]`: `repos`、`<repo>.check`、`<repo>.tests`、`language`(`en`)、`remind_days`(3)、`escalate_days`(5)
- 目印のコメント: 1 行目が `<!-- task-hub change: <種類> ... -->`。約束の Issue には `repo`、`find`、`start`、`clean`、
  `stop`、`changed`、`refused`、`escalated`、`usage` を書く。PR には `changed`、`stopped`、`reminder` を書く。
  gh にサインインしている人が書いたものだけを数える
- 実行の記録(`runs/<id>.json`)に `contract`、`part`、`change_used` を足す。カードの本文から行を消しても、B だと分かる
- 出来事 `change` を足す。約束の Issue の番号か、B のカードの番号を持つ
- `change-held.json`: `task list` に出す「始めない理由」の写し。毎回の確認で書き直す。消えても困らない
- 手で渡すパッチ: `patches/<id>-<commit>.patch`

## 外部の呼び出しと費用

- `new`: AI を 1 回。`find`: リポジトリごとに clone か fetch と、AI を 1 回
- 毎回の確認: 終わっていないカードのある約束ごとに `gh issue view` を 1 回。In review の B ごとに REST を 1 回。
  催促の日が来た B は、コメントとレビューを読む REST が 2 回増える。約束のカードがなければ何も増えない
- 4 つの確認は、`[setup]` とテストを 3 回ずつ動かす。AI は使わない

## 失敗したとき

| 場面 | 動き |
|---|---|
| `find` でリポジトリが読めない、AI が失敗した、AI が中を書き換えた | `unchecked`。`no` にはしない |
| `start` の途中で止まった | もう一度 `start` する。ラベル `change-card` と本文の `Contract:` 行で前のカードを見つけ、足りないところだけ足す |
| 確認のコマンドが時間切れ、`[setup]` が失敗 | PR を作らず Blocked |
| push や PR の権限がない | Blocked。直した内容をパッチのファイルに残し、場所を書く |
| GitHub が一時的に答えない | 既存のとおり、実行の終わりは待ってやり直し、確認は次の回にやり直す |
| 約束の Issue が読めない | そのカードは始めない |

## 互換性

- `[change]` がなく、`Contract:` の行を持つカードもなければ、GitHub の呼び出しもカードの動きも前と同じ
- `StatusLifecycle.transitions` は変わらない
- `board-cache.json` の形は変わらないので、task-rs は直さない。task-rs は「始めない理由」を出さない

## 確かめ方

`tests/test_change.py` に、偽物の GitHub と台本どおりに動くエージェントで、利用者から見た動きを書きます。合格の条件は
10 個で、1 つに 1 つのテストがあります。

1. 権限のないリポジトリは unchecked になり、解決するまで始まらない
2. AI が通ったと言っても、テストが落ちれば PR を作らない
3. 直す前のコードでも通る新しいテストなら、PR を作らない
4. A がマージされるまで、どの B も始まらない
5. 1 つでもマージされていない相手がいれば、古い形を消す許可を出せない
6. 途中で約束を書き換えると、古い版の PR が止まり、理由がコメントされる
7. 期限を過ぎても返事がなければ、決める人に知らせる。マージも削除もしない
8. 使用量の上限を超えたら、新しい AI を始めない
9. 途中で kill してもう一度動かしても、カードも PR も増えない
10. 自動マージの対象のリポジトリでも、B はマージしない

本物の GitHub と本物の AI では、まだ確かめていません。

## タスクの分け方

約束と版、`find`、`start` と順番、4 つの確認と PR、止める動き(マージしない、版、`clean`、`stop`)、催促と上限の順に、
1 つずつコミットします。

## HLD・LLD に入れる変更

- HLD: 部品に「チームをまたぐ変更」、信頼の境界に「約束の Issue」と「相手のリポジトリの文」
- LLD: コマンド、4 節に流れ、5 節に `change-held.json` と `patches/`、7 節に呼び出し、8 節に失敗、9 節に約束

## ドキュメントとのずれ

ありません。

## 決めたこと

- B の PR の本文と、その PR に付けるコメントの決まった文は、`[change] language` で `en`(既定)か `ja` を選ぶ。読むのは
  task-hub を見ない別のチームの人のため。どちらの言葉でも書く事実は同じ。コードの中で日本語を持つのはここ
  (`PARTNER_TEXT`)だけ。約束の Issue、カード、コマンドの出力は英語のまま
- 約束を出した人かどうかは、`start`、`clean`、`stop` で確かめない。だれが動かしたかは、コメントの書き手に残る
- 期限(`until`)を過ぎても、task-hub は古い形を消さない。消すのは `clean` のあとの C だけ
- 相手の返事(PR のコメントかレビュー)が 1 つでもあれば、催促しない
- 平日は月曜から金曜。祝日は数えない(催促が早くなることがある)
- Affects の判定は、調べたときの版だけに効く。版は最後の `find` か `start` の目印で分かる。Old や New が変わったら
  `start` は断り、見直すリポジトリを並べる。`find` は、プログラムが書いた行を調べ直す。人が書いた `yes` と `no` は、
  その言葉を残したまま `unchecked` に戻し、検索の結果を横に書く。人がもう一度 `yes` か `no` を書けば、確認したことになる
- `find` を 1 度もせず、全部の行を人が書いた約束でも `start` は受け付ける。検索できない相手もいるため。その代わり、
  「検索していない」と、画面と約束のコメントに行ごとの判定を書く。`start` の前に Old や New を直しても、行が古いことは
  分からない
- `find` と `new` の使用量は上限に入らない。カードがまだないため
