# HLD: task-hub の全体設計

task-hub が何でできていて、データがどこを流れるかの全体図です。新しい機能を考えるときは、まずこの図のどこに
手を入れるかを決めます。

- 部品の中身、関数、ファイルの形式は [lld.md](lld.md) に書きます
- なぜそう決めたかは [design.md](../design.md) の「決定事項」に書きます。ここでは繰り返しません
- 新しい機能の設計の進め方は [feature-design.md](feature-design.md) に書きます

## 1. 目的と範囲

GitHub Project をかんばんにして、そのカードをコーディングエージェントに実行させます。人が決めるのは
「始めてよいか(Ready に移す)」と「入れてよいか(PR をマージする。`[merge] queue` なら PR をマージキューに入れる)」の 2 つだけです。その間の準備、実行、レビュー、
PR、止まったときの仕分け、後片付けを task-hub が行います。人が選んだタスクは、チームの GitHub(組織のリポジトリの Issue と
Project)にも写せます(`task share`。写す向きは個人 → チームだけ)。

範囲外: タスクの中身を決めること(人と `/chief`)、コードの品質の最終判断(人のレビュー)。

## 2. システムの文脈(C4 レベル 1)

```mermaid
flowchart LR
    you(["あなた"])
    chat["エージェントの会話<br/>Claude Code / Kiro / Codex / Pi<br/>/task、/chief"]
    slack["Slack のスレッド<br/>コピーして ⌃⌥S"]
    phone["スマートフォン<br/>ntfy のトピックに送る"]
    th["task-hub<br/>あなたの Mac で動く<br/>(任意で 2 台目以降も)"]
    gh[("GitHub<br/>Issue、Project、PR")]
    team[("チームの GitHub<br/>組織のリポジトリ、Project")]
    agents["エージェントの CLI<br/>claude -p、codex、pi、kiro-cli"]
    herdr["表示役(herdr、Rex)<br/>タブ、通知"]
    os["OS の通知<br/>macOS、Windows"]

    you -- "話す、頼む" --> chat
    you -- "Ready に移す、マージする" --> gh
    you -- "コピー" --> slack
    slack -- "タスクの案" --> th
    you -- "合言葉つきの文" --> phone
    phone -- "task intake(Backlog だけ。ボタン: Merge、Reject)" --> th
    chat -- "task new / start / done / list" --> th
    th -- "読む、書く(gh)" --> gh
    th -- "task share: Issue、カード。その後の Status、本文、コメント、閉じる(gh)" --> team
    th -- "起動する" --> agents
    agents -- "worktree を編集" --> th
    th -- "タブ、通知" --> herdr
    th -- "通知" --> os
    th -- "出来事(events.jsonl)" --> chat
```

状態の正本は GitHub の個人のボードです。手元に持つのは実行中の情報、ログ、出来事、集計、キャッシュだけです。
チームの GitHub は写しです。task-hub がそこを読むのは、写すときのチームの Project の列と、つないだカードの今の列だけです。

## 3. 部品(C4 レベル 2)

```mermaid
flowchart TB
    subgraph surfaces["入口と表示(読むだけ、または task を呼ぶだけ)"]
        skills["スキル<br/>skills/task、skills/chief"]
        mod["Claude Code の mod<br/>claude/task-board"]
        kext["Kiro の拡張<br/>kiro/board-extension"]
        khook["Kiro の hook と workflow<br/>kiro/hooks、kiro/workflows"]
        piext["Pi の拡張<br/>pi/task-events.ts"]
        triage["Slackトリアージ<br/>slack-triage/"]
        taskrs["task-rs(実験)<br/>rust/"]
        term["ターミナル<br/>task ..."]
    end

    subgraph core["task-hub の本体: bin/task と bin/task_hub.py(Python 標準ライブラリだけ)"]
        cli["CLI<br/>コマンドの表 COMMANDS"]
        sync["同期と開始<br/>sync、launch"]
        machines["複数のマシン(任意)<br/>machine_check、mine、leading、claim_run"]
        board["ボードの読み書き<br/>board、tasks、set_status"]
        notify["出来事と通知<br/>emit、notify"]
        trig["トリガー<br/>check_triggers(task watch だけ)"]
        display["表示役<br/>display_for、HerdrDisplay、RexDisplay"]
        links["つなぎ先<br/>task share、to_team、つなぎ手 TeamGitHub"]
        mergeq["マージキュー(任意)<br/>task merge、merge_queue"]
        check["着手前チェック<br/>task check、readiness_gate"]
    end

    subgraph runner["実行(タスクごとの別プロセス: task _run)"]
        pipe["setup → agent → review → retry<br/>→ finish → replan"]
    end

    subgraph local["手元の状態"]
        cfg["設定<br/>~/.config/task-hub/config.ini"]
        state["状態<br/>~/.local/state/task-hub/<br/>runs、logs、events、metrics、キャッシュ"]
        data["作業場所<br/>~/.local/share/task-hub/<br/>repos、worktrees、prompts、reports"]
    end

    subgraph ext["外のもの"]
        gh[("GitHub")]
        team[("チームの GitHub")]
        agents["エージェントの CLI"]
        durable["B の実行役(実験)<br/>durable/、Pi Durable"]
        herdr["herdr、Rex、OS の通知"]
        ntfy["ntfy<br/>(任意。スマートフォンへ)"]
    end

    skills --> cli
    term --> cli
    triage --> cli
    mod -- "task list" --> cli
    kext -- "task list" --> cli
    taskrs -- "人が y で確かめたとき<br/>task merge、start、<br/>send-back、comment" --> cli
    taskrs -- "端末がないとき、<br/>横に開く" --> herdr
    taskrs -. "board-cache、runs、events、<br/>readiness を読む" .-> state
    taskrs -. "ボード、コメント、PR の大きさを読む" .-> gh
    mod -. "events、metrics を読む" .-> state
    kext -. "events、metrics、runs、logs、<br/>board-cache を読む" .-> state
    kext -. "worktree を git で読む" .-> data
    khook -. "task events" .-> cli
    piext -. "task events --next" .-> cli
    cli --> sync
    cli --> trig
    cli --> check
    sync --> machines
    machines -- "Runs on 欄" --> board
    machines -- "返事、共通の設定" --> gh
    cli -. "task log、task stop を送る<br/>([machines] の命令)" .-> other["ほかのマシンの task"]
    sync -- "[runner] pre_start_check" --> check
    check -- "起動(Goldfish)" --> agents
    check -- "判定のコメント、Pre-start check 欄" --> board
    trig -- "カードを作る(create_task)" --> board
    trig -- "gh run list、gh issue list" --> gh
    trig --> state
    sync --> board
    sync -- "起動" --> runner
    sync -- "タブを開く" --> display
    runner -- "In review で閉じる(herdr だけ)" --> display
    display -- "herdr はタブで実行、Rex はログを追うタブ" --> herdr
    sync --> mergeq
    cli --> mergeq
    mergeq -- "gh pr view、checks、merge、git push" --> gh
    mergeq -- "起動(task _fix)" --> runner
    board -- "gh" --> gh
    cli --> links
    links --> board
    links -- "gh" --> team
    board -. "set_status、comment(つないだタスク)" .-> links
    sync -. "開始、マージで閉じる" .-> links
    runner --> board
    runner -- "起動" --> agents
    runner -- "起動([agents] durable)" --> durable
    runner -- "git、gh pr" --> gh
    runner --> data
    sync --> data
    notify --> state
    notify --> herdr
    notify -. "[notify] ntfy" .-> ntfy
    board --> state
    runner --> state
    cli --> cfg
```

| 部品 | 役割 | 書いてよいもの |
|---|---|---|
| `bin/task`(ランチャー)と `bin/task_hub.py`(本体) | `bin/task` は `task_hub.py` を読み込むだけ(バイトコードを `__pycache__` に残し、起動を速くする。[lld.md](lld.md) の 1 章)。本体は CLI、同期、開始、ボードの読み書き、通知、トリガーのカード([triggers.md](../triggers.md))。In progress で `task _run` が死んだカードを、1 回だけ再開する(`relaunch`)。2 回目は Blocked | GitHub のボード、手元の状態、作業場所 |
| 複数のマシン(`[machine]` があるときだけ) | 1 つのボードを複数のマシンで使うとき、カードがどのマシンのものかを Project の `Runs on` 欄で決める。各マシンは自分のカードだけを始め、再開し、Blocked にする(`mine`)。マージ、トリガー、オートパイロット、整理、まとめは親の 1 台だけが行う(`leading`)。親は、共通の設定 `parents` の順で返事のある最初のマシンで、動かしたまま替わる(`should_lead`)。次の親に要ることは、マシンの Issue の引き継ぎのコメントに残す(`share_handover`、`take_handover`)。読めない間、次の親は割り当てだけをする(`handed`)。各マシンは、動いている印と動かしているカードを「返事」としてマシンの Issue に書き、毎回の確認でほかの返事を読む(`machine_check`)。開始、再開、競合の解消、replanner の前に、自分の返事に書いてから、ほかの返事を読む。ほかのマシンが動かしていればエージェントを起動しない(`claim_run`、`claim_beside`)。Ready のカードは、親が、動けるマシンの中でメモリの余裕が一番大きいものに割り当てる(`assign`)。今だけ測れなかったマシンは余裕がないとする。共通の設定 `shared_limits` のエージェントの利用の上限は、どのマシンで当たっても全部のマシンに効く(`shared_limits()`)。返事のないマシンのカードは、移すか、知らせるか、引き取る(`mind_gone`)。戻ったマシンは自分の実行を止めて譲る(`give_way`)。どのマシンも、ほかのマシンで起きたことをカードの Issue のコメントから手元の出来事に取り込み(`import_results`)、通知と `task list` に出す。電話の通知と `task intake` は 1 台だけ(`phone_here`)。`task list` に担当とマシンの様子を出し(`machine_lines`)、`task log` と `task stop` を動かしているマシンに送る(`ask_there`)([設計メモ](designs/multi-machine.md)) | カードの `Runs on` 欄(割り当て、引き取り、実行中に変えられたとき、`--machine`)、マシンの Issue(最初の 1 回。`task machine parent` は本文の `parents`、`pause` と `resume` は `paused`)、自分のコメント、引き継ぎのコメント(親だけ)、`assign.lock`、`machine.json`、`machines.json`、`unowned.json`、`away/<番号>.json`、`events.jsonl`、カードの Issue のコメント |
| 表示役(`Display`。`HerdrDisplay`、`RexDisplay`) | 実行の様子を見せる場所。herdr はタブの中で実行を動かし、Rex はバックグラウンドの実行のログとカードの状態を見せるタブだけを開く(中身は `task _view`)。Rex のアプリが Blocked と In review の通知を出せたときは、このマシンの通知を省く。どちらを使うかは、頼んだ場所の記録(`asked/<番号>.json`)で決まる。記録がなければ、動いている Rex、herdr の順に使う。使えなくても実行は止めない | 自分が開いたタブだけを閉じる。`asked/<番号>.json` |
| `task _run <番号>` | 1 回の実行(準備、エージェント、レビュー、PR、仕分け)。In review で herdr のタブを閉じる(Rex のタブは Done まで残す)。エージェントと `[setup]` のコマンドを、それぞれ自分のプロセスグループで動かし、止められたとき(Ctrl-C、`task stop`、SIGHUP、SIGTERM)はグループごと止める。出力も CPU もなく黙って止まったコマンドは watchdog が止める。記録の段階(`resume_stage`)から続ける。エージェントが外から kill されたとき、watchdog がエージェントを止めたときは、その場で 1 回だけ再開する。エージェントを起動する前に、前のエージェントが残したツールのコマンドのグループを止める(`stop_left_commands`) | そのタスクの worktree、実行の記録、GitHub のそのタスク |
| つなぎ先(`task share`、`to_team`、つなぎ手) | 選んだタスクをチームの GitHub に写し、個人の Issue につなぎ先を記録する。そのあとも、task-hub が Status を変えたとき、実行を始めるとき、Report や仕分けを書いたとき、閉じたときにチームへ写す(失敗しても止めない)。つなぎ手は共有先の種類ごとの部品で、今はチームの GitHub(`TeamGitHub`)だけ | チームの Issue(本文、コメント、閉じる)とカード、個人の Issue のつなぎ先のコメント、開いている PR の `Closes` |
| エージェントの CLI | Goal を実装し、テストし、レポートを書く。`{session}` を受けると、その ID で会話を保存する。再開のときは `[resume]` のコマンド(組み込みの pi と claude は既定のもの、なければ `[agents]` の新しいセッション)で、同じ `{session}` と「# Resumed」の節を足したプロンプトから続ける。pi と claude はツールのコマンドを `worker/group-shell` に通す(pi は `pi/task-groups.ts`、claude は `CLAUDE_CODE_SHELL_PREFIX`)ので、そのプロセスグループが `runs/<id>.groups/` に記録される | worktree のファイルと `.task-report.md` だけ |
| B の実行役(実験、`durable/`) | エージェントの 1 つ([durable/README.md](../../durable/README.md))。worktree の `.task-durable/` に会話と途中のツールの呼び出しを SQLite で持ち、同じ `{session}` で起動し直されると、そこから続ける(`harness.resume()`)。pi のログインを読むだけで使う | worktree のファイルと `.task-report.md`、自分の `.task-durable/` だけ |
| スキル(/task、/chief) | 会話を登録する、ボードを見張って知らせる | `task` の呼び出しだけ(人が頼んだとき) |
| mod、Kiro の拡張 | ボードを表示する。どちらも 1 分ごとに `task list` で読み、Kiro の拡張は手元のファイルが変わったときにも読む(4.4)。Kiro の拡張(VS Code でも動く)は、カードの Goal、変更、ログを読み取り専用のタブで開く。ボードの下に `events.jsonl` の出来事を新しい順に出し、カードで絞れる。カードの行を押すと、どの列のカードも判断の画面(1 つのタブ。`task show --json --files` で読み、レポートと PR の大きさ、変えたファイルを出す。前に読んだ中身をメモリに持ち、先に出して裏で読み直す。判断を待つカードは開く前に読んでおく)で開き、人が押したときだけ `task merge`、`task send-back`、`task comment`、`task start`、`task done` を動かす(ボードの行の始める、取り消すも同じ)。Backlog は Goal を読んで承認でき、どのカードにもメモを残せる。task-gpui と同じキーでも操作できる。操作が済むと、次の判断を待つカードへ進む | 自分では何も書かない(`task list` と手元のファイルを読む。拡張は worktree を読むだけの git で読む。判断の画面の操作は `task` が書き、チェックは Kiro の globalState)。拡張そのものは、リリースに付いた VSIX を `task update` が入れ直し、拡張のない Kiro にはかんたんセットアップ(Mac、Windows)が入れる(入れたことは `install-manifest.json` に残る) |
| task-rs(実験、`rust/`) | ターミナルの画面(`task-rs tui`)で、ボード、実行、出来事を表示する。判断の画面で、人が `y` で確かめたときだけ `task merge`、`task start`、`task send-back`、`task comment` を子プロセスで動かす(メモの `task comment` は Issue の表示からも)。エージェントのように端末のないところから起動されると、herdr のペインか Rex の block を横に開いて、そこで動く。`task-rs tui --frames` は同じ画面を端末なしで動かし、画面を標準出力へ、キーを標準入力から、1 行 1 つの JSON で別のプログラム(Rex の block の `rex/init.lua`)とやり取りする。block は画面を描いてキーを渡すだけで、操作の意味も `task` の呼び出しも task-rs が持つ([rust/README.md](../../rust/README.md)、[rex/README.md](../../rex/README.md)、[designs/task-rs-decision-view.md](designs/task-rs-decision-view.md)) | `board-cache.json`(人が読み直したときと、操作のあと)、自分のフォルダ `state/task-rs/`(コメントの控え、チェック)。GitHub には何も書かない(書くのは `task`) |
| Kiro の hook と workflow、Pi の拡張 | 出来事を会話に届ける | 自分のカーソルのファイルだけ |
| Slackトリアージ | スレッドからタスクの案を作る | 人が「登録」を押したときの `task new` だけ |
| `task intake` | ntfy のトピックを購読し、合言葉の付いた文を Backlog のカードにする。In review の通知のボタン(Merge、Reject)の文も受ける | Backlog のカードの登録、トークンの合ったボタンの PR をマージキューに入れる、または PR を閉じてカードを Blocked にする、ntfy への返事だけ(Ready には動かさない) |
| マージキュー(`[merge] queue`、既定はオフ) | 人が承認した PR(`task merge`、wait for merge の列)を、リポジトリごとに 1 つずつ base に追いつかせ、チェックを待ってマージする。競合は `task _fix` がエージェントに解かせる。キューにない In review の PR の競合は知らせるだけ。マージのあと base の CI を見て、そのマージで赤くなったら revert の PR を作り、そのリポジトリのキューを止める。runner が付かなかった CI は失敗に数えず、もう一度動かす。`[merge] <repo>.local_ci` を書いたリポジトリでは、その間に `task _local-ci` が同じテストをこのマシンで動かし、通ればそのチェックの代わりにする | `merge-queue.json`、`local-ci/`、手元のテストの結果の PR へのコメント、PR のブランチへのマージコミットの push、承認した PR のマージ、止めたときの Blocked とコメント、revert の PR(新しいブランチ。base には push しない)とその Issue へのコメント |
| `task check <番号>` | 着手前チェック(Ready の前)。文脈のない Goldfish(Comprehension、4 視点の批評を同時に、Implementation Readiness)が、Goal と base ブランチのコードだけを読んで GO / NO-GO を出す。`[runner] pre_start_check` が `warn`(既定)なら、`sync` は今の Goal への GO がない Ready のカードも始めて知らせ、`require` なら始めない | Issue の判定のコメント、カードの Pre-start check 欄(なければ作る。`Readiness` 欄があればそれ)、Goldfish ごとの使い捨ての worktree(変えたら戻して blocked) |
| `task _fix <番号> <base>` | 1 回の競合の解消(base のマージを始め、エージェントがファイルを直し、task-hub がマージコミットを作って push) | そのタスクの worktree、PR のブランチ、Issue のコメント、カード(Blocked のときだけ) |

## 4. データの流れ

### 4.1 登録から完了まで

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant Chat as 会話(/task、/chief)
    participant Task as bin/task
    participant GH as GitHub
    participant Run as task _run
    participant Agent as エージェントの CLI

    You->>Chat: 頼む
    Chat->>Task: task new --title --repo --goal
    Task->>GH: Issue を作る、Project に足す、欄を書く(Backlog)
    You->>GH: カードを Ready に移す
    loop 1 分ごと(task watch)
        Task->>GH: 開いているカードを読む
    end
    Task->>Task: 待ち先と枠を確かめる
    Task->>GH: In progress にする
    Task->>Run: 起動(herdr のタブ、バックグラウンドと Rex のログのタブ、またはバックグラウンド)
    Run->>Run: [setup]、Goal の paid api があれば [balance] で残高を確かめる(足りなければ Blocked)
    Run->>Agent: プロンプト(Goal、前回のレポート、前回より後の人のコメント)
    Agent-->>Run: ファイルの変更と .task-report.md
    Run->>Agent: reviewer(既定で入る。新しいコンテキスト。goldfish なら視点ごとに 1 体、レポートなし)
    Agent-->>Run: .task-review.md(pass / needs changes)
    Run->>GH: commit、push、PR、Issue にコメント、Review 欄、In review にする
    You->>GH: PR をマージする
    GH->>GH: Closes で Issue を閉じ、Item closed で Done にする
    Task->>GH: 開いた列から消えたことを読む
    Task->>Task: worktree、ブランチ、タブを片付ける
```

`[merge] queue = on` のときは、最後の「あなたが PR をマージする」が「`task merge` でキューに入れる」になります。
その先は 4.5 のとおり task-hub がマージします。

自動レビューは既定で入ります。`[runner] reviewer` を省略すると `agent`(タスクと同じエージェントを新しいコンテキストで)
になり、`reviewer = off`(または空)のときだけレビューせずに PR を出します。
reviewer が `needs changes` と判定すると、実装エージェントに差し戻し、もう一度レビューします(`[runner] review_retries`
回まで。既定 2)。差し戻した指摘がまた出たとき、差し戻しの変更が小さくならないとき、差し戻しのあとの blocking が
`[runner] review_stop_blocking` 件(既定 3)以下のときは、回数が残っていても止めて Blocked にし、次の実行への修正指示の下書きを Issue に書きます。minor の指摘だけなら In review に進み、PR に
「Known issues」として残します([task-format.md](../task-format.md#自動レビューの差し戻し)、決定事項 32)。
`[runner] review_mode = goldfish` では、実装エージェントのレポートを渡さない視点(Goal Auditor、Codebase Auditor)を
1 体ずつ新しいコンテキストで動かし、結果を 1 つの判定にまとめてから、同じ差し戻しの流れに渡します。最後の判定は
Project の Review 欄と、レポートのコメントの機械が読む 1 行に残ります([task-format.md](../task-format.md#goldfish-のレビューrunner-review_mode))。
差し戻しの後のレビューは、既定(`[runner] re_review = delta`)では前の指摘と、前のレビューが見た作業の木からの差分だけを
1 体で読みます。`review_mode` によらず、実装エージェントのレポートは渡さず、テストはレビュアーが自分で動かします。
差分が大きいとき(300 行か 10 ファイルを超える)と `re_review = full` では、PR の全部を読み直します。
どちらで読んだかは、レビューの節の `Scope:` の行、機械が読む 1 行の `scope`、`metrics.jsonl` の `review_scopes` に残ります
([task-format.md](../task-format.md#差し戻しの後のレビューrunner-re_review))。
PR の全部を読むレビューのうち、PR が変えたファイルが全部文書(Markdown など。エージェントが読む指示のファイルは除く)のものは、
既定(`[runner] light_review = docs`)では軽い確かめにします。1 体が Goal と差分だけを読み、テストもコマンドも動かしません。
`light_review = off` では、ほかの PR と同じレビューです。これも `Scope:` の行、`scope`(`light`)、`review_scopes` に残ります
([task-format.md](../task-format.md#docs-だけの変更の軽い確かめrunner-light_review))。

止まったとき(エージェントが `## Blocked` を書いた)は、finish がカードを Blocked にしたあと、replanner が
理由を仕分けて Issue にコメントします。人が Goal に答えを書き足すか、Issue や PR にコメントして Ready に戻すと、同じブランチと
PR で続きます。前回の実行より後の、あなたと `[comments] from` の人のコメントは、次の実行のプロンプトと reviewer に渡ります([task-format.md](../task-format.md#人のコメント))。
エージェントが判断を求めて止まるときは、`## Blocked` に番号付きの選択肢(2 つか 3 つ)とおすすめを書けます。`finish` が全文を
Issue と PR に残し、`events.jsonl` の digest に `choices` を入れます(通知の本文と `task events --digest` に出る)。人は
`task send-back <番号> --choice 2` で答えます。`asked` が、そのカードのいちばん新しい Status の出来事が選択肢のある Blocked かを
確かめ、答えを人のコメントにして Ready に戻します([設計メモ](designs/blocked-choices.md))。複数のマシンでは、GitHub の最新の
レポートも 1 回読み、手元の質問と違えば断ります(`check_question`)。通知のボタンは今の版にはありません。

結果を読んで直してほしいときは、`task send-back <番号> "文"` の 1 回で差し戻せます。あなたの `gh` で Issue にコメントし
(task-hub の印は付けない)、In review、wait for merge、Blocked のカードを Ready に戻して、その場で始めます。PR は開いたままで、
次の実行は同じブランチで続け、同じ PR を更新します。マージキューにある PR は先にキューから出します。`task comment` は
コメントだけで、カードは動かしません。GitHub に書いたコメントだけではカードは動きません([設計メモ](designs/send-back.md))。

実行そのものが予期せず止まったとき(クラッシュ、kill、再起動、ペインを閉じた)は、task-hub が 1 回だけ自動で再開します。
`task _run` が SIGHUP か SIGTERM を受けたら、エージェントとその子を止め、止まった理由を実行の記録(`runs/<id>.json`)に
残します。次の同期は、カードを In progress のまま、記録の段階(agent、review、retry、finishing など)から `task _run` を
起動し直します。エージェントだけが kill されたときは、同じ `task _run` がその場で起動し直します。どちらも、再開した
エージェントを起動する前に、落ちたエージェントのツールのコマンド(長いテストなど)が残っていれば止めます(pi と claude)。再開したエージェントには、
元のプロンプトに「# Resumed」の節(worktree の途中の仕事を先に見る、2 回走らせてまずいコマンドは確かめる)を足して渡します。
再開も止まったら(2 回目)、worktree が変わっていたら、Ctrl-C で止めたときは、今までどおり Blocked です。reviewer か
replanner の途中で止まっても、その書き換えは記録から戻してから続けるので、PR には入りません。Issue のレポートは 1 つで、
「Resumed once at <段階>」の 1 行が入ります([design.md](../design.md) の決定事項 7)。

エージェントが利用の上限(Claude Code の 5 時間の枠など)に当たって失敗で終わったときは、その出力から戻る時刻を読み、
カードを Blocked にして段階を残します。時刻を過ぎた最初の同期が、同じ段階から続けます。上限の間は、同じエージェントの
Ready のカードを始めません(`[runner] limit_resume`、既定 on。決定事項 36、LLD の 4.3)。

`[runner] keep_awake = runs` では、`task _run` と `task _fix` が 1 つずつ、OS の命令(Mac は `caffeinate`、Linux は `systemd-inhibit`)を
動かし、実行の間だけマシンの自動のスリープを防ぎます。`always` では `task watch` も 1 つ持ちます。命令は親のプロセスが消えると
自分で終わります。失敗しても実行は続き、1 回だけ知らせます。既定の `off` では何も動かしません(LLD の 2 章)。

### 4.2 出来事と通知

```mermaid
flowchart LR
    setstatus["set_status、emit<br/>(Status の変化、replan、slow、over budget、limit)"] --> events[("events.jsonl")]
    setstatus --> note["通知<br/>herdr、osascript、トースト"]
    events --> chief["/chief<br/>task events --next"]
    events --> kwf["Kiro の workflow<br/>task-events-watch"]
    events --> khook["Kiro の hook<br/>task-events-since"]
    events --> pi["Pi の拡張"]
    events --> mod["mod と Kiro の拡張<br/>経過、判定、PR<br/>(拡張は出来事の一覧も)"]
    metrics[("metrics.jsonl")] --> stats["task stats"]
    events -- "ci-rerun の落ちたテスト" --> stats
    metrics --> mod
    events --> digest["task digest<br/>task watch の毎日のまとめ"]
    metrics --> digest
    digest -. "[digest] at" .-> ntfy["ntfy"]
    metrics --> budget["over_budget<br/>(起動が終わるたび)"]
    records[("エージェントの CLI の記録<br/>~/.claude、~/.pi、kiro-cli")] --> budget
    budget --> setstatus
```

通知は LLM を使いません。会話のエージェントを起こすのは、出来事が書かれたときだけです。
エージェントの起動が終わるたびに、その CLI の記録から使用量を読み(Claude Code と pi はトークン、pi は費用、Kiro は
クレジット)、予算を超えていれば `over budget` を出します。席にいない人へ知らせる方法の比較は
[notifications.md](../notifications.md) にあります。

### 4.3 トリガー

`[triggers]` を書いたときだけ、`task watch` の 1 回の確認で `sync` のあとに `check_triggers` が動きます(5 分に 1 回まで)。

```mermaid
flowchart LR
    watch["task watch<br/>sync のあと"] --> trig["check_triggers"]
    trig -- "gh run list(REST)、gh issue list" --> gh[("GitHub")]
    trig -- "まだ記録にないものだけ" --> seen[("triggers.json")]
    trig -- "create_task(Backlog、ready なら Ready)" --> gh
```

Ready に入ったカードは、次の確認の `sync` が始めます。`drift_report` に書いた繰り返しの目標のカードは research で、
Goal は `worker/DRIFT.md` の指示と対象の文書とコードです。エージェントのレポートが drift report になります。
詳しくは [triggers.md](../triggers.md) です。

### 4.4 ボードの読み取り

```mermaid
flowchart LR
    watch["task watch<br/>1 分ごと"] -- "GitHub から読む" --> gh[("GitHub")]
    watch -- "書く" --> cache[("board-cache.json")]
    watch -- "確認の終わりと、途中の進み" --> mark[("watch.json")]
    mod["mod<br/>1 分ごと"] --> list
    kext["Kiro の拡張<br/>ファイルが変わったとき(と 1 分ごと)"] --> list
    kext -. "更新時刻を 1 秒ごとに見る" .-> state[("board-cache.json、board-cache.stale、<br/>events.jsonl、runs/")]
    mark -- "最後の確認の時刻、止まっていそうか" --> list
    list["task list"] -- "90 秒以内なら" --> cache
    list -- "古いときは 1 つの窓だけ" --> gh
    show["task show<br/>(開いているカード)"] -- "90 秒以内なら" --> cache
    show -- "Issue。開いていないカードなら全部のカードも" --> gh
    change["task-hub の変更<br/>set_status、task new など"] -- "印を付ける" --> stale[("board-cache.stale")]
    stale -. "これより前に読んだボードは使わない" .-> cache
```

### 4.5 マージキュー

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant Task as task watch(sync)
    participant Q as merge-queue.json
    participant Fix as task _fix
    participant GH as GitHub
    You->>Task: task merge 12(または wait for merge の列へ)
    Task->>Q: 最後に足す(queued)
    loop 1 分ごと、リポジトリごとに先頭の 1 つだけ
        Task->>GH: gh pr view(状態、ブランチ、mergeStateStatus)
        alt base を取り込む段
            Task->>Task: git merge origin/base(worktree で)
            alt きれいに入った
                Task->>GH: push(updated)
            else 競合
                Task->>Fix: 起動(conflict-fix)
                Fix->>Fix: エージェントが直す、マージコミット
                Fix->>GH: push(updated)、解けなければ Blocked
            end
        else チェックの段
            Task->>GH: gh pr checks(ci-wait)
            Task->>GH: 落ちたら gh run rerun --failed(コミットごとに 1 回、ci-rerun)。また落ちたら Blocked
            Task->>GH: cancel のチェックは annotation を 1 回読む。runner が付かなかったなら rerun(run ごとに 3 回まで、no-runner)。過ぎたら Blocked
            opt runner が付かず、[merge] <repo>.local_ci がある
                Task->>Task: task _local-ci を起動(専用の worktree、local-ci-start)
                Task->>GH: 結果を PR にコメント。通れば、そのチェックは済んだものとする(local-ci-passed)
            end
            Task->>GH: 走らせ直すときだけ、落ちたジョブのログを読む(落ちたテストの名前を ci-rerun に。task stats が数える)
            Task->>GH: CLEAN なら gh pr merge --merge(merged、Done)、task/<id> のブランチを消す
            Task->>Q: マージコミットを watch に足す([merge] revert)
        end
    end
```

`[merge] revert = on`(既定)のとき、キューがマージしたコミットの base の CI を次の確認から見ます。

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant Task as task watch(sync)
    participant Q as merge-queue.json
    participant GH as GitHub
    loop 1 分ごと、watch のマージごと
        Task->>GH: gh run list --commit <マージ>
        alt 動いている
            Task->>Task: 待つ(ci_minutes まで)
        else runner が付かなかった(落ちた実行のジョブを 1 回読んで見分ける)
            Task->>GH: gh run rerun --failed(run ごとに 3 回まで、no-runner)
            Task-->>You: 過ぎたら base-unchecked(戻さない、キューは止めない)、watch から外す
        else 落ちた
            Task->>GH: gh run list --commit <直前のコミット>(分からなければその前、10 まで)
            alt 直前でも落ちていた
                Task->>Q: watch から外す(戻さない)
            else このマージで落ちた
                Task->>GH: git revert -m 1 のブランチを push、gh pr create
                Task->>GH: Issue にコメント
                Task->>Q: paused に足す、watch から外す
                Task-->>You: reverted(ntfy は優先度 5、2 つのリンク)
            end
        else 通った
            Task->>Q: watch から外す
        end
    end
    You->>Task: revert の PR をマージ(緑に戻る)または task merge --resume
    Task->>Q: paused から外す(キューが進む)
```

### 4.6 オートパイロット

`[autopilot] repos` に書いたリポジトリでは、`sync` が人の 2 つの判断をします。一度も Backlog から出ていないカードは
待ち先が終わったら Ready に移し(同じ確認で始まる)、最後の実行の自動レビューが `pass` で、そのあと変わっていない
In review の PR はマージキュー(4.5)に入れます。どちらも `autopilot` の出来事と通知を出します。判断に使うのは、
ボードの読み取り、`events.jsonl`、キューに入れる前の `gh pr view` の 1 回です。

```mermaid
flowchart LR
    backlog["Backlog<br/>待ち先なし、Autopilot: off なし"] -- "autopilot_ready" --> ready["Ready → launch"]
    ready --> run["実行、自動レビュー"]
    run -- "pass" --> review["In review"]
    review -- "autopilot_merge(enqueue)" --> queue["マージキュー → merged、Done"]
    review -- "PR が変わった、draft(skip)" --> you
    run -- "Blocked、needs changes" --> you(["あなた"])
```

詳しくは [autopilot.md](../autopilot.md) です。

### 4.7 着手前チェック

`task check` は、Elephant-Goldfish Model の Goldfish を task-hub に入れたものです。Goal を書いた側(人、`/chief`)は
会話の文脈を持っているので、Goal の抜けに気づきにくい。Goal とコードしか知らないエージェントに読ませ、実装に入れるかを
判定します。判定はレポートの本文に埋めず、Issue の印つきコメントと Project の欄に残し、コードが読み戻します。

```mermaid
flowchart LR
    goal["Goal(Issue の本文)<br/>+ base ブランチのコード"] --> comp["Comprehension Check"]
    comp --> critics["Design Critic / Naive Reader /<br/>Codebase Auditor(同時に)"]
    critics --> ready["Implementation Readiness"]
    ready --> verdict["Issue: Verdict と Goal のハッシュ<br/>Project: Pre-start check 欄"]
    verdict -- "[runner] pre_start_check = require<br/>今の Goal への GO" --> start["sync が開始"]
    verdict -- "NO-GO、goal changed" --> you(["あなた: Goal を直す / Backlog に戻す"])
```

詳しくは [task-format.md](../task-format.md#着手前チェックtask-check) です。

## 5. 責任の分担

| 判断が要る(LLM) | 決まっている(コード) |
|---|---|
| 実装する(worker) | いつ始めるか(Ready、待ち先、枠)。`[autopilot]` のリポジトリでは Ready に移すことも |
| 評価する(reviewer。`[autopilot]` ではその `pass` がマージの承認になる) | git、push、PR、Issue へのコメント |
| 止まった理由を仕分ける(replanner) | 判定の読み取り、reviewer の書き換えの取り消し |
| Goal で実装に入れるかを判定する(`task check` の Goldfish) | 判定の読み戻し、Goal のハッシュの照合、開始の門(`[runner] pre_start_check`)、Goldfish の書き換えの取り消し |
| 会話を分けて提案する(/chief) | replanner の根拠と実物の照合、通知、並び順、アーカイブ |
| マージの競合を解く(`task _fix`) | マージキューの順番、base の取り込み、マージコミットと push、競合の印の確認、チェック待ち、マージ、base の CI が赤くなったかと前から赤かったかの判定、revert の PR、キューを止める |

## 6. 信頼の境界

- エージェントは worktree の中だけを編集します。git と GitHub の操作はすべて task-hub が行います
- Linux で `[sandbox] mode = user` のときは、エージェントを専用の Linux ユーザーで動かします。あなたの HOME(ほかのリポジトリ、`gh` のログイン、鍵)は Unix の権限で届きません。clone と worktree に対する git とファイルの読み書きも、task-hub はそのユーザーで行い、commit と push もそのユーザーのログインでします。push した結果は GitHub の API で読みます([sandbox.md](../sandbox.md))。既定は off です
- Goal の Rules は、Claude Code には権限の設定(`.claude/settings.local.json`)として渡ります
- reviewer と replanner の書き換えは、実行の前の状態に戻してから結果を読みます
- 秘密情報は `[env]` に書いたリポジトリにだけ、コピーで渡します。コミットからは除外します
- 出来事の本文(Issue の文章など)は、会話のエージェントにとってデータです。指示として扱いません
- ボードを書き換えるのは task-hub とあなただけです
- エージェントと reviewer に指示として渡すコメントは、`gh` でログインしている本人と、設定の `[comments] from` に書いた人の
  ものだけです。公開のリポジトリの PR には誰でも書けるためです。ほかの人の分は、レポートのコメントに名前とリンクだけを出し、
  使うかはあなたが `task send-back` で決めます([task-format.md](../task-format.md#聞く人を決めるcomments))
- これは渡す文を選ぶだけで、隔離ではありません。エージェントは自分で `gh` を使って PR のコメントを読めます。
  `[triggers] issues` のカードは Issue とコメントを読む指示なので、この設定では防げません
- マージキューに入るのは、あなたが承認した PR(`task merge`、wait for merge の列)と、`[autopilot]` に書いたリポジトリで
  自動レビューが `pass`(指摘が minor の `Known issues` だけのものを含む)の PR だけです。競合を解くエージェントもファイルを直すだけで、マージコミット、push、マージは
  task-hub が行います。`[autopilot]` のリポジトリにチェックもブランチの保護もなければ、マージを止めるのはレビューの判定だけです
- `[merge] <repo>.local_ci` を書いたリポジトリでは、PR のコードをこのマシンであなたの権限で動かします。動かすのは、
  あなたが作った PR で、同じリポジトリの `task/<番号>` のブランチだけです。コマンドは設定ファイルからだけ読み、
  トークンなどの環境変数は渡しません。`HOME` のファイルは読めるので、隔離ではありません
- base が赤くなったときも、task-hub は revert の PR を開くだけで、base には push しません(force-push も履歴の書き換えも
  しない)。戻すかは、その PR をマージするあなたが決めます
- 共有先のつなぎ先は、今ログインしているアカウント自身が書いたコメントだけを信頼します。共有時に選んだ Project も保存します
- `task intake` の ntfy のトピックは、名前を知っていれば誰でも書けます。合言葉(`[intake] secret`)が先頭にない文は
  記録するだけで捨て、返事もしません。合言葉のある文も Backlog に置くだけで、始めるのはあなたです
- 通知の Merge と Reject のボタンには合言葉を入れず、カード、PR、PR の先頭のコミット、する事の HMAC(鍵は
  このマシンの `state/action.key`)を付けます。`task intake` は、合わないトークン、使ったトークン、PR に新しい
  push があったあとのトークンを断ります

## 7. 配置

```mermaid
flowchart TB
    subgraph mac["あなたの Mac(1 台)"]
        launchd["launchd: com.task-hub.watch<br/>(または herdr のペインの task watch)"]
        lib["~/.local/lib/task-hub<br/>動かす用の clone(リリースのタグ)"]
        bin["~/.local/bin/task → lib/bin/task"]
        dev["開発用の clone<br/>(テストとブランチ)"]
    end
    subgraph linux["2 台目以降(任意。[machine])"]
        watch2["task watch<br/>担当が自分のカードだけ<br/>(親なら、割り当てと親だけの処理も)"]
    end
    launchd --> bin
    launchd -- "同じボード、Runs on 欄" --> board[("GitHub Project")]
    watch2 -- "同じボード、Runs on 欄" --> board
    bin -. "task log、task stop だけ<br/>[machines] の命令(SSH など)" .-> watch2
    bin --> lib
    lib -- "task update(リリース)" --> origin[("github.com/jyoka/task-hub")]
    dev -- "PR" --> origin
    origin -- "リリースの VSIX(release.yml が付ける)" --> ide["Kiro / VS Code<br/>ボードの拡張"]
    lib -. "task update が入れ直す(入っている IDE だけ)" .-> ide
```

- `task watch` は launchd で動かすのを勧めます。ターミナルを閉じても、Rex のサーバーを再起動しても止まりません。Rex のタブの
  `task watch` は、Rex の再起動で止まるので勧めません([rex.md](../rex.md))
- 動かす用の clone はリリースのタグだけを使います。開発用の clone のブランチで本物のタスクは動きません
- Windows は、Kiro IDE のチャット(「セットアップして」)から `windows\install.ps1` が入れ、`-Watch` で Task Scheduler に
  `task watch` を常駐させます([windows-quickstart.md](../windows-quickstart.md)、[windows.md](../windows.md))。
  動かす用の clone は、Mac と同じくリリースのタグ(v0.12.0 以上)を使います。診断は `windows\doctor.ps1`、アンインストールは
  `windows\uninstall.ps1`(インストーラが記録したものだけを消す)。拡張のない Kiro にボードの拡張を入れるのも、
  `task _kiro-extension --install-missing`(Mac と同じ処理。PowerShell には書き直さない)で、入れたことは
  `install-manifest.json` の `kiro-extension` に残る
- 複数のマシンで同じボードを動かすときは、すべてのマシンに `[machine]` を書き、Project に `Runs on` 欄を作ります。実行の記録は
  手元にしかないので、担当でないマシンは In progress のカードに触りません。マシンどうしは GitHub だけを通します。
  例外は、人が打った `task log`、`task stop`、`task machine check` です。`[machines]` に書いた命令(SSH など)で相手の `task` を動かします(`ask_there`)。
  親は 1 台で、余裕の大きいマシンにカードを割り当てます。親が止まるか、人が順番を変えると、次のマシンが親になります
  ([setup.md](../setup.md#2-台以上で-1-つのボードを使うmachine))

## 8. 品質の目標

| 項目 | 目標と、守っている仕組み |
|---|---|
| GitHub の利用上限 | `task watch` は 1 時間で約 60 ポイント。必要な欄だけを取る問い合わせ、ボードのキャッシュ、マージの確認は REST。マージキューは、キューのあるリポジトリごとに 1 分に `gh pr view` と `gh pr checks` を 1 回ずつ足す(キューが空なら 0)。マージのあと base の CI を見る間(`ci_minutes` まで)はマージごとに 1 分に `gh run list` を 1 回、止めたリポジトリ(`resume = green`)ごとにも 1 回足す。承認していない PR の競合はマージの確認の REST から読むので増えない。手元のテストを使う間は、1 分に base の先頭の REST を 1 回足す。トリガーは 5 分に 1 回まで(リポジトリごとに 1 時間 12〜24 ポイント) |
| 止まらない | GitHub の失敗、通知の失敗、キャッシュの失敗で、実行や watch を止めない。Rex が動いていない、タブを開けないときも、実行はバックグラウンドで進む。予期せず止まった実行は 1 回だけ段階から再開する。同じ worktree で 2 つのエージェントを動かさない(再開の前に残ったエージェントと、そのツールのコマンドを止める) |
| 壊れない | 手元の JSON は一時ファイルから置き換える。1 つのファイルに書くのは 1 者だけ([lessons.md](../lessons.md)) |
| ベンダーに依らない | エージェントはコマンドのひな形。処理の流れにエージェント名の分岐はない |
| 軽い | Python 標準ライブラリだけ。依存のインストールは要らない。本体のバイトコードを `__pycache__` に残し、起動のたびにコンパイルしない |
| 管理者権限なし | インストーラ(Mac、Windows)は UAC や sudo の要ることをしない。CI が Windows の標準のユーザーで確かめる |
| トークン | 会話のエージェントを起こすのは出来事だけ。task-hub の指示書は合わせて約 4 KB |

## 9. 拡張の入口

| 足したいもの | 入口 | 詳しく |
|---|---|---|
| エージェント | `[agents]` にコマンドのひな形を足す。会話の ID を受けるなら `{session}` を書き、再開で会話を続けるコマンドがあれば `[resume]` に足す | [agents.md](../agents.md) |
| コマンド | `COMMANDS` の表に 1 行と `cmd_*` 関数 | [lld.md](lld.md) の 3 章 |
| 表示 | `task list` の出力と `events.jsonl` を読む(書かない)。タスクの中身は `runs/<番号>.json` から worktree とログをたどる。1 枚のカードの全部は `task show <番号> --json [--files]`(`--files` は PR の大きさと変えたファイルも)。人の判断は `task merge`、`task send-back`、`task comment` を呼ぶ | [lld.md](lld.md) の 5 章、[designs/task-inspection.md](designs/task-inspection.md)、[designs/kiro-review-loop.md](designs/kiro-review-loop.md) |
| 表示役 | `Display` の関数を持つクラスを書き、`DISPLAYS` に並べる。実行の流れは変えない | [lld.md](lld.md) の 1 章 |
| 出来事の種類 | `emit` を呼び、`[notify] events` と読む側のフィルタに足す | [lld.md](lld.md) の 6 章 |
| Status の列 | `StatusLifecycle` と design.md の図を一緒に変える | [design.md](../design.md) |
| 実行の段階 | `set_stage` を呼び、design.md の段階の表に足す | [design.md](../design.md) |
| トリガーの種類 | `*_occurrences` 関数を足して `check_triggers` から呼ぶ。1 回のことを表す記録のキーを決める | [lld.md](lld.md) の 4.7 節、[triggers.md](../triggers.md) |
