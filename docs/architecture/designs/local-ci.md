# 手元の Mac でのテスト(`[merge] <repo>.local_ci`)

設計メモです(2026-12-30)。GitHub の Mac が付かずにマージキューが止まるときだけ、task-hub を動かしているマシンで同じテストを
動かし、通ったらキューを進めます。実装と同じ PR に入れました。

## 何を、なぜ

- 困っていること: `macos` の CI に runner が付かず、15 分で取り消される。キューは 3 回まで動かし直して待つので、1 枚の
  マージが 1 時間以上止まる(2026-12-28 から約 25 時間の試行 105 回のうち 44 回)
- やること
  - キューの先頭の PR で、決めたチェックが「runner が付かなかった」で取り消されたら、手元でもテストを始める
  - GitHub の動かし直しは今までどおり同時に行い、先に緑が出たほうで進む
- やらないこと
  - ふだんの CI の置き換え。既定はオフ
  - base の CI の見方と revert の変更。手元の結果で base の CI を緑とみなさない
  - Windows と `[sandbox] mode = user` での手元のテスト(止め方と worktree の持ち主が違う)。設定するとエラーにする

## 設定

`[merge]` に、`[comments]` の `<owner>/<repo>.from` と同じ書き方で足します。

```ini
[merge]
queue = on
jyoka/task-hub.local_ci = python3 tests/ci/local.py   ; 動かすコマンド。書かなければオフ
jyoka/task-hub.local_ci_check = macos/test            ; 代わりになるチェック(ワークフロー名/チェック名)
local_ci_minutes = 60                                 ; 時間の上限(分)。既定は 60
```

`local_ci_check` は必須です。`macos` と `windows` のチェックの名前はどちらも `test` で、名前だけでは
`windows` のチェックを Mac の結果で置き換えてしまうためです。

## 変わる部品(HLD)

```mermaid
flowchart LR
    ci["merge_ci(変更)"] --> look["local_ci(新規)<br/>始める、見る、捨てる"]
    ci --> rerun["ci_no_runner(変更)<br/>GitHub の動かし直し"]
    look -- "起動" --> proc["task _local-ci(新規)<br/>別のプロセス"]
    look -- "読む" --> rec["state/local-ci/(新規)<br/>結果"]
    proc -- "書く" --> rec
    proc --> wt["worktrees/local-ci-*(新規)"]
    proc -- "0.5 秒ごとに読む" --> q["merge-queue.json<br/>まだ要るか"]
    look -- "書く" --> q
    look --> pr["PR のコメント、出来事"]
```

| 部品 | 責任 |
|---|---|
| `local_ci`(`merge_ci` から) | 始めてよいかを決め、起動し、結果を読む。キューの項目の `local_ci` を書くのはここだけ |
| `task _local-ci <key>` | worktree を作り、コマンドを動かし、結果を書き、子を止め、worktree を消す。GitHub は呼ばない |
| `tests/ci/local.py` | task-hub 自身のコマンド。`macos.yml` と同じテストを同じ順で動かす |

## 流れ(LLD)

```mermaid
sequenceDiagram
    participant W as task watch(merge_ci)
    participant G as GitHub
    participant L as task _local-ci
    W->>G: pr view、pr checks(workflow の欄も)
    G-->>W: macos/test が cancel、annotation に not acquired by Runner
    W->>G: PR(REST)、git fetch
    Note over W: 始めてよい PR か、base を含むか
    W->>L: 起動(ロックの fd を渡す)
    W->>G: gh run rerun --failed(今までどおり)
    loop 1 分ごと
        W->>G: base の先頭(REST)、pr checks
        W->>W: 結果のファイルを読む
    end
    L->>L: テスト、結果を書く、片付け
    W->>G: PR にコメント(1 回)
    W->>G: ほかのチェックが全部緑なら gh pr merge --match-head-commit
```

キューの項目の `local_ci.state`:

```mermaid
stateDiagram-v2
    [*] --> running: runner が付かなかった。始めてよい
    [*] --> waiting: この 1 台で別の手元のテストが動いている
    waiting --> running: 空いた
    [*] --> off: 始めてはいけない PR
    running --> passed: 通った(コメント、local-ci-passed)
    running --> failed: 落ちた、時間切れ(コメント、local-ci-failed)
    running --> running: プロセスが消えた(1 回だけやり直す)
    running --> github: GitHub の結果が先に出た
    running --> moved: base が進んだ
    passed --> moved: base が進んだ
    passed --> refused: GitHub がマージを断った
    passed --> [*]: マージ
    moved --> [*]: 次に runner が付かなかったら、base を取り込み直す
```

PR に新しいコミットが入ったら `local_ci` を空にします。`running` 以外になったものは、`task _local-ci` がすぐに
気づいて自分で止まります。`task merge <番号> --cancel` もキューから外すだけで同じに止まります。

決めたこと:

- **置き換えるチェック**: `local_ci_check` と同じ名前で、`pending` か、runner が付かずに取り消されたものだけ。GitHub で
  動いて落ちたら(1 回でも)、そのコミットでは手元の結果を使わない
- **始めてよい PR**: head が同じリポジトリの `task/<このカードの番号>`、PR を作ったのが `gh` にログインしている人、
  `.github/` と `tests/ci/` を変えていない。1 つでも確かめられなければ始めない
- **base**: テストするコミットが base の先頭を含むときだけ始める。毎回 base の先頭を読み、始めたときと違えば捨てる。
  そのあと GitHub の動かし直しにも runner が付かなければ、base を取り込んで新しいコミットからやり直す
- **`BLOCKED`**: ブランチの保護がそのチェックを求めているなら、置き換えずに GitHub を待つ。`--admin` は使わない
- **1 台に 1 つ**: `local-ci.lock` を `task watch` が取り、開いたファイルのまま `task _local-ci` に渡す。渡す間に
  すきまがなく、プロセスが死ねば OS が外す。中身は動いている key で、どの実行が生きているかが分かる
- **止め方**: コマンドは自分のプロセスグループで動かす。テストは子を別のセッションに出すので、グループだけでは足りない。
  環境変数の目印(`TASK_HUB_LOCAL_CI`)を継いだもの、その子孫、5 秒ごとに見えたものも止める。目印の値は毎回変わる

## データ

| ファイル | 書く者 | 読む者 | 形式 |
|---|---|---|---|
| `state/merge-queue.json` の項目の `local_ci` | `local_ci` | `task _local-ci`、`task merge` | `{sha, base, key, state, starts, why, started}`。古い版と task-rs は読まない欄を無視する |
| `state/local-ci/<key>.json` | 起動する前は `local_ci`、あとは `task _local-ci` | `local_ci` | 何をどこで動かすか、`pgid`、結果(`passed`、`failed`)、件数、落ちたテスト、かかった時間 |
| `state/local-ci.lock` | `local_ci` | 同じ | 動いている `key` |
| `state/logs/local-ci-<番号>.log` | `task _local-ci` | 人 | 出力の全部 |

件数は、出力の最後にある `<n> passed, <n> failed, <n> skipped` の形の行から読みます(pytest も同じ形)。なければ「不明」と書きます。
終了コードが 0 でなければ、件数に関係なく失敗です。

## 外部の呼び出しと費用

- 設定のないリポジトリでは増えない
- 始めるとき: PR(REST)1 回、`gh api user` 1 回、`git fetch` 1 回
- 動いている間と、通ってからマージまで: 1 分に base の先頭(REST)1 回。GraphQL は増えない
- 結果が出たとき: PR のコメントを読む REST 1 回、`gh pr comment` 1 回
- マシン: 全体で約 15 分、`nice` 10、`ps` を 5 秒に 1 回(約 0.07 秒)

## 失敗したとき

| 何が | どうなる |
|---|---|
| 手元で落ちた、時間切れ | Blocked にしない。GitHub を待つ。GitHub も 3 回で終わったら Blocked の理由に落ちたテストの名前を足す |
| `task watch` が止まった | `task _local-ci` は続く。次の `task watch` が結果を読む |
| `task _local-ci` が消えた(再起動など) | 残った子と worktree を片付け、1 回だけやり直す。2 回目は失敗とする |
| GitHub の 3 回が先に終わった | 手元の結果を待ってから決める(手元にも上限がある) |
| コメントを書けない | その確認では結果を使わず、次に書き直す。5 回だめなら、手元の結果を使わない |
| 道具(cargo、node、ruff)がない | `tests/ci/local.py` が失敗にする |

## 互換性

- 設定がなければ、呼び出しも動きも変わらない
- 古い版に戻すと `local_ci` の欄は無視され、GitHub だけを待つ
- Windows では使えない

## 安全

- PR のコードを、あなたのマシンであなたの権限で動かします。エージェントの実行と同じ信頼の範囲です
- 環境変数は、決めた名前だけを渡します(`PATH`、`HOME`、`LANG` など)。トークンは名前に関係なく渡りません。`HOME` の下の
  ファイル(`gh` のログインなど)は、テストからも読めます
- コメントでは、ホームのパスを `~` に、`名前=値` の値を `***` にします

## 確かめ方

- `tests/test_task.py`: 偽物の GitHub と偽物のコマンドで、受け入れ条件を 1 つずつ
- `tests/test_ci.py`: `tests/ci/local.py` と `macos.yml` のコマンド、順番、条件が同じこと。道具がないと失敗すること
- 実際のボードで確かめること: 持ち主が設定を入れてから、本物の runner 不足で 1 回

## タスクの分け方

1 つの PR です。

## HLD・LLD に入れる変更

- HLD: マージキューの責任、4.5 の図、手元のファイル、外の費用
- LLD: 4.8、5 章の表、6 章、外部の呼び出し、失敗の表、約束、テストの仕組み

## 決めてほしいこと

- なし。使い始める設定は [operations.md](../../operations.md#手元のマシンで代わりにテストする)
