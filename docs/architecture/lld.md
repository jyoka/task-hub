# LLD: task-hub の詳細設計

[hld.md](hld.md) の部品の中身です。関数、プロセス、ファイルの形式、外部の呼び出し、守るべき約束を書きます。
関数名は `bin/task_hub.py` のものです。行番号は変わるので書きません(`grep -n "^def <名前>" bin/task_hub.py` で探します)。

## 1. bin/task の構成

`task` のコマンドは 2 つのファイルでできています。どちらも Python 3.10 以上の標準ライブラリだけです。

| ファイル | 中身 |
|---|---|
| `bin/task` | ランチャー(約 30 行)。リリースの版 `VERSION` を持つ。Windows で UTF-8 モードでなければ、`-X utf8` の子として自分を動かし直す。そのあと `task_hub.py` をモジュール `task_hub` として読み込み、`main` を呼ぶ |
| `bin/task_hub.py` | 本体(約 10,000 行)。`VERSION` は `bin/task` の行から読む(`launcher_version`) |

分けているのは起動を速くするためです。Python は、拡張子 `.py` のないスクリプトのバイトコードを残さず、起動のたびにソースから
コンパイルします。モジュールとして読み込めば、バイトコードが `bin/__pycache__/task_hub.cpython-<版>.pyc` に残り、
`task_hub.py` が変わらないかぎり次の起動から使われます(更新時刻と大きさで見る)。`__pycache__` に書けないとき(読み取りだけの clone、
`[sandbox]` のエージェントのユーザー)は書かずに、毎回コンパイルします。`__pycache__/` は `.gitignore` にあります。

- 実行のコマンドは今までどおり `<python> bin/task _run <番号>`(と `_fix`)です(`BIN`)。`alive`、task-rs、
  `windows\uninstall.ps1` は、このコマンドの行で実行を見分けます。`task` の表示の `bin:` も `bin/task` です
- `VERSION` を `bin/task` に置くのは、`task update` が更新のあとに `bin/task` の `VERSION` の行を読むからです(`lib_version`)。
  ランチャーより前のリリースの `task update` も、新しい版を読めます
- テストと `kiro/install-board` は `bin/task_hub.py` を `SourceFileLoader` でモジュールとして読み込みます

`bin/task_hub.py` は 1 ファイルを、見出しのコメント `# ---------- ... ----------` で分けています。上の層は下の層だけを呼びます。

```mermaid
flowchart TB
    commands["commands<br/>cmd_home、cmd_list、cmd_start、cmd_comment、cmd_send_back、cmd_new、cmd_done、cmd_merge、cmd_share、cmd_watch、<br/>cmd_show、cmd_log、cmd_view、cmd_open、cmd_events、cmd_stats、cmd_update、cmd_feedback"]
    mergeq["merge queue<br/>merge_config、read_queue、read_merge_state、change_merge_state、change_queue、merge_queue、merge_step、step_failed、hand_back、merge_update、merge_ci、<br/>ci_failed、no_runner_check、ci_no_runner、merge_rerun、<br/>local_ci、local_ci_start、local_ci_result、cmd_local_ci、<br/>watch_conflict、launch_fix、cmd_fix、fix_conflicts、close_merged、<br/>merged_by_queue、finish_merges、new_watch、revert_watch、watch_step、ci_verdict、new_failures、no_runner_run、base_no_runner、<br/>revert_merge、push_revert、base_green"]
    sharing["sharing<br/>share_config、share_body、share_column、TeamGitHub(つなぎ手)、to_team、add_closes、share_pr"]
    sync["sync<br/>sync: 片付け、止まった実行、マージ、開始、アーカイブ<br/>delete_merged_branch、repo_setting_lines"]
    readiness["着手前チェック<br/>cmd_check、readiness_check、goldfish、at_once、ReadinessResult、readiness_gate、<br/>set_readiness、latest_readiness、goal_hash"]
    change["team changes<br/>cmd_change、Change、change_config、read_change、change_find、change_start、change_hold、change_gate、<br/>change_watch、change_checks、change_deliver、partner_body、change_guard"]
    runone["one run<br/>cmd_run、run_task、run_worker、review_loop、run_review、review_scope、light_scope、review_by、combine_reviews、<br/>run_replan、finish、stage_all、set_review、upsert_pr"]
    start["starting a run<br/>launch、start_run、ensure_clone、ensure_worktree、copy_env_files、write_rules、goal_budget、run_setup、check_balance、signed_in、human_comments、build_prompt、<br/>run_agent_process、Watchdog、as_agent、git_shared、git_config、shared_read、shared_write、Steps、agent_usage、over_budget"]
    display["displays(表示役)<br/>Display、HerdrDisplay、RexDisplay、display_for、close_display、run_place、run_env、<br/>remember_where_asked、read_asked、herdr_json、task_workspace"]
    runstate["run state<br/>load_run、save_run、write_atomic、alive、check_slow、record_run、<br/>resumable、relaunch、stop_left、stop_left_agent、settle_dead_run、<br/>usage_limit、limit_stop、limit_resumed、limit_relaunch、agent_limits"]
    boardl["board<br/>gh、graphql、board、tasks、fetch_items、shared_items、set_status、<br/>set_text、noted_move、left_moves、tell_left_moves、<br/>move_to_top、archive_overflow、tell、emit、notify、comment、issue"]
    config["config<br/>config、board_config、comments_from、parallel、agent_command、check_ready、fallback_agents、ready_agent、tell_fallback、sandbox_mode、check_sandbox"]
    output["output(TOON)<br/>out、table、fail、q"]
    updates["updates<br/>UpdateCheck、cmd_update"]
    triggers["triggers<br/>check_triggers、trigger_config、parse_schedule、due_period、*_occurrences"]

    commands --> sync
    commands --> runone
    commands --> readiness
    sync --> readiness
    readiness --> start
    readiness --> boardl
    commands --> boardl
    commands --> updates
    commands --> triggers
    triggers --> boardl
    commands --> sharing
    commands --> mergeq
    commands --> change
    sync --> change
    runone --> change
    change --> start
    change --> boardl
    change --> runstate
    sync --> mergeq
    mergeq --> start
    mergeq --> boardl
    mergeq --> runstate
    sharing --> boardl
    sync --> start
    sync --> boardl
    sync --> runstate
    runone --> start
    runone --> boardl
    runone --> runstate
    runone --> display
    start --> display
    sync --> display
    commands --> display
    start --> runstate
    start --> boardl
    boardl --> runstate
    boardl --> config
    runstate --> config
    config --> output
```

### クラス

```mermaid
classDiagram
    class StatusLifecycle {
        all: 7 列
        optional: wait for merge
        startable_by_human
        sendable_back: In review、wait for merge、Blocked
        watched_for_merge
        needs_user
        to_decide: In review、Blocked
        transitions: task-hub が動かす (from, to)
        expected(before, after)
        missing_required_options(options)
        needs_merge_watch(t)
    }
    class AgentReport {
        blocked
        report
        review
        auto_review
        pr_body(t)
        issue_comment(pr, resumed)
        節は report_parts、without_strays で分ける
    }
    class ReviewResult {
        verdict: pass / needs changes / blocked
        fix: Please fix(blocking)
        minor: Known issues
        mode: agent / goldfish
        attempt: その実行の何回目のレビューか
        scope: full / delta / light(review_scope、light_scope)
        scope_note: Scope の行
        field_verdict: Review 欄の値
        review_line(): 機械が読む 1 行
        passed
        needs_changes
        findings
        repeated(sent)
        issue_section()
        blocked_line(stop)
        suggested_instructions(stop, sent)
    }
    class UpdateCheck {
        別スレッドで origin の v* タグを確かめる
        newer()
    }
    class Display {
        表示役の形。DISPLAYS に並べる
        name: runs と asked の display
        here(): 今いる場所の記録、なければ None
        scrub: 実行とエージェントに渡さない環境変数の名前
        available(t, asked): 今タブを開けるか
        open(t, asked, cwd, cmd): 開いて id を t に入れ、実行を始める関数を返す
        close(t, asked): そのタスクのものなら閉じる
        stays_in_review: In review でもタブを残すか
        told(t, asked, e): この出来事を表示役が自分で通知したか
        where(t): 場所を表す文
    }
    class HerdrDisplay {
        タブの中で実行を動かす
        start(t, pane, cmd): ランチャーを打ち込み、始まったか確かめる
    }
    class RexDisplay {
        ログを追うタブだけを開く。実行はバックグラウンド
        rex(program, server, ...): rex の呼び出しは全部ここを通る
        session(asked): 記録のセッションが今あるか
        warn(t, why): タブを開けないわけを 1 行
        told(t, asked, e): Blocked か In review で、アプリがつながり、Rex がその状態を受け取ったか
    }
    AgentReport ..> ReviewResult : auto_review に入る
    Display <|-- HerdrDisplay
    Display <|-- RexDisplay
```

実行の流れ(`start_run`、`run_task`、`cleanup`、`sync`)は表示役の名前を持ちません。`display_for` と `close_display` が選んだ
`Display` の関数を呼びます。`Display.open` が関数を返すのは、`start_run` が記録(`save_run`)と In progress を先に書いてから
実行を始めるためです。`None` を返す表示役(Rex)では、実行はバックグラウンドで動きます。

- `remember_where_asked` は `DISPLAYS` の順(herdr、Rex)に `here` を聞き、最初の答えを記録します。Rex のタブの中で herdr を
  使っているときは、見ている画面の herdr になります
- `display_for` は記録の表示役を選びます。記録がなければ、`DISPLAYS` の順に `anywhere` を聞き、答えた場所を `found` を付けて
  記録します。答えがなければ herdr を試します。`found` の記録は、次の開始で探し直します。
  手で始めたとき(`remember_where_asked` の `keep`)は、前のタブを閉じてから、始めた場所の記録に置き換えます
  - `anywhere` に答えるのは Rex だけです。つながっているアプリが開いているセッション、なければ `ls` の最初のセッションを返します
  - `rex` は `REX_BIN_DIR`、なければ Mac の Rex.app が置く場所(`REX_BIN`)で探します。`PATH` は見ません(同じ名前の別のツールがあるため)
  - `rex` がない、サーバーが動いていない、セッションがないときは、warning を出しません
- `RexDisplay` のタブの中身は `task _view <番号>`(`cmd_view`)です。GitHub は呼ばず、手元のファイルだけを 0.25 秒ごとに読みます
  - ログ(`Followed`)の最後の 200 行と、増えた行を出します。`without_controls` が、改行とタブのほかの制御文字と制御の並び
    (OSC、CSI など)を落とします。色も消えます
  - カードの状態を、変わるたびに 1 回、OSC 7501(Program Status Protocol)で出します(`program_status`)。状態は
    `events.jsonl` にある、この実行が始まってからの最後の Status の出来事で決まります(`view_status`)。`msg` は `#<番号>` で始まり、
    制御文字を含みません(base64 で送る)

    | カード | 状態 | `_view` |
    |---|---|---|
    | In progress | `working` | 続く |
    | Blocked | `blocked:kind=question`(`msg` は理由) | 続く(終わると、Rex が `blocked` の印を消すため) |
    | In review、wait for merge、Done | `done` | 実行のプロセスが終わったら終わる(`done` は残る) |
    | In progress のまま、実行のプロセスが消えた | `error`(次の同期が再開か Blocked にする) | 続く |
    | Ready、Backlog | `idle` | 続く |

  - `start_run` は、タブを開いた直後に実行の記録を保存します。`view_record` は、前の実行の記録しかないとき、新しい記録を 2 秒まで待ちます
- `RexDisplay.told` は、Rex のアプリが同じ通知を出すかを Rex に聞きます(`notify` が `told_in_display` で呼ぶ)。次の 2 つがそろったときだけ
  「出した」とみなし、`notify` はこのマシンの通知を省きます。3 秒で確かめられなければ省きません。ntfy はいつも送ります
  1. `client ls` に、つながっている macOS のアプリ(`kind` が `app`)がある
  2. `block call -b <タブ> program_status` に、その出来事より前ではない `blocked`(Blocked)か `done`(In review)がある

  Blocked と In review のほかの出来事では、Rex に聞かず、このマシンの通知を出します。Done では `_view` も `done` を出しますが、
  すぐあとにタブが閉じ、Rex が通知を取り消すためです
- Rex のタブは In review でも閉じません(`stays_in_review`)。タブを閉じると、Rex は `done` の印と、出した通知を取り消すためです
- `RexDisplay` は、`TASK_REX=0` のときと Windows では `rex` を 1 回も呼びません

タスクは dict で持ちます(クラスにしていません)。ボードの値(`tasks()` が作る)と、手元の実行の記録(`load_run`)を
`{**load_run(id), **ボードの値}` で重ねたものです。

| キー | 出どころ | 意味 |
|---|---|---|
| `id`、`title`、`url` | GitHub(Issue) | Issue の番号、タイトル、URL |
| `item` | GitHub(Project) | カードの id(`set_status` などで使う) |
| `status`、`repo`、`agent`、`base` | GitHub(欄) | Status、Target repo、Agent、Base branch |
| `updated`、`closed` | GitHub | カードを最後に変えた時刻、Issue が閉じているか |
| `blockers`、`waits_for` | GitHub + 計算 | Blocked by のリンク、まだ始められない理由 |
| `branch`、`worktree`、`pid`、`tab`、`workspace`、`log`、`pr`、`stage`、`started` | 手元(`runs/<id>.json`) | 実行の情報 |
| `display` | 手元(`runs/<id>.json`。`start_run` が書き、In review で herdr のタブを閉じるときに `task _run` が空に戻す) | `tab` と `workspace` がどの表示役の id か(`herdr` か `rex`)。Rex では `tab` が block の id、`workspace` がセッションの id。タブのないバックグラウンドなら空。空で `tab` か `workspace` があれば herdr(この欄がないころの記録) |
| `merges` | 手元(`runs/<id>.json`。`note_merge` が書く。実行をまたいで残る) | task-hub が base を PR のブランチにマージして作ったコミット(新しい 20 個)。キューは、これだけなら push してよい(`check_unseen`) |
| `merge_began` | 手元(`runs/<id>.json`。`begin_merge` が書き、終わったら空に戻す) | task-hub が base をマージしている間の `<HEAD> <base のコミット>`。途中で落ちたマージを、自分のものと見分ける(`undo_left_merge`) |
| `snap_left` | 手元(`runs/<id>.json`。`settle_dead_run` が書き、`launch` が空に戻す) | レビュー中に落ちた実行のカードを Blocked にしたときの worktree(`snap` と同じ形)。次の開始は、worktree がこのままのときだけ `snap` まで戻す |
| `agent_pid`、`agent_started`、`head`、`snap`、`review_attempt`、`interrupted`、`stopping` | 手元(`runs/<id>.json`。`task _run` が書き、`launch` が空に戻す) | 今のエージェントのプロセス(グループ)と開始時刻、エージェントを起動する前(レビューの段階ではその始め)の HEAD、reviewer か replanner の間の `snapshot`(`<tree> <HEAD>`)、レビューか差し戻しの何回目か(`0` から `[runner] review_retries` まで)、実行かエージェントが最後に止まった理由(`SIGHUP`、`SIGTERM`、`SIGINT`、`the agent was killed (SIGKILL)`、watchdog がエージェントを止めたときの `silent`、`the run process is gone`)。5 章 |
| `resumes`、`resumed`、`resume_stage`、`resumed_at` | 手元(`runs/<id>.json`。`relaunch` と `task _run` が書き、`launch` が空に戻す) | この実行を再開した回数(`MAX_RESUMES` まで)、再開した段階(空白で区切る)、次の `task _run` が続ける段階(読んだら空にする)、`relaunch` が起動し直した時刻。4.3 |
| `limit_until`、`limit_agent`、`limit_waits`、`resume_why` | 手元(`runs/<id>.json`。`limit_stop`、`limit_relaunch`、`relaunch`、`task _run` が書き、`launch` が空に戻す) | 利用の上限で止まった実行が段階から続ける時刻(エージェントの言った時刻の 2 分後。ISO の時刻とオフセット。続けたら空)、上限に当たったエージェント、この実行が上限を待った回数(`MAX_LIMIT_WAITS` の 3 まで)、数えない再開(`limit_relaunch` と、`relaunch(counted=False)`)が次の `task _run` に伝える再開のわけ(読んだら空にする)。空なら数えた再開。4.3 の「利用の上限」 |
| `undelivered`、`drafts` | 手元(`runs/<id>.json`。`set_aside_report` が書き、`launch` と `cmd_fix` が空に戻す) | `share/reports/` によけた、Issue に出ていないレポートのファイル名(空白で区切る)。`undelivered` は前の実行のもの、`drafts` はこの実行のエージェントが書き直す前のもの。Issue のコメントが置き場所を書く(`undelivered_line`。`drafts` は、コメントにレポートがないときだけ) |
| `cleanup` | 手元(`runs/<id>.json`。`cleanup` が書き、`launch` が空に戻す) | 片付けが worktree とブランチを残したわけ(`unsaved_work`)か、消し始めた印の `removing`。どちらでもなければ空 |
| `withheld` | 手元(`runs/<id>.json`。`launch` が毎回書き直す) | エージェントに渡さなかったコメント。`{"名前": ["リンク", ...]}`(消えたアカウントの名前は空)、なければ空。レポートのコメントに `withheld_line` が名前とリンクを出す |
| `session`、`session_role` | 手元(`runs/<id>.json`。`task _run` が実装エージェントの起動の前に書き、`launch` が空に戻す) | その起動の `{session}`(UUID)と段階(`agent`、`retry`)。再開は同じ段階なら同じ値をコマンドに渡す。4.3 |
| `link` | 手元(`runs/<id>.json`。`launch` が `issue()` のつなぎ先のコメントから)。`task done` は自分で読む `issue()` から | チームの Issue(`org/app#12`)。`finish` が PR の本文に `Closes` を足す。`set_status`、`comment`、`sync` のマージの処理が `to_team` でチームに写す。つないでいなければ空 |
| `link_project` | `link` と同じコメントの `Project: owner/number` | 共有時に選んだ Project。実行の記録にも保存し、後の設定変更で共有先を変えない |
| `running` | 計算(`alive`) | 実行のプロセスが生きているか |

## 2. プロセス

```mermaid
flowchart LR
    subgraph long["常駐"]
        watch["task watch<br/>1 分ごとに sync"]
    end
    subgraph short["その場で終わる"]
        cmds["task、task start、task new、<br/>task done、task list ..."]
    end
    subgraph perTask["タスクごと(最大 [runner] parallel、既定 5)"]
        run1["task _run 12<br/>herdr のタブ、またはバックグラウンド<br/>(Rex で頼んだなら、ログを追うタブも)"]
        run2["task _run 13"]
    end
    subgraph children["_run の子"]
        a1["エージェントの CLI<br/>worker、reviewer、replanner を順に、<br/>それぞれ自分のプロセスグループで"]
    end
    watch -- "launch" --> run1
    cmds -- "launch(task、task start)" --> run2
    run1 --> a1
```

- `launch` は実行の記録を書いてから In progress にし、`task _run` を起動します。表示役(`display_for`)が
  herdr ならそのタブで、Rex ならバックグラウンドで動かしてログを追うタブを開きます。どちらも使えなければ、ログ付きの
  バックグラウンドプロセスだけです
- Rex のタブは表示だけです。タブを閉じても、`task _view` を Ctrl-C で止めても、Rex のサーバーを止めても、実行は続きます。
  `start_logged` の実行は自分のセッションで動き、Rex の子ではないためです
- `sync` はカードごとに `launch_lock`(`runs/<id>.lock` のロック)を取ってから `launch` を呼びます。取れないとき、
  または取ったあとで実行が生きている(`alive`)ときは、別の task-hub(`task watch` と `task start` など)が始めたので
  `skipped:` と出して何もしません。2 つ目の開始が 1 つ目のタブを閉じて、1 つ目が「could not start」になるのを防ぎます(#43)
- herdr のタブでは、ペインに `sh <ランチャー>`(`share/run/<id>.sh`)を打ち込みます。ランチャーは最初に自分を消し、
  消せなければ(もうなければ)終わります。`launch` はランチャーが消えたら始まったとみなします。画面の文字は見ません
  (出力が流れたり描き直されたりすると、最初の行が画面から消えるため)。8 秒たっても消えなければ Enter を送ってもう 8 秒待ち、
  それでも残っていれば自分で消して開始の失敗にします。先に消した方が決まるので、あきらめたあとに実行が遅れて始まることはありません。
  ランチャーがすでに消えていたら(直前に始まった)、失敗にしません
- `task _run` は、始めに自分の pid を記録します(`claim_run`)。`launch_lock` を待って取り、記録を読み直し、pid が空のときだけ
  書いて進みます。空でなければ、別の実行がもう始まっています。記録がなければ、片付けられています。どちらでも
  `== task <番号>: another run of it has started; this one ends` のように 1 行出して、何にも触らずに終わります
  - `_run` が pid を書く前にマシンが 2 分より長く眠ると、起きた同期が、実行が消えたと見て再開するためです(2 つ目の実行)
  - `task _fix` も同じです。ただし pid は `launch_fix` が先に書いているので、自分か親(Windows の venv は親が起動役)の pid なら進みます。
    段階が `conflict-fix` でなければ進みません
- 同期は `alive` でプロセスを確かめ、消えていてカードが In progress なら、
  `resumable` が通れば 1 回だけ `relaunch` で再開し、通らなければ Blocked にします(4.1)。`relaunch` は残ったエージェントの
  グループを先に止め(`stop_left_agent`)、`launch` と同じ起動の部分(`start_run`)で `task _run <id>` を始めます。
  コマンドの形は同じなので、`alive` と task-rs はそのまま実行と見なします
- 1 つの worktree で 2 つのエージェントを動かさないため、落ちた実行のエージェントは次のときに止めます(`stop_left`。
  `stop_left_agent` と `stop_left_commands`)。止まらなければ、始めずに Blocked にします
  - 人かキューが始める前(`launch`、`launch_fix`、`merge_update`)、再開の前(`relaunch`)、片付けの前(`cleanup`)
  - 再開せずに Blocked にする前(`settle_dead_run`。replanner の途中で落ちた Blocked のカードも)
  - pid が別のプロセスのものになっていたら止めません。始まった時刻と、このマシンが起動した時刻(pid 1)で見分けます
- エージェントが利用の上限に当たったと言って終わったときは(4.3 の「利用の上限」)、`task _run` は段階を残して終わり、
  カードは Blocked になります。上限が戻る時刻を過ぎた最初の同期が、`limit_relaunch` で同じ段階から `task _run <id>` を始めます
- エージェントだけが外から kill されたとき(POSIX で終了コードが負、task-hub が止めたのではない)と、watchdog がエージェントを
  止めたとき(下)は、同じ `task _run` がその場で 1 回だけ起動し直します(`run_worker`)。Windows は終了コードでシグナルを見分けられないので、その場では再開しません
- エージェントは自分のプロセスグループで動きます(`AGENT_GROUP`。POSIX は `start_new_session`、Windows は
  `CREATE_NEW_PROCESS_GROUP`)。ペインの Ctrl-C と、閉じたペインの SIGHUP は `task _run` にだけ届き、`task _run` がグループごと
  止めます(`stop_agent`: SIGTERM、`AGENT_STOP_SECONDS` の 10 秒待って SIGKILL。Windows は `taskkill /T /F`)。
  `[sandbox] mode = user` では、グループのうち専用ユーザーのプロセスへは `as_agent` の `kill` でも送ります。
  `task _run` は起動したエージェントの pid と開始時刻を `agent_pid`、`agent_started` に書き、終わったら空に戻します。
  書く前に `task _run` が落ちても、知らないエージェントは残りません。POSIX では、エージェントは門(`AGENT_GATE`)の後ろで
  始まります。門は小さな Python で、`task _run` が pid を書いて合図(stdin の 1 文字)を送ると、同じプロセスのままエージェントに
  替わります(`exec`)。合図の前に `task _run` が落ちると、stdin が閉じて門が終わります。`sh` を使わないのは、環境変数を変えるからです。
  Windows に門はありません。代わりに、止まった実行の pid を親に持ち、コマンドラインにそのタスクの番号があるプロセスを探します
  (`windows_children`)。
  エージェントには制御端末がありません(`/dev/tty` に問いかけるコマンドは失敗します。stdin は今までどおり空です)
- pi と Claude Code は、ツールのコマンド(長いテストなど)をさらに自分のプロセスグループで動かします(7 章)。エージェントの
  グループを止めても届かず、落ちたエージェントのコマンドが、再開したエージェントの横で最後まで動いていました。そこで
  `agent_process` はエージェントに `TASK_HUB_GROUPS`(`runs/<id>.groups`)と、`TASK_HUB_GROUP_SHELL` と
  `CLAUDE_CODE_SHELL_PREFIX`(どちらも `worker/group-shell`。後者は利用者が自分で決めていないときだけ)を渡します
  (`command_groups_env`)。pi は組み込みの `[agents] pi` の `-e pi/task-groups.ts` で、Claude Code は
  `CLAUDE_CODE_SHELL_PREFIX` で、コマンドを `group-shell` を通して動かします。`group-shell` はそのグループの番号と先頭の
  開始時刻をフォルダに置いてから、コマンドに置き換わります(`exec`。記録はコマンドが終わっても残る)。`agent_process` は
  エージェントを起動する前に毎回 `stop_left_commands` で、記録のうち先頭がまだ同じ開始時刻で生きているグループを止め
  (`ps -A` を 1 回。SIGTERM、`AGENT_STOP_SECONDS` 待って SIGKILL)、フォルダを消します。止まらなければエージェントを起動しません(`agent cannot run`)。
  K1(エージェントだけが落ちた)も、K2 と K3(`relaunch`)も、再開のエージェントを起動するこの 1 か所を通ります。
  `cleanup` も、worktree を消す前に同じように止めます。差し込み口のないエージェント(codex、kiro)、Windows、
  `[sandbox] mode = user`(組み込みの pi のコマンドから `-e` を外す)では何も記録せず、今までどおりです
  ([durable-runs-comparison.md](../durable-runs-comparison.md) の「A でツールのコマンドを止める」)
- Claude Code が 30 秒ごとに出す「道具がまだ動いている」の行(`is_heartbeat`)は、出力に数えません。道具が固まっていても出るためです。
- `agent_process` はエージェントの出力を別のスレッドで読み、`task _run` の側で watchdog(`Watchdog`)を動かします。
  出力が `SILENT_SECONDS`(45 分)なく、かつエージェントの子孫(ppid をたどった先と、グループに残ったもの。エージェント自身と、
  `[sandbox] mode = user` の `sudo` は除く)が前の確認から CPU を使っていない(`ps -o time` の値もプロセスの顔ぶれも同じ)ときだけ、
  その子孫に SIGTERM、`AGENT_STOP_SECONDS` 後に残っていれば SIGKILL を送ります(`signal_pids`)。`ps` は黙っている間だけ
  `SILENT_CHECK`(60 秒)ごとに動かします。出力が来たら数え直します。子孫を止めてから(止めるものがなければ `SILENT_SECONDS` から)
  さらに `SILENT_GRACE`(10 分)黙っていて、子孫も CPU を使っていなければ、`stop_agent` でグループを止め、`interrupted` に `silent` を書きます。
  そのあとは外から kill されたエージェントと同じく、`run_worker` がその場で 1 回だけ起動し直します(理由は `silent`)。
  再開のあとも止められてレポートがなければ、`finish` が「the watchdog stopped the agent」で Blocked にします。
  `ps` がない(Windows)か失敗したときは、子孫の CPU が分からないので、どちらの段も動きません。テストは `TASK_SILENT_SECONDS` と `TASK_SILENT_GRACE_SECONDS` で短くします
- `task _run` が SIGHUP か SIGTERM を受けたら(ペインを閉じた、シャットダウン、`kill`)、`interrupted` にシグナルの名前を
  書いて、その場で終わります。エージェントか `[setup]` のコマンドが動いていれば、先にそのグループを止めます(`Interrupted`)。ほかの間(git、
  GitHub)は待たずに終わり、動いている git は止めません。push もカードの移動もしないので、In progress のカードは
  そのままで、次の同期が 1 回だけ再開します(ペインを閉じたときも。design.md の決定事項 7)。終わったあと(In review でタブを閉じるとき)の SIGHUP は記録しません。
  シグナルを受けた中では `say` を使わず、「stopped by」の 1 行を `os.write` で stdout とログに直接書きます
  (シグナルが `print` の途中に届くと、同じバッファへの書き込みが「reentrant call」で失敗し、記録せずに終わるため)。
  Ctrl-C は今までどおり、途中までを push して Blocked にします。エージェントの外(`[setup]`、git)で受けた Ctrl-C は
  `interrupted` に `SIGINT` を書いて終わり、次の同期は再開せずに Blocked にします。`[setup]` のコマンドは自分のプロセスグループで
  動くので(`AGENT_GROUP`)、`run_setup` が先に `stop_agent` でグループごと止めます。worktree に準備だけが動き続けることはありません
- `task stop <id>`(`cmd_stop`)は、同じ SIGINT を `task _run` に送ります。1 回目でエージェントか `[setup]` を止め始めると、実行が
  `runs/<id>.json` の `stopping` に `yes` を書きます。2 回目の `task stop` はそれを読んで何も送らず、push を途中で切りません。
  次のエージェント(replanner など)か競合の解消(`launch_fix`)が始まると `stopping` は空に戻り、また止められます。`cmd_run` と `cmd_fix` は、始めに SIGINT の
  受け方を既定に戻します。ジョブ制御のないシェルの `task watch &` から始まると、SIGINT を無視する設定を受け継ぐためです
- herdr のタブで動かすときは、ランチャーが `HOME`、`PATH`、`TASK_*`、`GIT_AUTHOR_*`、`GIT_COMMITTER_*`、`[runner] pass_env` だけを
  渡します。ペインがもともと持つ環境変数(herdr のサーバーのもの)に足し、`scrub` の名前だけを `unset` で消します
- 実行(`start_logged`、herdr のランチャー)とエージェント(`agent_process`)の環境からは、全部の表示役の `scrub` の名前
  (`REX_BLOCK`、`REX_SESSION`、`OSC7577_TOKEN`)を外します(`run_env`)。`[runner] pass_env` に書いても渡しません。残すと、
  エージェントが頼んだペインのプログラムとしてふるまえるためです

## 3. コマンド

| コマンド | 主な関数 | GitHub | 手元に書くもの |
|---|---|---|---|
| `task` | `sync(started_here=True)`、`cmd_home`、`decide_lines` | ボードを読む、開始、片付け | runs、events、asked |
| `task watch` | `archive_overflow`、ループで `sync`、`check_triggers`、`daily_digest`、`watch_mark` | 同上 + 開始時のアーカイブの確認 + トリガー(4.7 節) | 同上 + triggers、digest、watch.json |
| `task list [--max-age]` | `shared_items`、`tasks`、`listed`(`readiness_gate(read=False)`)、`decide_lines`、`list_lines`、`watch_lines` | キャッシュが古いときだけ読む | board-cache |
| `task check <id> [--no-write] [--ref]` | `get`、`issue`、`ensure_clone`、`readiness_check`(`goldfish`、`at_once`)、`ReadinessResult`、`comment`、`set_readiness`、`note_readiness`(4.10) | 読む、Issue にコメント、Pre-start check 欄(`Readiness` 欄があればそれ。どちらもなければ `project field-create`)。`--no-write` は読むだけ | worktrees(`<id>-check-<役>`。終われば消す)、logs(`<id>-check.log`)、checks、readiness、events |
| `task review <id> --no-write --ref <commit> [--base] [--mode] [--report-file] [--goal-file] [--instructions-file] [--sent-file] [--setup]` | `get`、`issue`、`ensure_clone`、`trial_setup`(`--setup`。`copy_env_files`、`setup_command`)、`review_by`(`build_review_prompt`、`review_result`、goldfish なら `combine_reviews`)、`snapshot`、`restore` | 読むだけ | worktrees(`<id>-review-trial`。終われば消す)、logs(`<id>-review-trial.log`)、review-trials |
| `task start <id>` | `get`、`set_status(Ready)`、`sync` | 読む、Status | runs、events |
| `task comment <id> ("text" \| --file \| -)` | `comment_text`(引数、`--file` か `-` の標準入力。UTF-8、BOM 付きの UTF-16。空と `<!-- task-hub` で始まる文は何も書かずにエラー)、`get`、`human_comment`(`DATA/human-comment-<id>-<pid>.md` から `gh issue comment --body-file`) | 読む、Issue にコメント(人として。印なし) | なし |
| `task send-back <id> ("text" \| --file \| - \| --choice <n> ["note"])` | `comment_text`、`get`(`StatusLifecycle.sendable_back` でなければ、または実行が生きていれば、何も書かずにエラー。`--choice` は Blocked で、`asked` が選択肢のある質問を返し、番号がその範囲にあるときだけ。答えは `answer_text`)、`parallel`、`human_comment`、キューにあれば `queue_drop`、`set_status(Ready)`、`sync(started_here=True)`(4.11) | 読む、Issue にコメント、Status、開始 | merge-queue(キューにあったとき)、runs、events |
| `task new` | `cmd_new`、`create_task` | Issue、カード、欄、Blocked by | events、asked |
| `task intake` | `intake_config`、`intake_stream`(ntfy の購読)、`parse_intake`、`intake_message`、`create_task`。ボタンの文(`task-hub ` で始まる)は `action_message`(`action_token` で確かめ、`pr_view`、`queue_entry`、`enqueue` か `gh pr close` と `set_status(Blocked)`) | 文ごとに Issue、カード、欄(Backlog)。ボタンごとにボードを読む、`gh pr view`、Merge は `cmd_merge` と同じ、Reject は PR を閉じる、Issue のコメント、Status | intake、intake-actions、merge-queue、events |
| `task merge [<id>] [--cancel]` | `merge_config`、`get`、`enqueue`(`queue_entry`。PR がなければ `find_pr`)、`change_queue`、`approve_queued`(オートパイロットが入れた項目なら)、`set_status(wait for merge)`(列があるとき。Blocked からは列がなければ In review) | 読む、Status | merge-queue、events |
| `task change new\|find\|start\|show\|clean\|allow\|stop` | `cmd_change`(4.12) | 約束の Issue(作る、本文、印つきコメント)、カード、Blocked by、相手の PR へのコメント。`show` は読むだけ | logs、change-held、change-told。`start` と `clean` は `sync` も動かす |
| `task done <id>` | `cleanup`、`issue`、`set_status(Done)`、`delete_merged_branch`(In review、wait for merge、Blocked のカード)、`archive_overflow` | Issue を閉じる、Status、マージ済みの PR のブランチを消す、アーカイブ。つないだタスクはチームの Issue も閉じ、カードを Done に | runs を消す、events |
| `task share <id> --to` | `get`、`issue`、`share_config`、`TeamGitHub`、`share_pr` | 読む、チームの Project を読む、チームの Issue とコメントとカード、個人の Issue につなぎ先のコメント、開いている PR の本文 | なし(つなぎ先は GitHub のコメント) |
| `task show` | `get(max_age=LIST_MAX_AGE)`(開いているカードは `shared_items` から。なければ `tasks(include_done=True)` で全部を読む)、`issue`。`--json` は `show_json`(カード、本文、最新のレポートを印のまま、その `createdAt`、コメントの一覧を 1 つの JSON で。Kiro の拡張の判断の画面が読む)。`--json --files` は `issue_and_pr_diff`(`issue` と `pr_diff` を同時に)で、PR の大きさと変えたファイルを `pr_files` の欄に足す | 読むだけ。キャッシュが新しい開いているカードなら Issue だけ(`--files` なら PR も) | board-cache(古いときだけ) |
| `task log`、`task open` | `load_run`(手元の記録だけ) | なし | なし |
| `task _view <id>`(内部。Rex のタブの中身) | `cmd_view`: `view_record`、`Followed`(ログと `events.jsonl`)、`alive`(2 秒ごと)、`program_status`。Windows ではエラー | なし | なし |
| `task stop <id>` | `cmd_stop`: `load_run`、`alive`、`task _run`(か `_fix`)のプロセスだけに SIGINT。Windows では送らずにエラー | なし(カードを動かすのは、止められた実行か次の同期) | なし(`runs/<id>.json` を書くのは実行だけ) |
| `task events`、`task stats` | `events_named`、`cmd_stats`、`flaky_lines` | なし | なし |
| `task digest` | `digest_report`(`digest_groups`、`digest_item`、`run_totals`)、`board_url` | なし(ボードの URL は board-meta から) | なし |
| `task update` | `cmd_update`、`restart_watch`、`copy_kiro`、`kiro_extension`。かんたんセットアップで入れた clone は `update_by_installer`(新しい版のインストーラを動かし、拡張もそのインストーラが入れる。最新の版なら `kiro_extension` だけ) | なし(origin のタグを読む)。拡張が古い IDE があるときだけ `gh release download` | LIB を新しい版に、Kiro のフックとワークフローのコピー、IDE のボードの拡張 |
| `task _kiro-extension [--install-missing]` | `cmd_kiro_extension`、`kiro_extension_run`、`kiro_extension`(内部用。`--install-missing` は、かんたんセットアップの `kiro/install.sh` と `windows/install.ps1` の 9 の段階が付ける。`task update` は付けない) | 同上 | IDE のボードの拡張(この clone の版) |
| `task feedback` | `cmd_feedback`、`open_in_browser` | なし(ブラウザで Issue の画面を開くだけ) | なし |
| `task help [--all]`(`-h`、`--help` も同じ) | `main`。既定は `SHORT_HELP`(最初に覚える 5 つ)、`--all` は `COMMANDS` の `_` で始まらない全部 | なし | なし |
| `task _run <id>` | `cmd_run` | 3.3 の図 | runs、logs、metrics、events |
| `task _local-ci <key>` | `cmd_local_ci`、`local_ci_stop`、`local_ci_read`、`local_ci_clean`(`local_ci_start` が起動) | なし | local-ci、logs |
| `task _fix <id> <base>` | `cmd_fix`、`fix_conflicts`、`build_fix_prompt`(`launch_fix` が起動) | `issue`(Goal)、git push、Issue にコメント、Blocked のときだけ Status | runs、logs、events |

新しいコマンドは `COMMANDS` の表に `名前: (関数, 位置引数, フラグ, 使い方)` を 1 行足し、`cmd_<名前>(a)` を書きます。
`task help --all` には自動で出ます。`task help` の 5 つ(`SHORT_HELP`)には足しません。
引数の解析、`--help`、エラーの形(`error:` と `help:` を stdout)は `main` が共通で行います。
知らないコマンドのエラーの `unknown command` と `commands: ` は変えません。`windows/install.ps1` と `windows/doctor.ps1` が、
古い版の task-hub をこの文で見分けるためです。

## 4. 主な流れ

### 4.1 同期(`sync`、`task watch` の 1 回)

```mermaid
sequenceDiagram
    autonumber
    participant S as sync
    participant B as tasks()
    participant GH as GitHub
    participant L as 手元の状態
    S->>L: left_moves: 出来事を書く前に止まった移動(moves/)
    S->>B: 開いているカード
    B->>GH: ITEMS_QUERY(-status:Done)
    B->>L: board-cache に書く
    S->>L: tell_left_moves: 本当に動いていた移動の出来事を書く(通知も)
    loop runs/*.json のうち、開いた列にないカード
        S->>GH: Done を含めて 1 回だけ読む
        S->>L: Done の出来事(GitHub が動かした分)
        S->>GH: delete_merged_branch(同じ Done の出来事を書いたときだけ)
        S->>L: cleanup: タブ、worktree、手元のブランチ、記録
    end
    loop 開いているカード
        alt limit_until があり、プロセスが消えて、[runner] limit_resume が on
            S->>S: 時刻を過ぎ、枠が空いていれば limit_resumed(launch_lock、resumable(数えない))
            S->>L: resume_stage、resume_why、resumed の出来事
            S->>GH: limit_relaunch(start_run。Blocked から In progress へ)
            Note over S,GH: 時刻の前で In progress なら(止まったときに GitHub に届かなかった)、コメントと Blocked
        else In progress で、プロセスが消えて、resumable
            S->>L: launch_lock、stop_left_agent、resumes、resume_stage、resumed の出来事
            S->>S: relaunch(start_run。カードは In progress のまま、GitHub は 0)
        else In progress で、プロセスが消えて、resumable でない
            S->>GH: コメント、Blocked(理由に、再開しなかったわけ)
        else In progress で、生きている
            S->>L: check_slow(長引いたら slow。2 倍になるたびにもう一度)
        else In review、wait for merge
            S->>GH: PR がマージ済みか(REST)
            S->>GH: tell_waiting(In review の PR が緑でない間だけ、5 分ごとに gh pr checks。reminder、checks failed)
            S->>GH: Issue を閉じる、Done、delete_merged_branch
        end
    end
    S->>GH: repo_setting_lines(In review、wait for merge のカードと [autopilot] のリポジトリ。1 日 1 回)
    opt Contract: の行を持つカードがある
        S->>GH: change_watch(4.12): 約束を読み、止める、催促する、上限を知らせる
    end
    opt [autopilot] repos
        S->>S: autopilot_merge(4.9)
    end
    opt [merge] queue = on
        S->>S: merge_queue(4.8)
    end
    opt 何かが Done になった
        S->>GH: archive_overflow
    end
    opt [runner] pre_start_check が off でない
        S->>GH: readiness_gate(4.10): Goal かカードが変わった Ready のカードだけ Issue を読む
    end
    opt Contract: の行を持つカードがある
        S->>GH: change_gate(4.12): まだ始めてはいけないカードの理由を waits_for に足す
    end
    opt [autopilot] repos
        S->>GH: autopilot_ready(4.9): Backlog を Ready に
    end
    S->>S: Ready で待ち先がないものを番号順に、枠([runner] parallel)の数だけ。<br/>上限の間のエージェントのカードは waits_for に入るので始めない
    S->>S: launch
    S->>S: review_default_notice: reviewer を省略した設定で初めて始めたときだけ、note: の 1 行(state/update.json)
```

### 4.2 開始(`launch`)

```mermaid
sequenceDiagram
    autonumber
    participant L as launch
    participant G as git
    participant GH as GitHub
    participant H as 表示役(herdr、Rex)
    L->>L: check_sandbox([sandbox])、ready_agent(カードのエージェントの check_ready。失敗したら [runner] fallback を順に。<br/>t["agent"] を通ったものにする)、reviewer と replanner の check_ready
    L->>G: ensure_clone、ensure_worktree(task/<id>。残った snap があり、人が触っていなければ戻す)
    L->>L: copy_env_files([env])
    L->>GH: issue(本文、ラベル、前回のレポート)
    L->>L: write_rules(Goal の Rules → .claude/settings.local.json)
    L->>L: goal_budget(Goal の Budget → budget、paid_api。paid api の [balance] がなければ開始の失敗)
    L->>GH: human_comments(再実行のときだけ。REST。コメントがあれば signed_in で本人の名前も読み、<br/>本人と [comments] from の人の分だけを渡す。残りは t["withheld"] へ)
    L->>L: build_prompt → prompts/<id>.md、prompts/<id>-comments.md
    L->>GH: tell_fallback(代わりで始めたときだけ。Issue に AGENT_MARK のコメント、出来事 agent fallback)
    Note over L,H: ここから start_run(relaunch も同じ)
    L->>H: close_display(前の実行のタブを閉じる)
    L->>H: display_for、open(タブを開く。herdr は task_workspace で場所を選ぶ。<br/>Rex は記録のセッションに task _view の窓を開く。開けなければ warning を 1 行)
    L->>L: save_run(display、tab、workspace。記録を先に)
    L->>GH: set_status(In progress)
    alt herdr
        L->>H: open が返した関数で task _run を起動して、始まったことを確かめる
    else Rex、または表示役なし
        L->>L: start_logged で task _run をバックグラウンドで起動
    end
```

### 4.3 1 回の実行(`cmd_run`)

```mermaid
flowchart TB
    start{"resume_stage?"} -- "なし、preparing、setup" --> setup
    start -- "agent" --> agent
    start -- "review(snap で戻してから)" --> rv
    start -- "retry(prompts/&lt;id&gt;-retry.md)" --> retry
    start -- "finishing(prompts/&lt;id&gt;-finish.json)" --> finish
    setup{"[setup] あり?"} -- "失敗" --> blockedS["Blocked<br/>(エージェントは動かない)"]
    setup -- "成功、またはなし" --> balance{"Goal の paid api?<br/>check_balance"}
    balance -- "足りない、失敗、60 秒で終わらない" --> blockedS
    balance -- "足りる、またはなし" --> agent["agent<br/>run_worker"]
    agent -- "外から kill された、watchdog が止めた(1 回だけ)" --> agent
    agent --> report{"レポートあり、<br/>Blocked でない?"}
    report -- "いいえ" --> finish
    report -- "はい" --> review{"reviewer あり?"}
    review -- "なし" --> finish
    review -- "あり" --> rv["run_review → review_scope<br/>full: review_by。snapshot(snap に記録)→ reviewer → restore<br/>goldfish: 視点ごとに順にこれを繰り返し(その間レポートを外す)、combine_reviews<br/>delta(差し戻しの後、変更が線の内): build_re_review_prompt で 1 体(レポートを外す)<br/>light(full のうち PR が文書だけ。light_scope、is_doc): build_light_review_prompt で 1 体(レポートを外す)"]
    rv -- "pass、minor(Known issues)だけ" --> finish
    rv -- "needs changes で review_stop が空" --> retry["retry<br/>差し戻しつきで run_worker<br/>変えた行数を数える"]
    retry -- "外から kill された、watchdog が止めた(1 回だけ)" --> retry
    retry --> rv
    rv -- "review_stop(また出た指摘、変更なし、収束しない、差し戻しのあとの blocking が少ない、回数)<br/>Suggested instructions を足す、blocked" --> finish
    finish["finish<br/>add -A、commit、push、upsert_pr、comment、set_review、set_status"]
    finish -- "In review" --> close["herdr のタブを閉じる<br/>(Rex のタブは Done まで残す)"]
    finish -- "エージェント自身の Blocked" --> replan["run_replan<br/>仕分けてコメント、replan の出来事"]
    finish -- "ほかの Blocked" --> stay["タブを残す"]
```

エージェントを起動し終えるたびに、`run_agent_process` が使用量を読み(`agent_usage`)、`over_budget` がその実行の
ここまでの合計を予算(Goal の `Budget`、なければ `metrics.jsonl` の同じエージェントの中央値の倍数、`BUDGET_*`)と比べます。
超えた測るものごとに 1 回だけ、出来事 `over budget` を出します(どれを出したかは `runs/<id>.json` の `over_budget`)。
実行は止めません。

再開(`resume_stage` が空でない、または、その場の再開)のエージェントには、元のプロンプト全体に「# Resumed」の節
(`worker/PROMPT.md` の 3 つ目の部分と `It stopped during: <段階> (<理由>)`)を足して渡します(`resume_prompt`)。
コマンドは `[resume] <名前>` があればそれ(空なら、なし)、なければ `[agents] <名前>` が組み込みのままの `pi` と `claude` は
`DEFAULT_RESUME`、どれでもなければ `[agents] <名前>`(新しいセッション)です(`resume_command`)。`{session}` は
`agent_command` が起動ごとの UUID に置き換えます。実装エージェントの起動(`run_worker`)は、新しい値を `session` と
`session_role` に残してから起動し(`start_session`)、再開(`run_resumed_worker`)は `session_role` が同じ段階なら
`session` を渡します(なければ新しい値)。reviewer、replanner、conflict fixer は毎回新しい値です。`[resume]` のコマンドが
手順(`· ` の行)を 1 つも出さず、レポートもなく 0 以外で終わったら、同じ再開の中で 1 回だけ `[agents]` のコマンドで、
新しい `{session}` で起動し直します(claude の `--session-id` は使われている ID を断る)。再開の回数は実行全体で `MAX_RESUMES`(1)回です。

| `resume_stage` | 続け方 |
|---|---|
| `preparing`、`setup` | 最初から(`[setup]` は何度動かしても同じ結果になる約束。プロンプトは作り直さない) |
| `agent` | エージェントを再開のコマンドで起動。そのあとは今までどおり review、finish |
| `review` | `snap` で worktree を戻し(`undo_helper`。戻した分は `kept/task/<id>-...` のブランチに残す。空なら reviewer はまだ始まっていないので、何も戻さない)、`prompts/<id>-report.md` があればレポートを worktree に戻して(`unhide_report`)、reviewer を新しく起動。`review_attempt` が n なら n 回の差し戻しのあとのレビュー(差し戻しは増えない)。それまでの指摘と変更の行数は `prompts/<id>-review.json` から読む |
| `retry` | 差し戻しのプロンプト(`prompts/<id>-retry.md`)で、エージェントを再開のコマンドで起動。`review_attempt` はその差し戻しの番号。そのあと次のレビュー |
| `finishing` | `prompts/<id>-finish.json`(`review_loop` の結果とエージェントの終了コード)で `finish` をもう一度。commit、push、PR は同じ結果になる。Issue の最後のレポートが「Resumed once」の行のほかは同じ本文なら、コメントを書かない |

再開のエージェントのプロンプトの終わりには、エージェント自身の作業メモ(worktree の `.task-notes.md`、`NOTES_FILE`)の中身が
「# Your notes from before」として入ります(`read_notes`、`notes_section`)。`worker/PROMPT.md` が、方針を決めたとき、まとまった
変更を終えたとき、長いテストの前に、全体を書き直すよう頼みます。メモは `git info/exclude`(`NEVER_COMMIT`)に入り、コミットも
PR も Issue も通知も通りません。exclude は worktree を用意するときのほか、`run_task` の始めにも確かめ、足りない名前だけを
足します(`ensure_internal_excludes`)。再開は worktree を用意し直さないので、前の版が始めた実行では名前が足りないことが
あるためです。レポートと同じ `agent_file`(`[sandbox] mode = user` ではエージェントのユーザーとして読む)で
読み、制御文字を落とし、`NOTES_LIMIT`(6000 文字)で切ります(切ったら `(cut at 6000 characters)`)。ない、空、読めないときは
節を足さず、再開は今までどおり進みます。`runs/<id>.json` の項目と `MAX_RESUMES` は変わりません。
- reviewer には見せません。`run_review` の `launch` が起動の前に `hide_notes` で `prompts/<id>-notes.md` へバイトのまま移し、
  終わったら(`finally`)`unhide_notes` で戻します。レビューの途中で実行が止まっても、次の `task _run` が最初に戻します。
- reviewer と replanner が終わると、`release_snapshot` が worktree を `snap` に戻します。人がその間に直したものと見分けが付かないので、
  何か変わっていれば、戻す前に `keep_worktree` で `kept/task/<id>-...` のブランチに残します。追跡しているファイルか commit が
  変わったときだけ `cleanup`(`kept`)を書き、新しいファイルだけのとき(多くはテストの残り)はログだけです。残せなければ
  何も戻さずに失敗し、`snap` も残します
- レポートがある実行が `finish` を終えたあと、`task _run` がメモを消します。レポートなしで終わった実行(2 回目に落ちた
  Blocked など)のメモは残り、人が始め直した実行の最初の起動(`run_worker` の `agent` の段階)が、同じ節で渡します。
  再開(`run_resumed_worker`)は、そのときのメモを読み直します。
- kiro の `--resume` は使いません。kiro-cli 3.14.0 の `--resume` は「そのフォルダーの最新の会話」で、同じ worktree で動く
  reviewer の会話が最新になりうるため、実装した AI の会話とは限りません(`--resume-id` なら指せますが、task-hub が kiro の
  会話の ID を知る手段がまだありません)。別のカードにするかは人が決めます。

再開した実行の Issue のレポート(`finish`、`report_comment`)には、`Resumed once at <段階>: <理由>.` の 1 行が入ります
(`resumed_line`)。`finishing` で止まったときに、レポートがもう Issue にあれば書き直さないので、その行は入りません
(出来事 `resumed` とログには残ります)。

その場の再開の前に、kill されたエージェントのグループに残ったもの(エージェントが始めたテストやサブエージェント)を
SIGKILL で止めます。止まらなければ再開しません。

#### macOS の Unicode の名前(`ensure_clone`、`stage_all`)

macOS のファイルシステム(APFS)は、同じ名前の NFC(濁点つきの 1 文字)と NFD(文字と濁点の 2 つ)を 1 つのファイルとして
扱います。ディスク上の名前は作ったときの形のままです。macOS の git は `git clone` のときに `core.precomposeunicode=true` を
設定し、ディスク上の名前を NFC として読みます。すると、リポジトリが NFD の名前で追跡しているファイルが、追跡していない
NFC の名前のファイルに見え、`git add -A` が同じ中身をもう 1 つの名前で足します。

- `ensure_clone` は、macOS で clone の `core.precomposeunicode` が `false` でなければ `false` にします。clone を作るたびではなく
  呼ぶたびに見るので、前からある clone も次の実行で直ります(`task update` での移行は要りません)。worktree は clone の設定を
  共有するので、エージェント自身の `git status` にも重複は見えません。書くのは `git_config` です(6 の「clone の設定のロック」)。
- worktree の `add -A` はすべて `stage_all` を通します。macOS では、足した後に、PR の分かれ目(`fork_point`。base との
  merge-base)になく足された非 ASCII の名前のうち、index にすでにある名前と NFC にすると同じになるものを index から外します
  (`update-index --force-remove`。名前はどちらも `-c core.precomposeunicode=false` で、index の形のまま読み書きする)。設定が `false` でも、エージェントが NFD の名前の
  ファイルを消して NFC の名前で作り直すと、ディスクの名前が NFC になって同じことが起きるためです。追跡している名前の
  ほうが同じファイルを指すので、中身の変更はそちらに入ります。HEAD でなく分かれ目と比べるのは、エージェントが自分で
  commit した重複は HEAD に入っているためです。index から外れるので、`finish` の commit で PR から消えます。続けて HEAD とも
  比べます。PR が新しく足したファイルを別の形で作り直したときは、分かれ目にはどちらの名前もないためです。外したときは、`finish` がログに
  `== left out <名前>: ...` を 1 行出します。止めて Blocked にはしません。人が直すのも同じ `rm --cached` になるためです。
- 外した名前は、ディスクには残っていて、git には追跡していないファイルに見えます。`restore`(reviewer などの後片付け)の
  `git clean` はそれを消すので、macOS では続けて `checkout-index -a -f` を実行し、追跡している名前で戻します。
- Linux と Windows では何もしません(設定も書かず、`stage_all` は `add -A` だけ)。NFC と NFD の名前は別のファイルなので、
  両方を足すのが正しいことがあります。

#### 利用の上限(`usage_limit`、`limit_stop`、`limit_relaunch`)

`agent_process` は、`task _run` の中のエージェント(実装、差し戻し、reviewer、goldfish の各視点、replanner)の出力のうち、
ツールの手順(`· ` の行)でない最後の `LIMIT_TAIL`(10)行を覚えます。起動が失敗で終わったとき(終了コードが 0 以外か、
Claude Code の結果が error で `== claude ended with` の行がある)だけ、その行から戻る時刻を読みます(`usage_limit`、
`limit_reset`)。うまく終わった起動では読みません(エージェントが作業の中で同じ文を引用することがあるため)。読む形は
Claude Code のものです。

| 形 | 例 |
|---|---|
| `LIMIT_TEXT` | `You've hit your session limit · resets 7:40am (Asia/Tokyo)`、`... · resets Nov 3, 9am (Asia/Tokyo)`、`Your limit will reset at 5pm (America/New_York)`、`resets 19:05 (UTC)` |
| `LIMIT_EPOCH` | `Claude AI usage limit reached\|1793142000`(古い Claude Code。UNIX 時刻) |

時刻だけのときは、言われた時刻から見て次のその時刻です(1 時間以内に過ぎたばかりなら今日の時刻のままにして、すぐに続けます)。
タイムゾーンは `zoneinfo` で読みます。読めないゾーン(Windows はゾーンのデータを持たない)、ない日付、`LIMIT_DAYS`(8 日)より先、
時刻のない文(`try again later`)は読めない形で、今までどおりの Blocked(`agent exited without a report` など)です。

読めたら `run_agent_process` が使用量を記録してから `UsageLimit` を投げ、`run_task` がそれを受けて `limit_stop` を呼びます。

1. `limit_until`(戻る時刻 + `LIMIT_MARGIN` の 120 秒)、`limit_agent`、`limit_waits` を記録に書き、段階(`agent`、`review`、
   `retry`)は残す。`state/limits/<エージェント>.json` にも時刻を書く(`note_limit`)
2. 出来事 `limit`(`agent`、`stage`、`until`、`reason` にエージェントの言った 1 行)
3. Issue にコメントし、カードを Blocked にする。理由は `usage limit of <エージェント>; task-hub resumes it at <時刻>`
   (このマシンのタイムゾーンの時刻)。replanner は動かさない。metrics の `blocked_by` は `limit`
4. `task _run` は段階を空にせずに終わる。GitHub に届かなかったら、カードは In progress のまま残り、同期がコメントと Blocked を書く

同期(4.1)は、`limit_until` のある Blocked(か In progress)のカードで実行が生きていなければ、時刻を過ぎて枠が空いているときに
`limit_resumed` を呼びます。`resumable(counted=False)` が通れば `limit_relaunch` が `resume_stage` と `resume_why` を書き、
`limit_until` を空にし、`start_run` でカードを In progress にして、出来事 `resumed` を出します。GitHub がしばらく
答えないだけの失敗(`GitHubAway`)なら、記録を元に戻して `github_errors` に出し、次の確認でもう一度始めます。続け方は表の段階のとおりで、
`agent` と `retry` は再開のコマンド(Claude Code なら `--resume` で同じ会話)に「# Resumed」の節と
`It stopped during: <段階> (it hit the usage limit of <エージェント>, which has reset)` を付けて渡します。上限の待ちは
`resumes`(`MAX_RESUMES`)に数えないので、そのあとで実行が落ちても 1 回は再開します。Issue のレポートには
`Waited for the usage limit of <エージェント> once.` の 1 行が入ります。`resumable` が通らないか起動に失敗したら、
`limit_until` と段階を空にし、`the usage limit of <エージェント> reset, but the run does not go on: <わけ>` をコメントして
Blocked のまま(出来事 Blocked を出し直す)にします。`MAX_LIMIT_WAITS`(3)回待った実行がまた上限に当たったら、
`usage limit of ... after waiting for it 3 times: not resumed` で人の Blocked です。

replanner が上限に当たったときは、カードはすでにエージェント自身の Blocked なので、仕分けを飛ばし(metrics の `replan` は
`limit`)、`note_limit` と出来事 `limit`(`stage` は `replanning`)だけを書きます。再開はしません。

上限の間(`agent_limits` の時刻まで)、`tasks()` は、そのエージェントの Ready のカード(Agent 欄、なければ `[runner] agent`)の
`waits_for` に `usage limit of <エージェント> (until <時刻>)` を足します。待ち先のあるカードと同じく始まりません。ほかの
エージェントのカードは始まります。`task` と `task list` は `limit: the usage limit of <エージェント> holds until <時刻>; ...` の
行を出し(`limit_lines`)、上限で待つ Blocked のカードの Status を `Blocked › usage limit, until <時刻>` と出します
(`shown_status`)。`[runner] limit_resume = off` では、上限の文を読まず、待たせず、再開もしません(足す前と同じ)。
on と off のほかの値は、同期の前に `fail` します。時刻はテストのために `TASK_NOW`(ISO の時刻)で動かせます(`clock`)。

`finish` の判定:

| 条件 | 結果 |
|---|---|
| レポートがない | Blocked(`agent exited without a report`) |
| reviewer の `needs changes` を `review_stop` が止めた(Suggested instructions つき)、または blocked | Blocked(review) |
| レポートに `## Blocked` | Blocked(エージェント自身)→ replanner |
| 変更なし、research ラベルなし | Blocked(`changed no files`) |
| それ以外 | In review(変更があれば PR、research ならレポートだけ) |

レポートの節の分け方:

- `AgentReport` は、`without_strays` で決まりにない `## ` を下げてから、`report_parts` で Blocked、Report、Please review に分けます。
  書いたコメントは、`digest`、`show_digest`、`build_prompt` が同じ `report_parts` で読み直します。コードの囲みは `fences` が見分けます
- `section` は、レビュー、replanner、Goldfish の判定のファイルを読む関数のままです(次の `## ` の行で終わる)
- `fit_report` は、Issue のコメント(`finish`、`report_comment`、`cmd_fix`)と PR の本文が `GITHUB_MAX`(65,536 文字)を超えるとき、
  `COMMENT_MAX`(60,000 文字)に収めます。
  長い節だけを切り、`keep_report` が全文を `share/reports/` に書いて、切った所とログにそのファイルを出します
- Issue に出ていないレポートを worktree から消す前には、`set_aside_report` が全文を `share/reports/` に移し、ログに置き場所を書きます。
  呼ぶのは、差し戻しの前(`review_loop`)、`review` と `finishing` のほかから始まる `task _run`、`cmd_fix` の最初、worktree を消す前
  (`cleanup`、Base branch を変えたときの `ensure_worktree`)です。Issue のコメントには
  `An earlier report is not on this Issue. The whole of it is in <ファイル> ...` の 1 行が入ります。差し戻しのあとに新しい
  レポートが書かれたら、この行は入りません。`cleanup` はコメントを書かず、ログだけに出します
- `cleanup` は、消す前に `unsaved_work` で、このマシンにしかない変更を探します。`uncommitted`(`git status`)と `unpushed`
  (worktree の HEAD と `task/<id>` から、`origin` にも clone のほかのブランチにもないコミット)です。squash でマージして
  ブランチも消えた PR のコミットは手元では見分けられないので、残ったときだけ GitHub に聞きます(`repos/<repo>/commits/<sha>`)。
  1 つでもあるか、確かめられなければ、タブ、worktree、ブランチ、記録をすべて残し、わけを記録の `cleanup` に書いて、わけが
  変わったときだけ出来事 `cleanup` を書きます。何もなければ `cleanup` に `removing` と書いてから消します。途中で消せなかった
  worktree は git が読めなくなるので、次の確認は `removing` を見て、調べずに続きを消します
- 開始も、このマシンにしかない変更を消しません
  - Base branch を変えて作り直すとき、`ensure_worktree` は同じ `unsaved_work` で調べます。何かあれば消さず、`could not start: ...`
    で Blocked にします。落ちた実行のエージェントが残した変更も同じです。捨てるかは人が決めます
  - worktree のフォルダがもうないとき、`git worktree add -B` は手元の `task/<id>` を GitHub のものに合わせます。その前に
    `keep_branch` が、手元にしかないコミットを `kept/task/<id>-<sha の 7 文字>` のブランチに残し、`cleanup`(`kept`)を書きます

### 4.4 ボードの読み取り(`task list`)

```mermaid
sequenceDiagram
    autonumber
    participant P as 窓の task list
    participant C as board-cache.json
    participant F as board-cache.fetching
    participant GH as GitHub
    P->>C: cached_items(max_age)
    alt 新しく、stale の印より後に読んだもの
        C-->>P: カード(GitHub を呼ばない)
    else 古い
        P->>F: O_EXCL で取る
        alt 取れた
            P->>GH: fetch_items(Project の id は board-meta.json)
            P->>C: 書く(読み始めが stale の印より後のときだけ)
            P->>F: 消す
        else ほかの窓が読んでいる
            P->>C: 最大 15 秒待って読み直す
        end
    end
    P->>P: 手元の情報(stage、waits_for、running)を毎回計算
```

`task show <番号>` も、カードをまずこの流れ(`max_age` は 90 秒)で探します。開いているカードにないとき(Done など)だけ、
Done を含む全部のカードを GitHub から読みます。`get` を使うほかのコマンドは、いつも GitHub から全部を読みます。

先頭の `decide today:` は `decide_lines` が作ります(`task` も同じ)。`events.jsonl` と、長い実行(`long_line`)ではそのログの終わりを
読むだけで、GitHub は呼びません。

- 出すのは `StatusLifecycle.to_decide`(In review、Blocked)のカードです。`needs_user` と `needs_you:` は変えていません
- 待ち時間は、カードのいちばん新しい Status の出来事(`newest_status_events`)が今の列と同じときだけ、その `time` から数えます。
  違えば不明とし、古い判定や理由も出さず、最後に並べます
- `next_step` は、`check_ready` のログイン切れと `check_balance` の残高不足の理由を、次の 1 手に変えます。mod と Kiro の拡張の
  `nextStep`(`panel.ts`、日本語)とは `next-step.cases.ts` の同じ表で確かめます
- 足した行は空白 1 つで始めます。空白 2 つで始まる行は、mod の `parseList` がカードとして読むためです
- mod と Kiro の拡張は、この行を読まず、同じ `events.jsonl` から `details` と `groups` で同じ順に並べます

### 4.5 チームに出す(`task share`)

```mermaid
sequenceDiagram
    autonumber
    participant S as cmd_share
    participant GH as 個人のボード
    participant C as TeamGitHub
    participant T as チームの GitHub
    S->>GH: get、issue(つなぎ先のコメントがあれば、それを出して終わり)
    S->>C: prepare(Status と欄を決める)
    C->>T: PROJECT_QUERY(列、欄、値がなければ何も作らずに fail)
    S->>C: create_issue(接頭辞 + タイトル、注意 + Goal)
    C->>T: gh issue create --assignee @me(書けなければ fail。何も変えていない)
    S->>GH: つなぎ先のコメント(<!-- task-hub link -->)
    loop task-hub のコメント(Report、replan)
        S->>C: comment
        C->>T: gh issue comment
    end
    S->>C: add_card
    C->>T: gh project item-add、item-edit(Status、既定の欄)
    S->>GH: share_pr: 開いている PR に Closes を足す(実行中なら案内だけ)
```

- Status は `<repo>.status.<列>`、`status.<列>`、チームの同じ名前の列、`SHARE_STATUS` の順で決めます
- つなぎ先のコメントは Issue を作った直後に書きます。そのあとの失敗でも、もう一度の `task share` は Issue を作りません
- つなぎ先は `viewerDidAuthor` が true のコメントだけから読みます。公開のコメントから別の Issue への書き込みを許しません
- 実行の中では GitHub を読み直しません。`launch` が `issue()` で読んだつなぎ先を `runs/<id>.json` の `link` に入れ、
  `finish` の `AgentReport.pr_body` がそれで `Closes` を足します。実行中に共有したタスクは、その実行の PR に足りないので、
  終わってからもう一度 `task share` を呼ぶと `add_closes` が足します
- つなぎ手(`TeamGitHub`)は共有先の種類ごとの部品で、`prepare`、`create_issue`、`comment`、`add_card`、`edit`、`move`、
  `close` を持ちます。Jira などは同じ形のつなぎ手を足します([designs/team-sync.md](designs/team-sync.md))

### 4.6 つないだタスクのその後(`to_team`)

つないだあとの変化は、`to_team(t, 何を, 変更)` がチームに写します。`t["link"]` が空なら何もしません。つなぎ先を知るために
GitHub を読むことはありません(実行の中は `launch` が読んで `runs/<id>.json` に入れた `link`、`task done` は自分で読む
`issue()` の `link`)。失敗は止めずに stderr に `warning: task <id>: could not copy <何を> to <org/app#12>: ...` を 1 行出します
(8 章)。

| いつ | 呼ぶところ | チームへ |
|---|---|---|
| 実行を始めるとき | `launch`(`issue()` を読んだ直後) | `edit`: タイトル(`[share]` の接頭辞 + 個人のタイトル)と本文(`share_body`: 注意 + 今の Goal)を上書き |
| Status を変えたとき | `set_status` の最後(出来事とカードの並べ替えのあと) | `move`: `TEAM_CARD_QUERY` でカード、列、今の列を読み、`share_column` の列と違うときだけ `gh project item-edit` |
| task-hub がコメントを書いたとき | `comment`(本文が `<!-- task-hub report -->` か `<!-- task-hub replan -->` で始まるときだけ) | `comment`: 同じ本文。人のコメントとつなぎ先のコメントは写さない |
| `task done` | `cmd_done` | `close`、そのあと `set_status(Done)` の `move` |
| マージを見つけた同期(GitHub が閉じなかった) | `sync` | `close`、そのあと `set_status(Done)` の `move` |
| GitHub がカードを Done にした | `sync`(片付けの前) | `move`(Done) |

- 列の決め方は `task share` と同じ `share_column` です(`<repo>.status.<列>`、`status.<列>`、チームの同じ名前の列、
  `SHARE_STATUS`)。`[share]` に書いた列がチームにないときは、写さずに warning を出します
- チームの Issue が複数の Project にあるときは、共有時に保存した Project のカードだけを動かします。古いコメントでは `[share]` の Project を使い、どちらにも指定がないときだけ最初のカードを使います。指定した Project のカードがなければ、ほかのカードは動かしません
- 実行中に共有したタスクは、その実行の `link` が空なので、その実行の間は写しません(PR の `Closes` と同じ)

### 4.7 トリガー(`check_triggers`)

`task watch` の 1 回の確認で、`sync` が返した開いているカードを渡して呼びます。`trigger_config` が `None`
(`[triggers]` がない、または何も書いていない)なら、GitHub にもファイルにも触りません。
`trigger_config` は `ci` と `issues` のリポジトリを、大文字と小文字を区別せずに 1 つにまとめます(最初の書き方を使う)。

1. `triggers.json` の `checked_at` から `TRIGGER_SECONDS`(既定 300、テストは `TASK_TRIGGER_SECONDS`)たっていなければ何もしない
2. `checked_at` を先に書く(失敗するリポジトリにも 5 分に 1 回しか聞かない)
3. 1 回のこと(occurrence)を集める。どれも `seen` にあるキーは除く
   - `ci_occurrences`: 同じタイトルの開いたカードがあれば何もしない。`default_branch`(1 日取っておく)の
     `gh run list` から、ワークフローごとに最後に終わった実行を取り、`CI_FAILED` のものを 1 枚にまとめる。キーは `ci:<repo>:<run id>`
   - `issue_occurrences`: `gh issue list --assignee @me`、`issue_label` があれば `--label` も。キーは `issue:<repo>#<番号>`
   - `recurring_occurrences`: `due_period` が今の周期を返したもの。キーは `every:<名前>:<周期>`。`drift_report` に
     書いた目標は research で、Goal は `drift_goal`(`worker/DRIFT.md` の `---` より下と `## Targets`、目標の文)。
     `worker/DRIFT.md` が読めなければ、その目標だけ `trigger_errors` に出して次の確認でまた試す
4. occurrence ごとに `create_task`(research なら先に `research_label`、`task new --research` と同じ `gh label create --force`)。キーがもう `seen` にあれば(同じ確認の前の occurrence が書いた)作らない。`created` で Issue の URL が分かった直後に `seen` に書く。`ready` なら Backlog のあと `set_status(Ready)`

GitHub の失敗はリポジトリごと、カードごとに `trigger_errors` に出し、ほかは続けます。`triggers.json` が書けなければ
何も作らずに `error:` を返します。

### 4.8 マージキュー(`merge_queue`、`[merge] queue = on` のときだけ)

`sync` は、カードごとの確認(マージの確認を含む)のあとで `merge_queue` を呼びます。wait for merge の列にあって
キューにないカードを、動かした順(`updated`)にキューの最後に足し(`queued`)、そのあとリポジトリごとに先頭の 1 つだけ
`merge_step` で 1 段進めます。1 つの段の GitHub か git の失敗は `github_errors` に出し、次の確認で同じ段をやり直します。
先頭が進まないと、そのリポジトリのキューが全部待ちます。そこで `step_failed` は、次の 2 つなら `merge_block` を呼び、
次の PR に進めます。

- 人にしか直せない(`NeedsPerson`)なら、すぐに。`merge_worktree` が、worktree が PR のブランチにない、コミットしていない変更がある、
  GitHub のブランチと両方が進んだ、のときに出します
- ほかの失敗は、毎回の確認で `ci_minutes` のあいだ続いたら。始まりと最後の時刻を項目の `error` に書き、1 回でも成功したら消します。
  確認の間が `ci_minutes` より空いていたら(マシンが眠っていた)、数え直します

```mermaid
stateDiagram-v2
    [*] --> update: task merge、wait for merge の列
    update --> ci: base をマージして push、またはもう追いついている
    update --> fixing: 競合(launch_fix、fixed = base の sha)
    fixing --> update: task _fix が終わった
    update --> Blocked: 同じ base でまた競合
    ci --> ci: チェック待ち(ci-wait はコミットごとに 1 回)
    ci --> ci: チェックが落ちた、このコミットでまだ走らせ直していない(gh run rerun --failed、rerun = sha、ci-rerun)
    ci --> ci: runner が付かずに cancel された(gh run rerun --failed、no_runner、no-runner。run ごとに 3 回まで)
    ci --> ci: runner が付かず、local_ci がある(task _local-ci を起動。通ればそのチェックを pass と読む)
    ci --> update: BEHIND、DIRTY、CONFLICTING、手元のテストを始めるときに base が進んでいた
    ci --> ci: UNSTABLE で、落ちたチェックも動いているチェックもない(GitHub が数えるのを待つ。ci_minutes まで)
    ci --> merged: CLEAN、HAS_HOOKS、checks = required なら UNSTABLE も(gh pr merge --merge --match-head-commit)
    update --> Blocked: worktree に人の変更がある、同じ失敗が ci_minutes 続いた(ci の段も同じ)
    update --> [*]: オートパイロットが入れた PR が、レビューしたものと違う(hand_back。In review に戻す。ci の段も同じ)
    ci --> Blocked: 走らせ直したコミットでまた落ちた、走らせ直せない、ci_minutes を過ぎた、ほかの mergeStateStatus
```

- 図の `fixing` はキューの `step` には書きません(`step` は `update` のまま)。`task _fix` が生きている間は、`tasks()` の
  `running` で待ちます
- キューに残す条件は、カードが `queue_column()`(列があれば wait for merge、なければ In review)にあることです。
  ほかの列に動いたカードは何もせずに外します。ただし、ボードを読んだ時刻(`tasks()` のカードの `fetched`)より
  あとに `queued` になった項目は、読んだボードが古いだけなので外さず、次の確認に回します
- `merge_block` は Issue に `<!-- task-hub merge -->` のコメントを書き、カードを Blocked(理由は `merge queue: ...`)に
  してから、最後にキューから外します(GitHub の失敗のときは残して、次に試し直す)
- マージしたら、`sync` のマージの確認と同じ `close_merged`(Issue を閉じる、Done、`delete_merged_branch`、`cleanup`)を
  呼びます。キューは、マージした PR の `headRefName` と `headRefOid` を `delete_merged_branch` に渡します
- チェックが 1 つも出ていないとき、`seen` の時刻から `CHECKS_GRACE`(2 分)は、まだ始まっていないだけと見て待ちます。
  数えるのは、キューがそのコミットを初めて見たときからです。コミットの時刻は使いません。前に作ったコミットを今 push すると、
  もう 2 分過ぎているように見えるためです。CI のないリポジトリでも、新しい先頭ごとに 2 分は待ちます
- マージの返事が届かない、または返事のすぐあとに止まることがあります。そこで `merge_ci` は、`gh pr merge` の前に、頼むコミットを
  項目の `merging` に書きます。断られたら空に戻し、`GitHubAway` なら残します
  - 次の確認の `finish_merges` が、`merging` のある項目の PR を読みます。そのコミットで `MERGED` なら、キューのマージとして
    終わらせます。カードが先に Done になっていても、キューが止まって(`paused`)いても同じなので、先頭を進める前に行います
  - 別のコミットで `MERGED` なら、人のマージです。今までどおりキューから外すだけです
  - 終わらせるのは、いつも `merged_by_queue` です。キューから外すのと、`watch` に足すのを 1 回で書き、そのあと `merged` を出して
    カードを閉じます。同じ PR の `watch` は 2 つ作りません

#### マージしたあとの GitHub のブランチ(`delete_merged_branch`)

カードを Done にするところから呼び、マージ済みの PR の `task/<id>` を GitHub から消します。GitHub の設定
「Automatically delete head branches」に頼らないためです。呼ぶのは `close_merged`(マージキュー、`sync` のマージの確認)、
`sync` の後片付け(GitHub が Done にしたカードに Done の出来事を書いたとき。1 実行に 1 回)、`task done`(In review、
wait for merge、Blocked のカードだけ)です。

1. PR を読みます。呼び出し元が持っていればそれを使い(キューの `pr_view`、マージの確認の REST)、なければ
   `merged_pull`(手元の記録の PR の REST、なければ `task/<id>` の最新の PR)。マージしていなければ何もしません
2. PR の head が `task/<id>` で、作業先のリポジトリのもの(フォークでない)か確かめます
3. `git/ref/heads/task/<id>` でブランチの先頭を読みます。404 ならもうない(GitHub の設定が消した)ので何もしません
4. 先頭が PR の head のコミットと違えば残します(マージのあとに足されたコミットを失わないため)。
   `pulls?base=task/<id>&state=open` に PR があっても残します(消すと GitHub がその PR を閉じるため)
5. `DELETE git/refs/heads/task/<id>` で消します

どこで失敗しても例外を出しません。マージと Done はそのままで、出来事 `branch`(`action` は `deleted`、`kept`、`failed`、
`reason` に何をしたか)を書きます。読んでから消すまでの間に push されたコミットは見分けられません(GitHub の ref の削除に
「このコミットのときだけ」の条件はない)。

`repo_setting_lines` は、`sync` の中で、In review と wait for merge のカードのリポジトリと `[autopilot] repos` の
リポジトリの `delete_branch_on_merge` を `gh api repos/<repo>` で読みます。リポジトリごとに 1 日 1 回
(`state/repo-settings.json`)で、`false` なら `settings: <repo> keeps merged branches ...` を 1 行返します。値がない
(GitHub は変えられる人にしか見せない)、読めないときは何も言わず、次の日にまた読みます
- `merge_ci` は `pr_view`(`mergeStateStatus`)を読んでから `pr_checks` を読みます。チェックが通った直後は、
  あとで読んだチェックは通っているのに、先に読んだ状態は `UNSTABLE` のままのことがあります(GitHub が数えるのが
  数秒遅れる)。そこで `checks = all` の `UNSTABLE` は、落ちたチェックがなければ(落ちていれば
  その前に Blocked)、`ci_minutes` まではチェック待ちと同じに待ちます(`ci_wait` で `ci-wait` をコミットごとに 1 回)。
  過ぎたら、今までどおり `GitHub does not allow the merge (UNSTABLE: ...)` で Blocked にします
- `ci_failed`(`merge_ci` でチェックが落ちたとき): キューの項目の `rerun.sha` が PR の先頭のコミット(`headRefOid`)と
  違えば、落ちたチェックの `link` から GitHub Actions の run id(`/actions/runs/<id>`)を取り、run ごとに
  `gh run rerun <id> --failed --repo <repo>` を呼びます。そのあと `rerun`(`sha` と落ちたチェックの `name`、`link`)と
  `since`(`ci_minutes` を数え直す)を書き、`ci-rerun`(`sha` つき)を出して `ci` の段のまま待ちます。`ci-rerun` を出す前に
  `failed_tests` が、落ちたチェックの `link` の job id(`/job/<id>`)ごとにジョブのログを読み、`test_names` が落ちたテストの
  名前を取り出して `tests` に入れます(20 件まで)。ログを読めない、名前がない、Actions のジョブでないときは `tests` なしで、
  走らせ直しはそのままです。`rerun.sha` が
  同じなら `merge_block` します(`failed twice`)。そのとき走らせ直したチェック(名前と run id が同じ。走らせ直しは同じ
  run id の新しい attempt)がまた落ちていれば、先に `rerun_result` が `ci-rerun-result`(`result: failed again`)を出します。
  同じ名前で別の run のチェックだけが落ちたときは、`failed twice` の Blocked は今までどおりで、結果は出しません。走らせ直したコミットのチェックが落ちずにすべて終わったら、
  `merge_ci` が `rerun_result` で `ci-rerun-result`(`result: passed`)を出します。どちらもキューの `rerun.result` に書いて
  1 回だけにします。ただし落ちたチェックの `link` がどれも `rerun.checks` にあるなら、GitHub が
  まだ前の結果を返しているだけなので、`ci_minutes` までは待ちます。`[merge] rerun = 0`、Actions でない `link` がある、
  `gh run rerun` が失敗した(`; rerun failed: ...`)ときは、すぐ `merge_block` します。落ちたチェックと同じ run に
  `pending` のチェックがあれば、走らせ直す前にそれを待ちます(動いている run は走らせ直せない。`ci_minutes` を過ぎたら
  `its checks did not finish`)。`checks = required` のときは、同じ run の必須でないジョブも見るため、このときだけ
  `pr_checks` を `--required` なしでもう 1 回読みます。走らせ直すのはコミットごとに 1 回だけです。
  新しいコミットでは `rerun.sha` が合わないので、また 1 回走らせ直します
- `no_runner_check`: `bucket` が `cancel` のチェックは、`link` の job id(check run の id と同じ)の annotation を 1 回読み、
  `not acquired by Runner` があれば「runner が付かなかった」とします。step と runner がないことだけでは、`concurrency` が
  待ち行列の中で止めたジョブと見分けられません。`ci_failed` はこれを落ちたチェックから除き、残りがなければ
  `ci_no_runner` に渡します(本当に落ちたチェックがあれば、そちらが先)。`ci_no_runner` は `rerun_waits`(同じ run の
  `pending` を待つ)、`merge_rerun`(`gh run rerun --failed`)のあと、`no_runner` と `since` を書いて `no-runner` を出します。
  run ごとに `NO_RUNNER_RERUNS`(3)回を過ぎたら `merge_block` します。`[merge] rerun` と `rerun.sha` は使わず、変えません
- `no_runner` はキューの項目と `watch` の項目が同じ形で持ちます(`no_runner_of`): `read`(聞いた答え。`got_no_runner` が
  同じものを 2 回聞かないため)、`rerun`(動かし直した結果。GitHub がまだ前の結果を返しているかの判定)、`runs`(run id ごとの回数)。
  キーは PR ではチェックの `link`、base では `<run id>/<attempt>` です。GitHub が答えないときは次の確認でやり直し、
  `ci_minutes` を過ぎたら見かけどおりの失敗とします
- `local_ci`(`merge_ci` から、`[merge] <repo>.local_ci` のあるリポジトリだけ): `pr_checks` を `workflow` の欄つきで読み、
  ワークフロー名と名前が `local_ci_check` と同じチェックだけを見ます(`macos` と `windows` のチェックはどちらも `test`)。
  そのチェックを `no_runner_check` が認めたら `local_ci_start` が始め、`passed` の間は `merge_ci` がそのチェックを `pass` に
  読み替えます。`mergeStateStatus` が `BLOCKED` なら読み替えません。`UNSTABLE` は、読み替えたときだけマージします。
  ここでの失敗は行の最後に出すだけで、GitHub の動かし直しは続きます
- `local_ci_start` は、`local_ci_refused`(REST の PR で、head のリポジトリ、`task/<id>`、作った人)、base の先頭を含むか、
  変えたファイルに `.github/` と `tests/ci/` がないか、の順に確かめます。`local-ci.lock` を取り、キューの `local_ci` と
  `local-ci/<key>.json` を書いてから、ロックの fd を渡して `task _local-ci <key>` を起動します。`local_ci_alive` は、ロックが
  取れず、中身が自分の key のときだけ生きているとします
- キューの `local_ci` の `state` は `waiting`、`running`、`passed`、`failed`、`off`(始めない PR、コメントを書けない)、
  `github`(GitHub で動いた)、`moved`(base が進んだ)、`refused`(GitHub がマージを断った)。sha が違えば空に戻します。
  `moved` のあと、GitHub の新しい結果にも runner が付いていなければ、段を `update` に戻します
- `cmd_local_ci`(`task _local-ci`)は GitHub を呼びません。worktree を `--detach` で作り、`nice -n 10` でコマンドを動かし、
  0.5 秒ごとに `local_ci_wanted`(キューがまだこの key を `running` と言っているか)と時間の上限を見ます。結果は子を止めたあとに
  書き、最後に worktree を消します。いらなくなったとき、シグナルで止まったときは結果を書きません
- `local_ci_left` は、止める相手を `ps` で探します: 自分のグループ、環境変数の目印 `TASK_HUB_LOCAL_CI=<毎回変わる値>` を
  継いだもの、前に見えたもの(pid と開始時刻)、それらの子孫。macOS の `ps -E` は `/bin/sleep` などシステムのプログラムの環境を
  見せないので、5 秒ごとに見えたものを覚えておきます
- `local_ci_result` は、結果を PR にコメントし(印 `<!-- task-hub local-ci <sha> <結果> -->` があれば書かない)、`state` を
  書いてから出来事を出します。結果がなくプロセスもなければ、`local_ci_clean` で片付けて 1 回だけやり直します。
  キューが待っていない記録は、同期ごとに `local_ci_sweep` が片付けます
- `watch_conflict`: キューにない In review のカードは、マージの確認(`pr_merged` の REST)の `mergeable_state` が
  `dirty` のとき、`conflict` を PR の先頭のコミット(`sha`)ごとに 1 回書きます。`[merge] prefix = on` なら、その `sha` で
  `conflict-fix` をまだ出していなければ `launch_fix` します。どちらも `events.jsonl` で「1 回」を判定します(`check_slow` と同じ)
- `launch_fix` は `launch` と同じく `launch_lock` を取ってから、実行の記録(`stage: conflict-fix`、`started`、空の
  `pid`、`branch` は PR のブランチ)を書き、`task _fix <id> <base>` をログ付きのバックグラウンドで起動します(herdr の
  タブは開きません)。カードは動かしません
- `[sandbox] mode = user` では、キューの git(`merge_worktree`、`merge_update`、`push_failed`、`fix_conflicts`、`cmd_fix`)も
  `git_shared` で専用ユーザーから動かし、push はそのユーザーのログインで行います。レポートと競合の印は `shared_read` で読み、
  `task _fix` の作業フォルダは `launch` と同じく worktree の外です(約束 14)
- 人が承認するのは、GitHub の PR に見えている中身です。worktree が GitHub より進んでいるとき、`check_unseen` は、進んだ
  コミットがすべて記録の `merges`(task-hub が base をマージしたもの。push に失敗したものも)かを見ます。ほかのコミットが
  あれば push せず、理由を付けて人に戻します(`NeedsPerson`)。コミットは worktree に残します。`merge_update` と `launch_fix` が見ます
- マージの途中で落ちると、worktree に `MERGE_HEAD` と競合の印が残ります。次に使う前(`stop_left`)に `undo_left_merge` が、HEAD と
  `MERGE_HEAD` が記録の `merge_began` と同じときだけ取り消します。人が始めたマージには触りません。取り消す前の中身は
  `kept/task/<id>-...` のブランチに残し、新しいファイルは worktree に残します。落ちた競合の解消は、キューがもう 1 回だけ
  始めます(キューの項目の `cut`)
- `cmd_fix` は、始める前からある git の管理外のファイル(`untracked`)を覚えます。人のものなので、だめだったときも消さず、
  うまくいってもマージコミットに入れません(エージェントが `git add -A` していても外します)
- `cmd_fix`(`fix_conflicts`)は `git merge --no-ff --no-commit origin/<base>` で止まった競合をエージェントに渡し、
  レポートに `## Blocked` がない、`MERGE_HEAD` が残っている、`git add -A` のあとに未解決のファイルも
  `<<<<<<<`、`>>>>>>>` の行もない、を確かめてから `git commit --no-edit`(親が 2 つ)と push をします。どれかが
  だめなら `git merge --abort`、`reset --hard` と、増えたファイルだけの `clean -fd` で元に戻し、カードを Blocked にします。push だけが
  断られたときは、作ったマージコミットを戻さずに worktree に残して Blocked にします(`push_failed`。`merge_update` も同じ)。
  GitHub がしばらく答えないだけなら(`GitHubAway`)Blocked にしません。`merge_update` は次の確認で同じコミットを push し、
  `task _fix` は `outlast` で間を空けてやり直します。
  理由に入れる git の出力は `git_said` で整えます。`\r` で描き直された行は最後の描画だけ、ANSI の消去コードと
  sideband の空白は消し、300 文字ほどに収まるよう行ごとに `remote:`(フックのことば)、`! [rejected]` の順に残します。
  長すぎる行は 300 文字で切るので、少なくとも 1 行は必ず残ります。`run(..., check=True)` が失敗したときの
  例外の文(競合の修正の `git add`、`git commit` のフックの失敗など)も `git_said` を通します。`run` は
  `text=True` を使わずに自分で読みます(`text=True` の universal newlines は `\r` を改行に変え、描き直しが別の行になるため)

#### revert(`[merge] revert = on`、既定)

```mermaid
stateDiagram-v2
    [*] --> watch: merge_ci が gh pr merge(merged_by_queue、new_watch。sha は gh pr view --json mergeCommit)
    watch --> watch: 実行が動いている、または直前のコミットの同じワークフローが動いている(ci_minutes まで)
    watch --> watch: runner が付かなかった(base_no_runner が gh run rerun --failed。run ごとに 3 回まで)
    watch --> [*]: runner が付かないまま 3 回を過ぎた(base-unchecked)、base が先に進んだ
    watch --> [*]: 通った、実行がない、時間切れ、落ちたワークフローがすべて直前のコミットでも落ちていた
    watch --> paused: このマージで新しく落ちた(revert_merge)
    paused --> [*]: resume = green で base が緑、または task merge --resume
```

- `merge_queue` は `MERGE_WORK_LOCK` を取ったあと、キューの先頭を進める前に `revert_watch` を呼びます。そのため、同じ確認で
  マージしたコミットは次の確認から見ます。止めたリポジトリ(`paused`)の先頭は進めず、1 行出すだけです
- `ci_verdict` は 1 つのコミットの実行(`gh run list --commit`、新しい順)をワークフローごとに一番新しいものだけにして、
  `CI_FAILED`(`failure`、`timed_out`、`startup_failure`)が 1 つでもあれば `red`、終わっていないものがある(または 1 つもない)と
  `pending`、すべて `CI_PASSED`(`success`、`neutral`)か `skipped` で `CI_PASSED` が 1 つはあれば `green`、ほか
  (`cancelled` など)は `unknown` にします。`watch_step` は `unknown` なら戻さずに watch から外します
- runner が付かなかった実行は、run の `conclusion` が `failure`、ジョブが `cancelled` です(`concurrency` の cancel は run も
  `cancelled` なので `unknown`)。`no_runner_run` は `failure` の実行のジョブを attempt ごとに 1 回読み、`cancelled` で `steps` も
  `runner_name` もないジョブがあり、`CI_FAILED` のジョブがなければ、そう判定します。`watch_step` は、本当に落ちたワークフローを
  先に判定し、残りを `base_no_runner` に渡します。`base_no_runner` は `origin/<base>` がまだこのマージなら動かし直し、`rerun_at`
  (`ci_minutes` を数え直す)を書いて `no-runner` を出します。3 回を過ぎたか動かし直せなければ、ほかのワークフローが終わるのを
  待ってから watch を外し、`base-unchecked` を出します。`paused` は書きません
- `new_failures` は落ちたワークフローを、マージコミットの 1 つ目の親から `git rev-list --first-parent --max-count=10`
  (`CI_LOOKBACK`)でたどったコミットの実行と、近い順に比べます。そのワークフローが動いていない、`cancelled`、`skipped`、runner が付かなかった
  のコミットは飛ばし、最初に `CI_PASSED` なら新しく落ちた、`CI_FAILED` なら外し、動いているなら待ちます(`ci_minutes` を
  過ぎたら新しく落ちたと数える)。新しく落ちたものがなくても、同じコミットのほかのワークフローが終わるまで(`unfinished`。
  `ci_minutes` まで)watch から外しません。前から赤いものが先に終わり、あとから別のものが落ちることがあるからです。どのコミットでも分からなければ新しく落ちたと数えます。`gh run list --commit` は
  要るところまでしか呼びません
- `revert_merge` はまず `gh pr list --head task-hub/revert-<sha の 12 文字>` で PR を探し、なければ(ブランチもまだ
  なければ `push_revert` で、`DATA/worktrees/revert-<sha>` の一時的な worktree に `origin/<base>` を detach で出し、
  `git revert -m 1 --no-edit <sha>`、`HEAD:refs/heads/<ブランチ>` に push。worktree はいつも消す)`gh pr create` します。
  そのあと Issue にコメントし、`paused` に足して watch から外すのを 1 回の `change_merge_state` で行い、最後に `reverted` を
  書きます。途中の失敗は `github_errors` に出し、次の確認で同じ watch をやり直します(PR はブランチから見つかるので増えない)
- `git revert` が競合したら `revert --abort` し、PR なしで同じようにコメント、`paused`、`reverted`(理由付き)にします
- `base_green` は `gh run list --branch <base>` の一番新しい実行のコミット(戻したマージのコミットではないもの)の
  `ci_verdict` が `green` ならそのコミットを返します。`resume = green` のとき、止めたリポジトリごとに同期ごとに 1 回呼びます
- `notify` は `reverted` と `base-unchecked` を `[notify] events` に関係なく出し(`ALWAYS_NOTIFY`)、ntfy の優先度は 5 と 4 にします。
  作業を `kept/` のブランチに移した `cleanup`(`branch` にその名前)も、関係なく出します(`always_notified`)
### 4.9 オートパイロット(`autopilot_merge`、`autopilot_ready`、`[autopilot] repos` があるときだけ)

`sync` の最初に `autopilot_config` が `repos`(小文字の owner/name の集合)を返します。書き間違い、`[merge] queue` が
オフ、`[runner] reviewer` が `off` か空なら `fail` します(`cmd_watch` も始めるときに呼ぶ)。`reviewer` を省略したときは
既定の `agent` なので止めません。

- `autopilot_merge`: カードごとの確認のあと、`merge_queue` の前に呼びます。`repos` の In review のカードで、
  `autopilot_off` でない、`events.jsonl` でカードの最後の Status の出来事が `In review` で、その digest の `verdict` が
  `pass` で `pr` がある、その時刻より後に `queued` も `autopilot`(`merge`、`skip`)もない、`running` でも
  `alive(load_run(id))` でもない(同じ確認で `watch_conflict` が始めた競合の解決は `running` に出ないため)、なら
  `pr_view` を 1 回読みます。実行の `pr` が digest の `pr` と違う、draft、開いていない、`headRefOid` が In review の
  出来事の `sha` と違う、のどれかなら `autopilot`(`action: skip`)を書いて人に任せ、どれでもなければ `enqueue`
  (`task merge` と同じ)をして `autopilot`(`action: merge`、`pr`)を書きます。`enqueue` の ValueError(PR がない、
  実行が戻った)は飛ばし、RuntimeError は `github_errors` に出します。キューに入ったカードは同じ確認の `merge_queue` が進めます
- オートパイロットが入れた項目は、マージしてよいコミットを `only` に持ちます。始めはレビューした sha だけです
  - `merge_step` は、PR の `headRefOid` が `only` になければ `hand_back` を呼びます。カードを In review に戻し、キューから外し、
    `autopilot`(`action: skip`)を 1 回書きます。In review に戻すのを先にするのは、キューにない wait for merge のカードは
    承認とみなすためです
  - `merge_update` は、worktree の HEAD が `only` になければ(push すると一緒に入るため)同じようにします。base を競合なしで
    マージしたら、そのコミットを push の前に `only` に足します
  - 競合は今までどおり `task _fix` が解きます。push したコミットは `only` にないので、次の確認で人に戻ります
  - 人の `task merge` と Merge ボタンは `only` を付けません。もう入っている項目なら空にします(`approve_queued`)。
    `only` のない古い項目は、今までどおりどのコミットでもマージします
- `autopilot_ready`: 始める前のボード(`board_`)で、`repos` の Backlog のカードを番号順に見ます。Issue が開いている、
  待ち先(`waits_for`)がない、動いていない、`autopilot_off` でない、`runs/<id>.json` がない、`events.jsonl` に Backlog
  以外の Status の出来事がない(`left_backlog`)、なら `set_status(Ready)` と `autopilot`(`action: ready`)。カードの
  辞書の Status が変わるので、同じ確認の開始の一覧に入ります。`sync` は `autopilot_ready` のあとで `updated` と
  `github_errors` の表を出すので、その失敗も表に出ます
- `autopilot_off` は `tasks()` が Issue の本文(ITEMS_QUERY ですでに読んでいる)から `AUTOPILOT_OFF`(行全体が
  `autopilot: off`。大文字と小文字、前後の空白、箇条書きの印、`*`、`_`、`` ` ``、終わりの `.` を問わない)で求めます。
  実行の記録には保存しません
- 同じ書き方の `Review:`・`Pre-start check:` の行は、`goal_setting`(`GOAL_SETTING` に名前と値の候補を入れた正規表現)で
  読みます。全角のコロンも読み、コードブロック(` ``` `、`~~~`)の中の行は読みません。`tasks()` がカードの
  `review_mode`・`readiness_mode` に入れ(値の候補にない値は空、つまり行がないのと同じ。`readiness_mode` は `goal_readiness` が
  以前の名前の `Readiness:` の行も読み、厳しいほう)、`readiness_gate`・`sync` の
  warn・`list_lines` の列は `card_readiness`(カードの値と `[runner] pre_start_check` の厳しいほう。`off` < `warn` < `require`)で
  判定します。レビューの段は、その時点の Issue の本文から `Review:` を読み、なければ `review_mode()` です。
  `task review --no-write` は `--mode`、カードの値、`review_mode()` の順です。どれも実行の記録とキャッシュには保存しません

### 4.10 着手前チェック(`task check`、`readiness_gate`)

使う人が見る名前は「着手前チェック」(Pre-start check、`pre_start_check`)です。関数名、`readiness.json`、コメントの印、
`readiness` の出来事は、読む側(task-rs、過去のコメント、`task events`)を壊さないよう、以前の名前のままです。設定は
`readiness_mode` が `READINESS_KEYS` の順に読み、`readiness` だけの設定も効きます。欄は `board()` が `Readiness`、`Pre-start check`
の順に探し、どちらもなければ `set_select` がボードを読み直してから作ります(確かめている数分の間に、ほかのマシンが作った欄を
見落として 2 つ目を作らないため)。

`cmd_check` は Backlog か Ready のカード(`--no-write` ならどの列でも)の Goal を `issue` で読み、作業先の clone を
`ensure_clone` で fetch し、base(`base_ref`、`--ref` ならそのコミット)を確かめます。`readiness_check` は
`worker/READINESS.md` を `instruction_parts(..., 4)` で 4 つに分け、3 つの段を順に動かします。

```mermaid
sequenceDiagram
    autonumber
    participant C as cmd_check
    participant G as goldfish(段ごと)
    participant A as エージェントの CLI
    participant GH as GitHub
    C->>GH: issue(本文、ラベル、コメント)
    C->>G: comprehension(1 体)
    G->>G: worktree add --detach <ref>、snapshot
    G->>A: run_agent_process(t なし)
    G->>G: restore(変えていたら blocked)、.task-readiness.md、worktree remove
    C->>G: 批評の役ごとに 1 体(at_once で同時に。Architect は作業先の docs/architecture.md も読む)
    C->>G: readiness(1 と 2 の結果を足したプロンプト)
    C->>C: ReadinessResult(blocking / minor で判定を直す)
    C->>GH: READINESS_MARK のコメント
    C->>C: checks.jsonl、readiness.json(read を空に)
    C->>GH: set_readiness(欄。blocked は --clear)
    C->>C: readiness の出来事
```

- 各 Goldfish は `DATA/worktrees/<id>-check-<役>` に自分の worktree を持ちます。同時に動く批評のトークンを
  `agent_usage`(worktree のフォルダと時刻で数える)が分けられるようにするためです。`run_agent_process` には `t` を渡さず、
  実行の記録(`runs/<id>.json`)は作りません。プロセスは `HELPERS` に入り、Ctrl-C(と `INTERRUPTS`)で `at_once` が止めます。
  段ごとに `over_budget(save=False, what="task check: ")` で、そのエージェントの実行 1 回の予算と比べます
- 批評のスレッドは、worktree を作る、消す(`git worktree prune`、`add`、`remove`)と `info/exclude` を書くところだけ、
  `GOLDFISH_WORKTREES` のロックで 1 つずつ行います。Goldfish そのものは同時に動きます。同じ clone で `git worktree add` が
  同時に動くと、相手が書きかけ、消しかけの `.git/worktrees/<名前>/commondir` を読んで失敗し、判定が `blocked` になるためです
  (負荷の高い CI で起きた)
- 段が `blocked`(ファイルを変えた、結果がない、git の失敗)になったら、そこで止めます
- `ReadinessResult`: `## Verdict` の 1 行目を大文字にして `GO` / `NO-GO`。blocking がなく minor だけの NO-GO は GO、
  blocking のある GO は NO-GO。どちらでもなければ `blocked`。Blocking などの節が `none`、`- None.`、`Nothing blocking.` の
  ように「ない」とだけ書く 1 項目なら、`none_text` が空にします(指摘として数えると GO が NO-GO になるため)。コメントの先頭 3 行(印、`Verdict:`、`Goal:`)を
  `parse_readiness` が読み戻し、`latest_readiness` はこのアカウント(`viewerDidAuthor`)の最新の印つきコメントだけを数えます
- `readiness_gate(board_, mode, repos, read, errors)`: `off` なら何もしません。Ready のカードと、`repos` の Backlog の
  カードについて、`readiness.json` の `read`(`<Goal のハッシュ> <カードの updatedAt>`)が今と違えば `issue` を 1 回読み、
  `{read, research, verdict, hash}` を書きます。`readiness_of` が `GO`、`research`、`NO-GO`、`blocked`、`stale`、`none`、
  `unknown` を `t["readiness"]` に入れます(`list_lines` は `READINESS_SHOWN` で `stale` を `goal changed`、`none` を
  `not checked` と出します)。`require` なら `GO` と `research` 以外の `waits_for` に理由を足すので、開始の
  一覧からも `autopilot_ready` の候補からも外れます。`warn` は `sync` が開始のあとで `readiness` の出来事を書きます
- `task check` が欄を変えるとカードの `updatedAt` が変わるので、別のマシンの判定も次の同期で読み直されます
- `task check` はコメントを書いたらすぐ、欄より先に `readiness.json` の `read` を空にして新しい判定を書きます。欄の
  変更に失敗しても(欄が TEXT など)、`updatedAt` が動かないまま前の判定が門に残ることはありません

### 4.11 差し戻し(`task send-back`)

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant C as cmd_send_back
    participant GH as GitHub
    participant Q as merge-queue.json
    participant S as sync → launch
    You->>C: task send-back 12 "文"(--file、- でも)
    C->>C: comment_text(空ならここでエラー)
    C->>GH: get(ボードを読む。In review、wait for merge、Blocked のほかはエラー)
    C->>GH: human_comment(gh issue comment。印なし)
    C->>Q: queue_drop(キューにあるときだけ)
    C->>GH: set_status(Ready)
    C->>S: sync(started_here=True)
    S->>GH: human_comments(since = 前の実行の started)→ build_prompt に今のコメント
    S->>S: ensure_worktree(同じ task/<id>)
    Note over S,GH: 実行の終わりに upsert_pr が開いている同じ PR を gh pr edit で更新する
```

- `--choice <番号>`(Blocked の質問に選択肢があるとき): `comment_text` の文は補足(なくてもよい)。`get` の Status が Blocked で、
  `asked(id)` が選択肢のある質問を返し、番号が `1..選択肢の数` のときだけ進みます。`asked` は `events.jsonl` の、そのカードの
  いちばん新しい Status の出来事を見ます(Blocked で digest に `choices` があるとき)。ほかの列に動いた、別の理由で Blocked に
  なった、新しい質問が出た、のどれでも古い質問は消えます。GitHub は読みません。断るときは何も書きません。
  コメントは `answer_text` の `Answer: 2. <選択肢>`、`Question: <質問>`、補足の順です(印なし)。そのあとは文のときと同じです
- 先にコメントを書くので、そのあと(キュー、Status、開始)が失敗しても、コメントは Issue に残ります。もう一度
  `task send-back` するとコメントは 2 つになります
- キューから出すのは `task merge --cancel` と同じ `queue_drop` です。キューがちょうどその PR を進めている同期と重なる
  ことはありえます(`--cancel` と同じ)。競合の解消(`task _fix`)が動いている間は、`running` で断ります
- 枠が埋まっていれば、カードは Ready のまま待ち、空いたときに `task watch` が始めます。`[runner] pre_start_check = require` の
  GO がない Goal なら、`task start` と同じく `waits_for` に理由が出ます

### 4.12 チームをまたぐ変更(`task change`)

仕組みと決めた理由は [設計メモ](designs/team-change.md) にあります。ここは関数の順だけです。

- 約束: `read_change` が Issue(ラベル `task-hub-contract`)を読み、`Change` にします。`version` は 4 つの節のハッシュ、`marks` は
  自分のアカウントの印つきコメントです。`started`、`stopped`、`cards`、`waived`、`cleaned`、`decided_for` はそこから求めます
- `change_lines`: Affects を、行、ほかの説明文、読めない行の 3 つに分けます。読めない行があると `find`、`start`、`clean` は断ります
- `change_find`: リポジトリごとに `ensure_clone` → `change_grep`(`git grep`)→ `goldfish`(読むだけ。書き換えは戻す)→
  `place_there`(書かれた行が本当にあるか)。どこで失敗しても `unchecked` です。書く直前に Issue を読み直し、版が変わって
  いれば何も書きません
- `change_start`: `change_cards`(Project と、ラベル `task-hub-change` の Issue)で前のカードを探し、ない部分だけ `create_task`、
  Project に載っていなければ `add_card`、Blocked by の足りない分だけ足します。`change_renew` は、古い版のカードのうち
  マージ済みを閉じ、開いている PR を止めてから(`change_halt`)、本文を新しい版にします(`change_regoal`。人が直していれば前の文をコメントに残し、Backlog で止めます)。閉じたカードが
  また要るなら `change_reopen` が開き直します。最後に `start` の印を書き、
  `sync` を呼びます
- `change_merge`: 部分の PR がマージされ、約束の今の版に数えられるか。版は PR の本文の `checked_mark`、マージ先は REST の
  `base` で見ます。`deep` なら `change_reverted` が相手のリポジトリを fetch して、取り消しも見ます(PR が既定のブランチの
  どこから始まるかは `merged_from`)。数えられない PR は、
  そのあとに `confirmed:` があるときだけ数えます(`Change.confirmed`)
- `change_removed`: C が Done になることを `change-ended.json` に書きます。`close_merged` と、GitHub が先に Done へ動かしたカードを
  片付ける `sync` が呼びます。`change_ended` が続きをします。PR がマージ済みなら約束の Issue を閉じ、古い形がまだ要る相手がいれば、
  閉じずに `gone` を書いて知らせます。GitHub が答えないときは次の確認でやり直し、1 日で終えます
- `change_open`: 今の Affects で、古い形がまだ要る相手を 1 行ずつ返します。`task change clean`、C の門、`removal_held` が見ます
- `removal_held`: C を push やマージしてはいけない理由。C の実行の終わり(`change_finish`)と、マージの前(`never_merged` の
  `sure`)が見ます
- `change_gate`: `change_hold` の理由を `waits_for` に足します。約束が読めないカードは始めません。`task list` は
  `change-held.json` を読むだけです
- `finish`: 約束のカードなら、push の前に `change_finish` を呼びます。版が変わったか止まっていれば、A と C も push しません。
  A と B は `change_checks`(テストを 3 回か 4 回)が通ったときだけ、`change_deliver` が、確認したコミットだけを push して PR を開きます。ブランチがほかの
  コミットに動いていれば止めます。B の draft の PR はありません
- `decides_tests`: 修正が変えたファイルが、テストの動かし方を決めるものか(`CHANGE_GUARD`、確認のコマンドに出てくる名前)。
  そうなら `change_checks` はコマンドを動かさずに止めます。`task change allow` の印があるコミットは通します。
  `change_let_through` は、そのコミットの次の実行からエージェントを外し、`finishing` から始めます
- `change_watch`: `[merge]` と `[autopilot]` より前に動きます。順に、wait for merge の B を戻す、Blocked や Ready のままマージ
  された PR を Done にする(`change_late_merges`)、版の変更と停止(`change_halt`)、開いている C の見直し(`change_removal`。10 分ごと)、断りと催促(`change_answers`)、上限の
  知らせ(`change_meter`)です。相手の返事をカードに書く `change_said` は `change_answers` の中です。1 枚の失敗は `failed` が 1 回だけ出し、ほかのカードは続けます。`start` の印がない(別のアカウントが始めた)約束には、何もしません
- `change_guard`: 約束のカードのエージェントを起動するたびに、約束を読んで上限を確かめます。使い切っていれば
  `ChangeSpent` で、`limit_stop` がカードを Blocked にします
- `never_merged`: `enqueue`、`cmd_merge`、`merge_step`、`autopilot_merge`、`review_actions`、`action_message` が見ます。
  `enqueue` と、変更の PR を見つけた `merge_step` は `sure` で呼びます。カードの本文を信じず、ラベルと約束の `start` の目印で、
  A か C と分かるものだけを通し、C は `removal_held` も確かめます。読めなければマージせず、順番を残して次の確認で見直します。実行の記録の `contract` と `part` も見ます

## 5. 手元のファイル

| ファイル | 書く者 | 読む者 | 形式 |
|---|---|---|---|
| `~/.config/task-hub/config.ini` | 人、インストーラ | すべて | INI(`[board]`、`[runner]`、`[agents]`、`[resume]`(再開のときのエージェントのコマンド。なければ `[agents]`)、`[env]`、`[setup]`、`[balance]`(有料 API の名前ごとの残高の確認のコマンド)、`[check]`、`[ide]`、`[notify]`(`events`、`ntfy`、`ntfy_token`)、`[share]`、`[intake]`(`topic`、`secret`、`repo`)、`[triggers]`、`[autopilot]`(`repos`)、`[sandbox]`、`[digest]`(`at`)、`[comments]`(`from`、`<repo>.from`))。`[comments]` は `comments_from` が読む(知らない名前と、GitHub の名前として読めない値は `sync` の前に `fail`。実行の途中では読めない分を無視する)。`[share]` は `task share` の共有先ごとのチームの Project、`<repo>.title`、`<repo>.field.<欄>`、`status.<列>`、`<repo>.status.<列>`([usage.md](../usage.md#チームのボードに出すtask-share))。`[runner] parallel` は同時に動かすタスクの数(既定 5、1 未満や数でない値は `sync` の前に `fail`)。`[runner] fallback` は、カードのエージェントの `[check]` が失敗したときに順に試すエージェント(`fallback_agents`。`[agents]` にない名前は開始の失敗)。代わりで始めた実行は、実行の記録の `agent` だけが代わりになり、カードの Agent 欄は変えない。`[runner] limit_resume` は利用の上限で止まった実行を時刻のあとに再開するか(`on` が既定、`off`。ほかの値は `sync` の前に `fail`)。`[runner] reviewer` と `replanner` は `helper_agent` が読む(`off` か空はなし、`agent` はカードのエージェント、ほかはその名前)。`reviewer` だけは省略すると `DEFAULT_REVIEWER`(`agent`)で、自動レビューが既定で入る。`config()` の既定の値には入れず、省略と空を分ける |
| `bin/__pycache__/task_hub.cpython-<版>.pyc`(clone の中) | Python の import(`bin/task` が `task_hub.py` を読み込むとき。書けなければ書かない) | Python の import(`task_hub.py` の更新時刻と大きさが同じときだけ使う) | `task_hub.py` のバイトコード。git は無視する(`.gitignore`)。消してもよい(次の `task` が作り直す) |
| `state/runs/<id>.json` | `launch`、`task _run`(順番に)、`relaunch`(実行が生きていないとき)、`cleanup` が消す | すべて(Kiro の拡張は `worktree`、`base`、`branch`、`log`、`repo` を読む) | JSON(`RUN_KEYS`)。`link` は共有先の Issue、`link_project` は共有時に選んだ Project(古い記録では空)。`agent_pid`、`agent_started`(`started` と同じ形の UTC)、`head`、`snap`、`review_attempt`、`interrupted`、`resumes`(数の文字列)、`resumed`、`resume_stage`、`resumed_at`、`session`、`session_role` は 1 章の表のとおり。`budget` は Goal の `Budget` の予算(`{"tokens": 3000000, "seconds": 7200, "cost": 5.0}` のような辞書。なければ空)、`paid_api` は `paid api:` の名前(空白区切り)、`over_budget` は出来事 `over budget` を出した測るもの(空白区切り)。`limit_until`、`limit_agent`、`limit_waits`、`resume_why` は 1 章の表のとおり。`comments_since` は `launch` が人のコメントを読み始めた時刻(`task _run` が始まらなかった開始のあと、次の開始が同じ所から読む)。`withheld` と `display` は 1 章の表のとおり。`cleanup` は片付けが変更を残したわけか、消し始めた印の `removing`(1 章の表のとおり)。古い記録にない欄は空として読む。task-rs は知らない欄を読み飛ばす(task-rs の `alive` は `resumed_at` を見ないので、再開の直後の数秒は「動いていない」と出る。表示だけ) |
| `state/runs/<id>.lock` | `launch_lock`(中身は空。ロックだけに使う)、`cleanup` が消す | `launch_lock` | 空のファイル |
| `state/limits/<エージェント>.json` | `note_limit`(`limit_stop`、replanner の上限。もっと遅い時刻がすでにあれば書かない) | `agent_limits`(`tasks()`、`task list`、`task`) | JSON `{"until": "2026-10-28T07:42:00+09:00", "said": "<エージェントの言った 1 行>"}`。時刻を過ぎたものは読まないだけで、消さない。task-rs は読まない |
| `state/runs/<id>.groups/<番号>` | `worker/group-shell`(エージェントのツールのコマンドを始めるとき。コマンドが終わっても残る)。`stop_left_commands` と `cleanup` がフォルダごと消す | `stop_left_commands`(エージェントを起動する前) | テキスト 1 行。ファイルの名前はコマンドのプロセスグループの番号、中身はグループの先頭の開始時刻(`LC_ALL=C ps -o lstart`)。task-rs は読まない(`runs/` の更新時刻を見るだけ) |
| `state/merge-queue.json` | `cmd_merge`、`merge_queue`(どちらも `change_merge_state` で `merge-queue.lock` を持って読み、変えて書く) | `cmd_merge`、`sync` | `{queue: [{id, repo, pr, queued, step, since, fixed, ci_wait, rerun, no_runner, local_ci, seen, merging, error, only, cut}], watch: [{id, title, repo, pr, base, sha, since, rerun_at, no_runner}], paused: {<owner/name の小文字>: {id, repo, base, sha, pr, revert, since, reason}}}`。`step` は `update` か `ci`、`fixed` は競合を解かせたときの base の sha、`ci_wait` は `ci-wait` を出したコミット、`rerun` は落ちたチェックを走らせ直したコミットとそのチェック、その結果(`{sha, checks: [{name, link}], result}`)、`no_runner` は runner が付かなかったチェック(`{read, rerun, runs}`)、`local_ci` は手元のテスト(`{sha, base, key, state, starts, started, why}`。4.8)、`seen` は PR の先頭のコミットと、キューがそれを初めて見た時刻(`{sha, at}`)、`merging` は GitHub にマージを頼んだコミット(`{sha, title}`。断られたら空。4.8)、`error` は同じ段の失敗が続いている間の、始まりと最後の時刻(`{since, last}`。4.8)、`only` はオートパイロットが入れた項目がマージしてよいコミットの一覧(なければ、空なら、どれでも。4.9)、`rerun_at` は base の CI を動かし直した時刻(`rerun` の `result` は `ci-rerun-result` を出したあとの `passed` か `failed again`)。`watch` は base の CI を見ているマージ(`sha` はマージコミット。まだ分からなければ空)、`paused` は revert でキューを止めたリポジトリ(`revert` は revert の PR、作れなかったら空)。`watch` と `paused` がない古いファイルは空として読む |
| `state/repo-settings.json` | `repo_setting_lines`(読んだときだけ書く) | `repo_setting_lines` | `{repo: [delete_branch_on_merge, UNIX 時刻]}`。値は `true`、`false`、`null`(見えない、読めない)。1 日たったら読み直す |
| `state/merge-queue.lock`、`state/merge-queue.work.lock` | `file_lock`(中身は空) | 同じ | `.lock` は 1 回の読み書きのあいだ、`.work.lock` はキューを進める 1 つの task-hub(`task watch` と `task`)が持つ |
| `state/tell.lock` | `file_lock`(中身は空) | 同じ | `tell_waiting` が `reminder`、`checks failed`、`checks passed` を出す直前に `events.jsonl` を読み直して書くあいだ持つ。2 つの task-hub が同じことを 2 回知らせないため |
| `state/local-ci/<key>.json` | 起動の前は `local_ci_start`、あとは `task _local-ci` | `local_ci_result`、`local_ci_sweep`(読み終えたら消す) | `{key, mark, id, repo, pr, sha, base, command, seconds, worktree, log, started, pgid, leader}`、終わったら `result`(`passed` か `failed`)、`why`、`counts`、`tests`、`took` |
| `state/local-ci.lock` | `local_ci_start`(動かす key を書く) | `local_ci_alive` | 1 台に 1 つの `task _local-ci` が、受け取った fd で終わるまで持つ |
| `state/logs/local-ci-<id>.log` | `task _local-ci` | 人、`local_ci_read` | テストの出力。始めるたびに空にする |
| `share/run/<id>.sh` | `launch`(herdr のときだけ。0600) | ペインの `sh`(読んだら自分を消す) | シェルスクリプト |
| `state/logs/<id>.log` | `task _run` | `task log`、`task _view`、task-rs の `log_tail`、Kiro の拡張(ログのタブ) | テキスト。エージェントの出力は 1 行ずつ。コマンドに JSON の出力のフラグがあるエージェント(組み込みの 4 つ。`step_format`)は、`Steps` が手順ごとの 1 行(`LOG_LINE_MAX` 字まで)と最後の結果の全文に直したもの |
| `state/moves/<id>.json` | `noted_move`(`set_status` が GitHub でカードを動かす前に書き、出来事を書いたら消す)、`tell_left_moves`(消す) | `left_moves`、`tell_left_moves`、`noted_move` | 書くはずの出来事そのもの(`events.jsonl` の 1 行と同じ JSON) |
| `state/moves/<id>.lock` | `noted_move`(動かしている間ずっと持つ)、`left_moves`、`tell_left_moves`、`sync`(GitHub が Done にしたカードを見て書く間)| 同じ | 空のファイル。誰も持っていないのに `<id>.json` があれば、書いた者は途中で止まったか、GitHub の答えを受け取れなかった |
| `state/events.jsonl` | `tell`(追記。`set_status` と `emit` が呼ぶ) | /chief、Kiro、Pi、mod、Kiro の拡張(経過、判定、PR、出来事のビュー)、`task events`、`task _view`、`task stats`(`flaky_lines` が `ci-rerun` と `ci-rerun-result` を読む)、`task digest` | JSON Lines |
| `state/metrics.jsonl` | `record_run`(追記) | `task stats`、`task digest`、mod の実績、`slow_threshold`、`budget_limits` | JSON Lines |
| `state/change-held.json` | `change_gate`(`sync` のとき) | `change_gate(read=False)`(`task list`、`task`) | `{カード: 始めない理由}`。消えても次の確認で書き直す |
| `state/change-ended.json` | `change_removed`(書く)、`change_ended`(終われば消す) | `change_ended` | `{C のカード: {contract, repo, pr, since, tries, at}}`。約束を閉じるか知らせるまで残す |
| `state/change-told.json` | `change_told`(`change_halt`、`change_answers`、`change_watch`) | 同じ、`decide_lines` | `{"<PR> <カードの更新時刻>": "reminded" か "over", "<PR> changed <版> <回>": "said", "error <カード>": 失敗の文, "seen <PR>": 読んだときの更新時刻, "asked <カード>": 返事をした人}`。GitHub を読む回数を減らし、同じ失敗を 1 回だけ出すため。消えても催促やコメントは増えない(PR の印を見る) |
| `share/prompts/<id>-check.txt` | `change_finish`(確認が落ちたとき。通れば消す) | `build_prompt`(次の実行) | テキスト。鍵に見えるものを隠した、出力の終わりの 4,000 字 |
| `state/patches/<id>-<commit>.patch` | `change_deliver`(相手のリポジトリに push か PR ができなかったとき) | 人 | `git format-patch` の出力。文字に直さず、バイトのまま書く |
| `state/logs/<約束の番号>-change.log` | `task change new`、`find` | 人 | テキスト。エージェントの出力 |
| `state/checks.jsonl` | `cmd_check`(追記) | `task stats`(`checks_line`) | JSON Lines。`{id, title, repo, agent, ref, commit, goal, started, finished, seconds, verdict, blocking, minor, written, usage}`。`usage` は metrics と同じ起動ごとの形。metrics に入れないのは、そこを読むものが実行を数えるため |
| `state/readiness.json`、`state/readiness.lock` | `note_readiness`(`readiness_gate`、`cmd_check`。lock を持って読み、変えて書く) | `readiness_gate`、task-rs の `list` と TUI(Details の `pre-start check`)(`rust/src/gate.rs`。読むだけ) | `{key, cards: {id: {read, research, verdict, hash}}}`。`key` は `board_config()`。形を変えたら `rust/` も合わせる |
| `state/runs/<id>.check.lock` | `cmd_check`(中身は空) | `cmd_check` | 同じカードの `task check` を 1 つにする |
| `state/logs/<id>-check.log` | `cmd_check` | 人 | テキスト。Goldfish の出力(`Steps`)と段の行 |
| `state/board-cache.json` | `fetch_items`(開いているカードを読んだとき) | `task list`、`task show`(開いているカード)、Kiro の拡張(Goal のタブ。`items[].content.body`) | `{key, fetched_at, items}` |
| `state/task-rs/comments-<owner>_<repo>-<番号>.json` | `task-rs tui` だけ(`rust/src/main.rs` の `fetch_comments`。Issue のコメントを読めたとき) | `task-rs tui`(`saved_comments`。Issue の表示と判断の画面) | `{key: ["<owner>/<repo>", 番号], fetched_at, total, comments}`。`comments` は GitHub の返事のまま(新しい 100 件、古い順)。読めないときは、この控えと時刻を出す |
| `state/task-rs/checks.json` | `task-rs tui` だけ(`rust/src/report.rs` の `save_checks`。判断の画面で `x` を押したか、チェックの箱の行をクリックしたとき。読んで 1 枚を変え、一時ファイルから置き換える) | `task-rs tui`(`load_checks`) | `{key: "<owner>/<repo>", cards: {id: {report, checked: [項目の文]}}}`。`report` はレポートのコメントの `createdAt`。`key` か `report` が今と違えばチェックなし。ロックはない。2 つの task-rs が同時に書くと片方のチェックが消えうる(見た目だけ)。どこにも送らない |
| `state/board-cache.stale` | `gh()`(ボードを変える呼び出しのあと) | `cached_items`、Kiro の拡張(更新時刻だけ。`board-cache.json`、`events.jsonl`、`runs/` も同じ。変わったら `task list`) | UNIX 時刻 |
| `state/board-meta.json` | `board()` | `task list`、task-rs の `list`(Review の列があるか)と `fetch`(id と欄の名前)、`rust/bench.py` は偽物を作る | `{key, at, board}` |
| `state/asked/<id>.json` | `remember_where_asked`(`task new`、`task`、`task start`)、`display_for`(記録のないカードを Rex で始めるとき) | `display_for`、`close_display`、`start_run`、`task_workspace`(`read_asked`) | `{workspace, label}`。herdr の workspace。任意の `display` は表示役の名前で、なければ herdr(herdr は書かない)。Rex では `{display: "rex", workspace: セッションの id, label: セッションの名前, bin: rex のパス, server: サーバーの場所}`。`bin` と `server` は、launchd の `task watch` が Rex の環境変数も `PATH` もなしにタブを開くため。頼んだ場所ではなく `display_for` が見つけた場所には `found: true` が付く。空、途中で切れた、形が違うファイルはないものとして読み、消す(1 つの壊れたファイルでカードが始まらなくならないように) |
| `state/update.json` | `UpdateCheck`、`review_default_notice` | `task list`、`task watch`、`sync` | 新しい版。`review_default_noted`: 既定の自動レビューを知らせた時刻(`reviewer` を省略した設定で、最初にカードを始めた `sync` が 1 回だけ `note:` の行を出す) |
| `state/triggers.json` | `check_triggers`(`task watch` だけ) | `check_triggers` | `{checked_at, seen: {キー: {at, issue}}, default_branch: {repo: [名前, UNIX 時刻]}}` |
| `state/digest.json` | `daily_digest`(送る前に書く) | `daily_digest` | `{sent: このマシンの日付, time}` |
| `state/watch.json` | `task watch` だけ(`watch_mark`: 確認の終わりに毎回、確認の途中は `run()` が 30 秒に 1 回まで)。`forget_watch`(Ctrl-C)とアンインストーラが消す | `watch_lines`(`task list`、`task`) | `{pid, started, checked_at, alive_at, wait}`。時刻は UNIX 秒。`checked_at` は最後に終わった確認(GitHub のエラーで終わったものも)、`alive_at` は最後に進んだ時刻、`wait` はそのとき始めた呼び出しの時間制限(なければ 0)。task-rs は読まない |
| `state/intake.json` | `cmd_intake`(文を 1 つ扱う前に) | `cmd_intake`(つなぎ直すとき、起動したとき) | `{since}`。最後に扱った ntfy の文の id(ntfy の `since=` に渡す) |
| `state/action.key` | `action_key`(初めて要るとき。0600。一時ファイルから `os.link` で置くので、2 つのプロセスが同時に作っても 1 つ) | `action_token`(`task _run` の通知、`task intake`) | 64 文字の 16 進。ボタンのトークンの HMAC-SHA256 の鍵。どこにも送らない |
| `state/intake-actions.json` | `action_message`(ボタンを実行したあと) | `action_message` | `{used: {トークン: 時刻}}`。実行したトークン(新しい順に `ACTIONS_USED_MAX` 個) |
| `share/repos/<owner>/<name>` | `ensure_clone`(`[sandbox] mode = user` では専用ユーザー) | worktree の元 | git。macOS では `core.precomposeunicode=false`(4.3 の「macOS の Unicode の名前」) |
| `share/worktrees/<id>` | `ensure_worktree`、エージェント(`[sandbox] mode = user` ではどちらも専用ユーザー。task-hub の読み書きも `shared_read`、`shared_write` でそのユーザーから) | `finish`、`cleanup`、Kiro の拡張(変更のタブ。読むだけの git) | git worktree |
| `share/worktrees/<id>/.claude/settings.local.json` | `write_rules`(Goal に Rules があるとき) | エージェント(Claude Code) | JSON。`permissions` の `allow` / `ask` / `deny`。`.git/info/exclude` でコミットしない |
| `share/worktrees/<id>/.task-durable/` | B の実行役(`durable/`、`[agents] durable` のときだけ) | B の実行役、比べる実験(`*.usage.json`) | `<session>.sqlite`(と `-wal`、`-shm`。Pi Durable の会話とタスク)、`<session>.lock`(持ち主の pid。O_EXCL で作り、死んだ持ち主のものは取り直す)、`<session>.groups/<番号>`(動いている bash のコマンドのプロセスグループ。`group-shell` がコマンドの間だけ置き、中身はグループの先頭の開始時刻(`ps` の `lstart`)。次の起動は、先頭がまだその `group-shell`(pid、pgid、開始時刻が同じ)のグループだけを止め、ファイルは全部消す。Pi Durable が SIGKILL で止めたコマンド(timeout、SIGTERM での close)のファイルは残るため)、`<session>.usage.json`(`harness.usage()`)、`.gitignore`(`*`。task-hub はコミットしない)。`cleanup` が worktree と一緒に消す |
| `share/worktrees/<id>-change-<確認>` | `run_check`(終わると消す。kill で残れば次の確認が消す) | `[change] <repo>.check` のコマンド | git。`before`、`new-tests-before`、`after`、`old-tests-after` の 4 つまで |
| `share/sandbox-used` | `check_sandbox`(`[sandbox] mode = user` のときと、`off` で専用ユーザーの ACL を見つけたとき) | `refuse_after_user`(読むだけ)、`check_sandbox`(`off` で ACL がなく `repos` と `worktrees` が無くなったら消す) | 空のファイル |
| `share/prompts/<id>.md` | `build_prompt` | `task _run` | Markdown |
| `share/prompts/<id>-comments.md` | `launch`(渡す人のコメントがあるときだけ。ないときは消す) | `build_review_prompt`、`build_re_review_prompt` | Markdown(`comments_text`) |
| `share/prompts/<id>-retry.md` | `review_loop`(差し戻しの前)。`launch` が消す | 再開した `task _run`(`retry` から) | Markdown(差し戻しのプロンプト) |
| `share/prompts/<id>-review.json` | `review_loop`(差し戻しの前)、`review_retry`(差し戻しのあと)。`launch` が消す | 再開した `task _run`(`review`、`retry` から)の `review_stop` | JSON。`sent`(差し戻した指摘の列)、`sizes`(差し戻しごとに変えた行数)、`tree`(今の差し戻しの前の worktree の tree。`[runner] re_review = delta` のレビューの差分の起点)、`fixes` と `minor`(差し戻した前のレビューの blocking と Known issues。delta のレビューに渡す。古いファイルにない欄は空で、`fixes` が空なら `sent` を渡す) |
| `share/prompts/<id>-notes.md` | `hide_notes`(reviewer を起動する前に、worktree の `.task-notes.md` をバイトのまま移す)。`unhide_notes`(reviewer が終われば、すべての `task _run` の最初)が戻して消す | `unhide_notes` | エージェントの作業メモ(Markdown)。worktree の `.task-notes.md` は、レポートがある実行の終わりに消す |
| `share/prompts/<id>-report.md` | `hide_report`(goldfish の視点、light と delta のレビュアーを起動する前に、worktree の `.task-report.md` を移す)。`unhide_report`(視点が終われば、`review`、`finishing` から再開した `task _run`)が worktree に戻して消す。ほかの段から始まる `task _run` と `cleanup` は `share/reports/` に移す(`set_aside_report`) | `unhide_report`、`sync`(死んだ実行のレポートを Issue に書くとき) | Markdown(実装エージェントのレポート) |
| `share/reports/<id>-<hash>.md` | `keep_report`(`fit_report` がコメントを切ったとき。`cmd_fix` がコメントを書けなかったとき。`set_aside_report` が Issue に出ていないレポートをよけたとき) | 人(コメントとログがこのファイルを指す)。自動では消さない | Markdown(切る前のレポートのコメントか、エージェントが書いたままのレポート。名前は中身の SHA-256 の先頭 10 文字) |
| `share/prompts/<id>-finish.json` | `task _run`(`finishing` の前)。`launch` が消す | 再開した `task _run`(`finishing` から) | `{code, review, blocked, verdict}`: エージェントの終了コード、自動レビューの節、レビューの Blocked の理由、Review 欄に入れる最後の判定(レビューがなければ空。古い記録にはない) |
| `state/kiro-extension-seen` | `kiro_extension_run`(Kiro にボードの拡張があるのを見たとき、入れたとき) | `kiro_extension_run --install-missing` | 中身のない印。あれば、拡張のない Kiro に入れ直さない(手で入れて記録のない拡張を、人が外したとき)。アンインストール(Mac、Windows)が消す |
| `state/install-manifest.json` | Mac: `kiro/install.sh`、`note_install_copy`(フックとワークフローの SHA-256 だけ)。Windows: `windows/install.ps1`、`note_install_copy` | アンインストール、診断、インストーラ自身 | JSON。`python`(`task` が使う Python)、`installed`(インストーラが置いたものだけ。すでにあった git、Python、gh は書かない。`uv-python` は uv にその版がなかったときだけ。`git-credential` はインストーラの gh を git のログインに使う設定をしたときの gh。アンインストールはその gh を指す `credential.<URL>.helper` だけを外す。Mac も同じ)、`sha256`。Windows の `installed` は `git`、`git-path`、`uv`、`uv-python`、`gh`、`git-credential`、`kiro-cli`、`kiro-cli-path`、`task-hub`、`task`(`task.cmd`)、`task-sh`(Git Bash 用)、`user-path`(`*-path` はユーザーの PATH に足した項目)、`config`(作ったときだけ)、`kiro-skill-task`、`kiro-skill-chief`(ジャンクション)、`kiro-steering`、`kiro-hook`、`kiro-workflow`(コピー。`sha256` に中身。フックとワークフローは `task _kiro-copy` が書く Windows の形)、`kiro-settings`(Workflows を有効にした settings.json。消さない)、`kiro-extension`(`<拡張の ID>@<タグ>`。かんたんセットアップが拡張のない Kiro に入れたときだけ。`windows/uninstall.ps1` は、記録があり、拡張がまだ Kiro にあるときだけ `--uninstall-extension` で外す。`windows/doctor.ps1` は拡張の有無と版を言うだけ)、`watch`(`scheduled-task:task-hub watch` か、スタートアップの `.lnk`)、`slack-triage`(`slack-triage.cmd`)、`slack-triage-autostart`(`scheduled-task:task-hub slack-triage` か `.lnk`) |
| `state/gh-login.ps1`、`state/kiro-login.ps1` | `windows/install.ps1`(ログインが要るとき) | 別の PowerShell の窓(動き出すと自分を消す)。ログインが済むとインストーラが消す | PowerShell(BOM 付き UTF-8) |

`state` は `~/.local/state/task-hub`、`share` は `~/.local/share/task-hub` です。

GitHub に置く task-hub の印: Issue のコメントの先頭の `<!-- task-hub report -->`(レポート)、`<!-- task-hub replan -->`
(仕分け)、`<!-- task-hub link -->`(つなぎ先。次の行に `Shared to org/app#12: <URL>`)。チームの Issue の本文の先頭の
`<!-- task-hub shared -->` と上書きの注意(`SHARE_NOTICE`)。`human_comments` は、`<!-- task-hub` で始まるコメントを
人のものとして数えません(task-hub は人と同じアカウントで書くので、書いた人では分けられません)。

### 出来事(events.jsonl の 1 行)

```json
{"time": "2026-10-10T02:33:41Z", "id": "156", "title": "...", "repo": "you/app", "event": "In review",
 "pr": "https://github.com/...", "reason": "...", "digest": {"verdict": "pass", "review": "...", "pr": "..."}}
```

`event` は Status の名前(Backlog、Ready、In progress、In review、wait for merge、Blocked、Done)、`replan`、`slow`(2 回目からは `again` に前の回数)、
あなたを待っている `reminder`、レビュー待ちの PR の `checks failed`(`sha`、`checks`)と `checks passed`(既定の `[notify] events` には入れない)、
予算を超えた `over budget`(`reason` に何がどの予算を超えたか)、
再開の `resumed`(`stage` と `reason`。既定の `[notify] events` には入れない)、
利用の上限で止まった `limit`(`agent`、`stage`、`until`、`reason` にエージェントの言った 1 行。カードの Blocked が通知されるので、
既定の `[notify] events` には入れない)、
マージキューの `queued`、`updated`、`conflict-fix`、`ci-wait`、`ci-rerun`、`ci-rerun-result`、`no-runner`(この 3 つは既定の `[notify] events` には入れない)、
`local-ci-start`、`local-ci-passed`、`local-ci-failed`(同じく既定には入れない。`sha` はテストしたコミット、`tests` は落ちたテスト)、
`merged`、`conflict`、`reverted`、`base-unchecked`、オートパイロットの `autopilot`
(`action` は `ready` か `merge`)、マージしたあとの GitHub のブランチの `branch`(`action` は `deleted`、`kept`、`failed`。
既定の `[notify] events` には入れない)、片付けで変更を残した `cleanup`(`action` は `kept`、`reason` に残したもの。
既定の `[notify] events` には入れない)のどれかです。
`reverted` の `pr` は revert の PR(作れなかったときはなし)、`reason` に元の PR と落ちた実行のリンクが入ります。`conflict` と
`[merge] prefix` の `conflict-fix` には、1 回だけにする判定に使う `sha`(PR の先頭のコミット)が入ります。
`no-runner` と `base-unchecked` の `sha` は runner が付かなかったコミット、`pr` は元の PR です。
`ci-rerun` の `sha` は走らせ直したコミット、`tests` は落ちたジョブのログが名指しした落ちたテストの名前の列です(読めなければ書かない)。
`ci-rerun-result` は同じ `sha` と、`result`(`passed` か `failed again`)を持ちます。`task stats` の `flaky_tests` は、
`[--flaky-days]` 日(既定 30、`FLAKY_DAYS`)のうちの `ci-rerun` の `tests` を数えます。`id` と `sha` が同じ次の
`ci-rerun-result`(ファイルの順で、その `ci-rerun` のあと)が `passed` なら `passed_again` にも数えます(Blocked のあと
`task merge` でまた入れると、同じコミットで 2 回走らせ直すことがあるため)。`metrics.jsonl` に入れないのは、そこを読むものが実行を数えるためです。
Blocked の digest の `reason` は `## Blocked` の 1 行目だけで、エージェントが選択肢を書いたとき(`choices_of` が読めたとき)は
`choices`(`["1. ... (recommended)", "2. ..."]`)が入ります。読めない形(番号が飛ぶ、1 つだけ、4 つ以上、長すぎる、ほかの文が混じる)は
`choices` なしで、Issue と PR には `## Blocked` の全文が残ります。
空の欄は書きません。`digest` のキーは `DIGEST_KEYS` の順で、中身は [operations.md の「判断用の要点」](../operations.md#判断用の要点digest)。
`check`(レポートの `### How to check it yourself` の最初の手順)は、その節のないレポートでは入りません。task-rs の TUI
(`rust/src/tui.rs`)も詳細の欄に出します。

### 実行の集計(metrics.jsonl の 1 行)

`id`、`title`、`repo`、`agent`、`reviewer`、`started`、`finished`、`seconds`、`status`、`reviews`(判定の列)、
`review_scopes`(`reviews` と同じ順に、各レビューが読んだもの。`full` は PR の全部、`delta` は前の指摘とその後の変更だけ、`light` は文書だけの PR の Goal と差分)、
`retried`、`retries`(差し戻した回数)、`review_stop`(最後の `needs changes` を差し戻さなかった理由。`limit`、
`repeated`、`no change`、`not converging`、`few blocking`。差し戻さずに終われば空)、`review_mode`(最後のレビューの `agent` か
`goldfish`。レビューがなければ空)、`review_verdict`(Review 欄に入れた最後の判定。なければ空)、`blocked_by`(`balance` は残高の確認で止めた実行、`limit` は利用の上限で止まった実行、`change` と `change budget` は `task change` の確認と上限で止めた実行)、
`replan`(replanner が上限に当たったら `limit`)、`usage`(起動ごとのトークン、呼び出し、費用(pi の `cost`)、クレジット、モデル)、`files`、`added`、`removed`、
`resumed`(再開した段階の列。再開しなければ空)、`interrupted`(最後に止まった理由)。`relaunch` で再開した実行の
`started`、`seconds`、`reviews`、`usage` は、再開のあとの分だけです(前の `task _run` のメモリにあったため)。その場の再開の
起動は、`usage` に `agent, resumed` のような役で入ります。`goldfish` のレビューの起動は、視点の名前(`Goal Auditor`、
`Codebase Auditor`)の役で入ります。`delta` のレビューの起動は `re-reviewer`、`light` のレビューの起動は `light reviewer` の役で入ります。

`task review --no-write` の結果は `review-trials.jsonl` に 1 行ずつ入ります(`id`、`title`、`repo`、`reviewer`、`mode`、
`base`、`commit`、`finished`、`seconds`、`verdict`、`blocking`、`minor`、`usage`、`instructions`(`--instructions-file` の
パス。なければ空)、`sent`(`--sent-file` の指摘の数)、`setup`(`--setup` の有無))。実行ではないので metrics には入れません。

### Kiro の拡張がタスクの中身を読むところ

`kiro/board-extension/src/tabs.ts`(VS Code の API)と `src/inspect.ts`(ファイルと git)。何も書きません。
判断の画面は下の「Kiro の拡張の判断の画面」。

| タブ | URI | 読むもの | 見つからないとき |
|---|---|---|---|
| Goal | `taskhub-goal:/<id>/#<id> Goal · <repo>.md` | `board-cache.json` の `key[2]`(Issue のリポジトリ)の、番号が `<id>` の項目 | 知らせてタブを開かない(`task show <id> --full` を案内) |
| 変更 | `taskhub-diff:/<id>/{base,worktree}/<path>?<分かれ目のコミット>` | `runs/<id>.json` の `worktree` を git で。base は `runs/<id>.json` の `base` を `base_ref` と同じ決め方で | `runs/<id>.json` がない、worktree が消えた: 知らせて何もしない(別の checkout を使わない) |
| ログ | `taskhub-log:/<id>/#<id> Log · <repo>.log` | `runs/<id>.json` の `log`、なければ `state/logs/<id>.log`(片付けのあとも残る) | 「まだない」と書いて、できるまで待つ |

- タブの URI がタスクの番号を持つので、ボードで別のカードを選んでも、開いているタブの中身は変わりません
- 変更の一覧は `git diff --name-status <分かれ目>`(コミット済みと作業中)と `git ls-files --others --exclude-standard`(未追跡)。
  `git diff` は stat の古い index を読むと index を書き直す(`GIT_OPTIONAL_LOCKS=0` でも)ので、index を一時ファイルに写して
  `GIT_INDEX_FILE` で読ませます。`core.fsmonitor`、外部の diff、textconv は使わず、属性は空の tree から読ませて
  (`GIT_ATTR_SOURCE`)clean フィルタも動かしません。IDE の環境の `GIT_*` は渡しません
- 作業中の側は、worktree の外を指すシンボリックリンクの先を読みません。信頼していないワークスペースでは git を動かしません
- ログのタブは、タブがある間だけ `fs.watchFile`(1 秒ごと)で見ます(`tabGroups.onDidChangeTabs` で閉じたことを知る)。
  止めている間は中身を読み直しません。ログのコマンドを通らずに出てきたログのタブ(ウィンドウの復元など)は、
  `onDidChangeTabs`、拡張の起動、「追う」「止める」のときに見つけて、見はじめます

### Kiro の拡張の出来事のビュー

`kiro/board-extension/src/events.ts`(TreeView の `taskHub.events`)。ファイルもプロセスも自分では開かず、`extension.ts` の
`refresh` がボードのために読んだ `events.jsonl` の文字を受け取ります(`registerEvents` が返す関数)。描き直すのは、見張りが
変化を見つけたとき、1 分ごと、更新ボタンのときです。`task list` が失敗しても描きます。

| すること | 決まり |
|---|---|
| 読む | `readEvents`。mod と同じ `jsonLines` で 1 行ずつ読み、JSON でない行と、`id` か `event` のない行を飛ばす。順はファイルの後ろから(`time` では並べない)。前と同じ文字なら読み直さず、何分前かだけを描き直す |
| 全部のカード | 最新 50(`SHOWN`) |
| カードで絞る | `taskHub.events.only`(カードの右クリック。引数なしなら、コマンドパレットと同じくカードを選ばせる)。番号が同じものを、数を限らずに出す。ビューが見えていなければ `taskHub.events.focus` で開く。絞りはメモリだけで、カードがボードから消えても残る |
| 戻す | `taskHub.events.all`。ビューの上のボタンは、コンテキストキー `taskHub.eventsFiltered` が true の間だけ出る |
| 行 | 名前は `#<id> <event>`。アイコンはボードと同じ(`board.ts` の `statusIcon`)。行の id はファイルの中の順番なので、新しい行が来ても変わらない |
| 1 件もない | 行を出さず、`TreeView.message` に 1 行で書く |

### Kiro の拡張の判断の画面

`kiro/board-extension/src/decide.ts`(VS Code の API、WebviewPanel)、`src/report.ts`(`task show --json` の読み、
レポートの分け方、操作の決まり、チェック)、`src/page.ts`(HTML)、`src/task.ts`(`task` の子プロセス)、
`media/decide.js` と `media/decide.css`(画面の中)。設計は [designs/kiro-review-loop.md](designs/kiro-review-loop.md)。

| すること | 動かすもの | 決まり |
|---|---|---|
| 開く | `task show <id> --json --files`(`askShow`。古い `task` が終了コード 2 と `unknown flag --files` を返したら、`--files` なしでもう 1 回) | どの列のカードも、行を押すと開く(`TreeItem.command` の `taskHub.task.decide`、引数は番号)。判断できるカード(`decidable`: In review、wait for merge、Blocked。段階つきも)は行のボタン(`taskHub.card.decide`)とコマンドパレットからも。番号は数字だけ。タブは 1 つ(`decide.ts` の `tab`)で、別のカードを開くと中身と題が替わる(`show`)。同じカードを開き直すと読み直す。カードごとの文、送った回数、動いている操作、失敗の出力は `opened`(メモリの Map)に残る。操作が動いているカードを開くと、控えだけを出し、読まない。控えがあれば `task show` が答える前に描き、「21:04 に読んだもの · 読み直しています」の 1 行を出す(今日のものでなければ日付も)。なければボードのカードの欄と「読んでいます」(`notice`)。答えたら描き直す |
| 控え | `decide.ts` の `copies`(メモリの Map)と `read` | カードごとの、最後に読めた `task show --json --files` の中身と読んだ時刻。読みに始めた順の番号を付け、後から始めた読みの答えだけが置き換える。同じカードの読みが動いていれば、その答えを使う。ただし「読み直す」と操作のあとは、それより後に始めた読みだけを使う。操作が終わると(失敗でも)、そのとき最後に始めた読みの番号を `before` に残し、それ以前に始めた読み(`stale`)の答えは、控えにも画面にも入れず、開いていれば読み直す。読み直しが失敗しても消さず、同じ行に理由を出す。ボードからなくなったカードの控えは、画面が開いていなければ消す |
| 先読み | `boardRead`、`readAhead`。「開く」と同じ `task show` | `task list` が読めるたびに、判断できるカードが増えたか、Status が変わっていれば 1 回読む。先読みどうしは同時に 1 つで、ボードの並びの順。人が開いたときの読みは待たせない。控えを新しくするだけで、開いている画面は描き直さず、失敗も出さない。ボードが読めなかったときは何もしない |
| 描き直し | `page` の HTML を `webview.html` に入れ直す。`media/decide.js` の `save` と、読み込んだときの復元 | `setState` に、カードの番号、スクロールの位置、開いた節(`data-fold`)、コメント欄の文と選んだ範囲とフォーカス、今のチェックの項目、キーの一覧が開いているかを残す。戻すのは `data-card` が同じページだけ。今の項目は、レポート(`data-reported`)も同じときだけ。文は、送って空にした回数(`data-sent`)も同じときだけなので、送った文は戻らない。別のカードに替わったページは、前のカードの文を `draft` で拡張に渡し、位置を 1 にする。IDE は、位置が 0 の新しいページを、前のページの位置まで動かすため(`webview/browser/pre/index.html` の `setInitialScrollPosition`) |
| PR の大きさ | `report.ts` の `parsePrFiles`(`Shown.prFiles`)、`page.ts` の `sizeLines` と `fileList` | `pr_files` があれば、どの列でも見出しの下に `3 files, +120 −40` の 1 行と、畳んだ一覧(`data-fold="files"`)を出す。`truncated` なら、一覧が全部ではないことを 1 行で足す。`error` があれば理由の 1 行だけ。欄がない、数が読めないときは何も出さない。ファイルの名前は `esc` を通した文字で、Markdown にも HTML にもしない |
| 列ごとの中身 | `page.ts` の `partsOf`、`report.ts` の `shows`、`opensDecision` | 判断できるカードはレポート。Backlog は本文(`task show --json` の `body`)を先頭に出し、レポートがあればその下に。ほかの列は本文と、開いたコメント(最新のレポートも 1 つのコメント)だけ。見出しの `N more to decide`(`leftText`)は、判断できるカードと Backlog にだけ出し、ボードを読み直すと知らせ(`left`)で書き換える |
| レポートを分ける | `parseReport`(節は `report_parts` と同じ分け方。決まりどおりのレポートなら、task-gpui の `report.rs` の `parse` とも同じ) | `## Blocked`、`## Report` の `### Summary`、`### How to check it yourself`、`### Details`(知らない `###` と、Report の中の決まりにない `##` も Details へ。2 つ目の Summary なども Details に残す)、`## Please review` の一番上の項目と `Learning route:`、`## Automated review` の機械が読む 1 行(なければ `Verdict:` の行)、最後の `PR:` の行。コードの囲みの中の見出しは見出しにしない |
| チェック | globalState の `taskHub.ticks` | `{"<id>": {reported, ticked: [項目の文]}}`。`reported` が今のレポートの `createdAt` と同じものだけを付ける。付けると、そのカードの古いものを置き換える |
| 操作 | `argsOf`: `merge <id>`、`send-back <id> -`、`comment <id> -`、`start <id>`(もう一度。Backlog の承認(Ready)。ボードの行の始める)、`done <id>`(完了にする。ボードの行の取り消す) | `applies`: 承認は PR のある In review と Blocked、差し戻しは In review、wait for merge、Blocked、メモはどれでも、もう一度は Blocked、完了にするは PR のない In review、始める(画面では「承認(Ready)」)は Backlog、取り消すは Backlog と Blocked。モーダルで確かめる(メモのボタンだけは確かめない。キーの `m` は確かめる)。答えたあとの知らせ(`status`)には `focus` が付き、ページが `window.focus()` でフォーカスを取り戻す(VS Code は Webview の中のページまで戻さないことがあるため)。取り消すの確かめは、PR が残ることも言う(`prStays`。PR は押したときに `events.jsonl` から `prIn` が読む。`reverted` の `pr` は revert のものなので使わない)。`startNote` が `task start` の出力から、始まったか(`status: In progress`)、Ready のまま待っているかを言う。同じカードは確かめている間も動いている間も 1 つだけ(行の操作が動いているカードの画面でボタンを押すと、動かさずにそう出す)。文は標準入力で、差し戻しとメモは空なら動かさない |
| キー | `page.ts` の `KEYS`、`media/decide.js` の `keydown` と `DO` | 表は `KEYS` の 1 つだけ。1 行に、キーとすること(`do` と `arg`)、一覧の文、下の 1 行の語を持つ。`page` が、そのカードで何かが起きるキーだけに絞り(`rowsFor`)、`<dialog id="keys">` の `data-keys` に JSON で埋め、`?` の一覧と下の 1 行もそこから書く。`decide.js` は押されたキーを表で引き、拡張に知らせる(`act`、`tick`、`command`)か、画面の中で動く(`fold`、`item`、`box`、`scroll`、`keys`)。コメント欄の中、Ctrl・Alt・Cmd つき、`isComposing` では引かない。例外は Esc で、欄から出るか、一覧を閉じる。押しっぱなしで続くのは `item` と `scroll` だけ。Space は、ボタンなどにフォーカスがあればブラウザに任せる。一覧が開いている間は、Esc と `?` だけ。`act` は、ボタンが押せないとき(動いている間)は知らせず、知らせるときは `ask: true` を付ける。`f` は、変えたファイルの一覧があるときだけ。控えのないカードを待つ画面(`notice`)にもキーはない |
| 済んだあと | 次のカードの `task show --json --files`、ボードの読み直し(`task list`。操作のあとに始めたもの。`--max-age 0` は付けない。列が変われば `board-cache.stale` の印で、`task` が GitHub から読む) | 成功: 差し戻しとメモの文を消し、ボードの読み直しを待たずに `goOn` が次のカードへ進み、「✓ #492 承認: 済み」を 8 秒出す(`FLASH_MS`。タブが後ろにあれば通知でも)。次のカードは `nextToDecide`(task-gpui の `next_to_decide` と同じ)と `nextCard` が、操作を始めたときのボードの並びと、最後に読めたボードの Status から決める。いま動かしたカードは、操作のあとに始めたボードの読みが成功するまで、判断を待つカードに数えない(`moved`)。操作が動いているカード(`working`)も数えない。ほかになければタブを閉じ、`taskHub.board.show` でボードに戻り(タブが後ろにあったら、フォーカスを奪わないよう戻らない)、同じ 1 行を通知で出す。判断も承認もしないカード(Ready、In progress など)へのメモは、とどまって読み直す。失敗: `task` の出力を出し、文を残し、次へ進まない。タブが見えていなければ(`panel.visible`)通知でも出す。操作の途中でカードが替わっていたか、タブを閉じていたら、結果は通知だけ |

- 画面が読むのは同梱の `decide.js` と `decide.css` だけ(CSP の `script-src` は nonce)。Markdown は `markdown.api.render`
  (なければ `<pre>` の文字)で、その HTML からスクリプト、フォーム、枠、`on*` 属性、`javascript:` のリンクを除く(`clean`)
- 画面からの知らせ(`tick`、`draft`、`act`、`open`、`command`)は形を確かめてから使う。どれもページのカードの番号(`card`)を持ち、
  いまタブにあるカードと違えば捨てる(中身が替わったあとに届く、前のページのクリックのため)。`draft` だけは前のカードのものも残す。`open` は `https:` だけ、`command` は
  `goal`、`changes`、`log`、`reload`、`browser`(カードの PR、なければ Issue をブラウザで開く。`browserUrl`)だけ。`act` の `ask` が true なら、
  メモも確かめる
- 拡張は手元のファイルを書かない(書くのは `task`)。控えはメモリだけ。チェックは Kiro の globalState で、task-hub のファイルではない

## 6. 並行と所有

- 1 つのファイルを書くのは 1 者だけにします。`runs/<id>.json` は `launch` が作り、そのあとは `task _run` だけが
  書きます(同期は書かない。`slow` を 1 回だけにする判定も `events.jsonl` を見る)。ただし `relaunch` は、`launch_fix` と
  同じく、`launch_lock` を持って実行が生きていないことを確かめてから書きます(`resumes`、`resume_stage`、`resumed_at`、
  空の `pid`)。そのあとは、起動した `task _run` のうち、`launch_lock` を持って pid を書けた 1 つだけが書きます(`claim_run`)。マージキューも同じで、実行が
  生きていないときに `merge_worktree` か `launch_fix` が書き、そのあとは `task _fix` だけが書きます。`alive` は
  `_run <id>` と `_fix <id> <base>` のどちらも、そのタスクの実行と見なします
- `merge-queue.json` だけは `task merge` と同期の 2 者が書くので、読んで変えて書く間 `merge-queue.lock` を持ちます。
  キューを進めるのは `merge-queue.work.lock` を取れた 1 つの task-hub だけです
- 手元のテストは、キューの `local_ci` を `merge_step` の側だけが、`local-ci/<key>.json` を起動のあとは `task _local-ci` だけが
  書きます。止める合図は、キューの欄が変わることだけです(シグナルを送らないので、別のプロセスを止めない)
- JSON はすべて `write_atomic`(一時ファイルから置き換え。Windows は置き換えを試し直す)で書きます。読む側は
  古いか新しいかの完全なファイルだけを見ます
- 開始の道で読む手元の JSON(`runs/<id>.json`、`asked/<id>.json` など)は、読めない、壊れているときはないものとして
  扱います。1 つの壊れたファイルで、そのカードの開始を毎回止めません
- 追記のファイル(events、metrics)は 1 行ずつ書きます。書けなくても実行もコマンドも止めません
- 同じタスクの実行は 1 つだけです。プロセスが生きているタスク(`alive`)は、Status が何でも開始しません
- 同じマシンの 2 つの task-hub(`task watch` と `task start` など)が同じ Ready のカードを読んでも、開始するのは
  `launch_lock` を取った 1 つだけです。ロックは OS のファイルロック(POSIX は `flock`、Windows は `msvcrt.locking`)なので、
  持っていたプロセスが落ちても残りません。開始の失敗で Blocked にするまでロックを持ちます。止まった実行の再開も同じで、
  再開するのはロックを取った 1 つだけです
- 同じ worktree で 2 つのエージェントは動きません。`relaunch` は、残ったエージェントのグループ(`agent_pid`)を止めてから
  始めます。pid の使い回しは `ps -o etime` の開始時刻を `agent_started` と比べて避けます(5 秒より離れていれば別のプロセス)。
  止まらなければ再開せず Blocked にします
- カードを動かすのは GitHub、出来事を書くのは手元なので、その間で止まると、動いたのに誰も知りません。そこで `set_status` は、
  先に出来事を `moves/<id>.json` に書き、`moves/<id>.lock` を持ったまま動かし、`events.jsonl` に書いてから消します
  - 次の同期が、ロックの空いた `moves/` を **ボードを読む前に** 集め、読んだあとのボードと比べます
  - カードがその Status にあり、同じ出来事(番号、名前、時刻)がまだなければ、書いて通知もします。時刻は動かしたときのものです。
    動いていなければ捨てます
  - そのカードの実行が生きている間は待ちます。実行が自分でやり直すためです(`outlast`)
  - 記録の残る Done のカードは、今までどおり片付けの所が Done を書きます
  - 同期の前に、同じカードを別の Status に動かすときも、先に残りの出来事を書きます
  - `moves/` に書けなくても、カードは動かします
- キャッシュは正しさに関わりません。書けない、読めない、壊れているときは GitHub から読むだけです

### clone の設定のロック(`git_config`)

同じリポジトリの worktree は、1 つの clone の `.git/config` を共有します。git はこのファイルを書くとき、ロック
(`.git/config.lock`)が取れないと、待たずにすぐあきらめます。同じリポジトリの 2 枚が重なると、これが起きます。

clone の設定を書く git は、`git_config` を通します。ロックで断られたときだけ、少し待ってやり直します。

| 書く所 | git | ロックで断られた git の終わり方 |
|---|---|---|
| `ensure_worktree`、`merge_worktree` | `worktree add -B`(追跡先) | 0 以外。worktree はまだ作られていない |
| `push_branch`(`finish` の push の後) | `branch --set-upstream-to` | 0 以外。push は済んでいる |
| `cleanup` | `config --remove-section`(`branch -D` が節を残したときだけ) | 0 以外。`branch -D` のほうは、ブランチを消して 0 で終わる |
| `ensure_clone`(macOS) | `config core.precomposeunicode false` | 0 以外 |

- 待つのは `CONFIG_LOCK_SECONDS`(10 秒。テストは `TASK_CONFIG_LOCK_SECONDS`)までです。間隔は 0.05 秒から倍にして
  0.5 秒までです
- 上限を過ぎたときの扱いは、書く所で違います。開始なら git の言葉を理由に Blocked にします。`push_branch` なら、
  push は済んでいるので、ログに 1 行出して進みます。`cleanup` なら、使わない節が残るだけなので進みます
- ロックのファイルは消しません。動いている別の git のものかもしれないためです
- ほかの理由の失敗(`Permission denied`、`index.lock` など)はやり直しません。見分けるのは git の文(`CONFIG_LOCKED`)
  なので、`LANGUAGE=C` を渡して英語にします
- task-hub のロックで順番に並べないのは、同じ設定を、エージェントと人も worktree の中の git で書くためです。
  `worktree add` は checkout も行うので、ロックを持つと、その間ほかのカードも待たせます
- `finish` は `push -u` を使いません。`push -u` は毎回設定を書き、ロックで断られても 0 で終わります。追跡先は base の
  ままになります。`push_branch` は push だけを行い、追跡先が違うときだけ書きます。やり直しに push は入りません
- `worktree add --detach`、`worktree remove`、`worktree prune`、`fetch`、`remote set-head`、`commit` は、clone の設定を
  書きません(git 2.50.1 で、ロックを置いて確かめた)

## 7. 外部の呼び出し

| 呼び出し | API | 費用 | いつ |
|---|---|---|---|
| `PROJECT_QUERY`(Project の id と欄) | GraphQL | 1 | コマンドごと(`task list` と、開いているカードの `task show` は 1 時間取っておく) |
| `ITEMS_QUERY`(カード) | GraphQL | 100 枚ごとに 1 | 同期ごと、キャッシュが古い `task list` と `task show`、開いているカードにない `task show`(Done も読む) |
| `project item-edit`(Status、欄) | GraphQL(gh) | 1 前後 | Status を変えるとき |
| `MOVE_TO_TOP` | GraphQL | 1 | Status を変えるとき |
| `ARCHIVE_ITEM` | GraphQL | 1 枚ごとに 1 | 100 枚を超えたとき |
| `ADD_BLOCKED_BY` | GraphQL | 1 | `task new --blocked-by` |
| `gh run list`(既定のブランチの 20 件) | REST | 1 回 | `[triggers] ci` のリポジトリごと、5 分に 1 回まで |
| `gh repo view`(既定のブランチ) | GraphQL(gh) | 1 前後 | `[triggers] ci` のリポジトリごと、1 日 1 回 |
| `gh issue list`(割り当て、ラベル) | GraphQL(gh) | 1 前後 | `[triggers] issues` のリポジトリごとに 1〜2、5 分に 1 回まで |
| PR がマージ済みか | REST | 1 回 | In review と wait for merge のカードごと、同期ごと |
| マージしたあとのブランチ(`delete_merged_branch`): PR(呼び出し元が持っていなければ)、`git/ref/heads/task/<id>`、`pulls?base=task/<id>&state=open`、`DELETE git/refs/heads/task/<id>` | REST | 2〜4 回 | マージ済みの PR のカードを Done にするときだけ(1 枚に 1 回)。ブランチがもうなければ 1〜2 回 |
| 片付けの前のコミットの確認(`unpushed`): `gh api repos/<repo>/commits/<sha>` | REST | 1〜2 回 | 片付けるカードに、手元のほかのどこにもないコミットがあるときだけ。残っている間は確認ごと |
| リポジトリの設定(`gh api repos/<repo>` の `delete_branch_on_merge`) | REST | 1 回 | In review、wait for merge のカードと `[autopilot]` のリポジトリごと、1 日 1 回 |
| 人のコメント(`human_comments`): Issue のコメント、PR の会話のコメント、レビュー、行へのコメント | REST | Issue に 1 回、手元の記録に PR があれば 3 回 | 再実行の開始ごと(初めての実行と毎分の同期では呼ばない) |
| `task change` の約束(`gh issue view`) | GraphQL(gh) | 1 回 | 開いているカードのある約束ごと、同期ごと。約束のカードの、実行の始まりに 1 回、エージェントの起動ごと、実行の終わりに 1〜2 回。カードがなければ 0 |
| `task change` の相手の PR(PR、コメント、レビュー) | REST | 1〜4 回 | C と B の門(先の PR がマージ済みか)は、待っている間の同期ごと。相手の返事(`change_said`)は PR の `updated_at` が動いたときだけ、4 回と Issue 1 回。取り消しの確認は REST ではなく `git fetch` で、今から始まるカードがあるときと `clean` のときだけ。コメントとレビューは、催促の日と知らせる日にだけ |
| マージキューに入れるときの、カードのラベル(`never_merged`) | GraphQL(gh) | 1 回 | `task merge`、Merge ボタン、autopilot が PR をキューに入れるときだけ。A と C は、ラベルの代わりに約束を読む(マージまで同期ごとに 1 回) |
| `task change start` のカード探し(`gh issue list --label task-hub-change`、ラベル、id) | GraphQL(gh) | カードの数 + 3 前後 | `task change start` のとき |
| 本人の名前(`signed_in`: `gh api user`) | REST | 1 回 | 前回の実行より後のコメントがある再実行の開始だけ。task-hub 自身のコメントしかなければ呼ばない |
| `task comment`、`task send-back` の `gh issue comment` | gh(GraphQL) | コマンド 1 回につき ボードの読み 1 + コメント 1。send-back は Status と開始の分(`task start` と同じ) | 人がコマンドを動かしたときだけ。毎分の同期は GitHub のコメントを読まない |
| Issue の作成、コメント、閉じる、PR の作成と更新 | `gh issue`、`gh pr`(gh の中で GraphQL) | gh 任せ(測っていない) | 登録、実行の終わり。research のカード(`task new --research`、`[triggers] drift_report`)は作る前に `gh label create --force` も |
| `git fetch`、`push` | git | - | 開始、終わり |
| `git worktree add -B`、`branch --set-upstream-to`、`config`(clone の設定を書く。`git_config`) | git(手元だけ) | - | 開始、マージキューが worktree を作るとき、最初の push の後、片付けで節が残ったとき。設定のロックで断られたときだけ、10 秒までやり直す(6 の「clone の設定のロック」) |
| マージキュー: `gh pr view --json ...mergeable,mergeStateStatus`、`gh pr checks --json name,bucket,link`(`[merge] checks = required` なら `--required`)、`gh pr merge --merge --match-head-commit`、`gh run rerun <run id> --failed --repo <repo>`(落ちたチェックの run。コミットごとに 1 回)、`gh api repos/<repo>/actions/jobs/<job id>/logs`(落ちたジョブのログ。走らせ直すときだけ)、`gh api repos/<repo>/check-runs/<job id>/annotations`(cancel のチェックごとに 1 回)、`git fetch`、`merge`、`push`。`<repo>.local_ci` があれば `gh api repos/<repo>/git/ref/heads/<base>`(手元のテストの間は 1 分に 1 回)、始めるとき `gh api repos/<repo>/pulls/<n>` と `user`、終わったら PR のコメントの読みと `gh pr comment`(1 回ずつ) | gh(GraphQL、`run rerun` とジョブのログは REST)、git | キューのあるリポジトリごとに 1 分に GraphQL 2 前後(キューが空なら 0)。マージ 1 回につき 1。走らせ直しは落ちた run ごとに REST 1、落ちたジョブごとに REST 1 | `[merge] queue = on` の同期ごと。`conflict` の判定はマージの確認の REST の結果を使うので増えない |
| revert: マージのあとの `gh pr view --json mergeCommit`、`gh run list --commit <sha>`(落ちたら直前のコミットにも 1 回)、`gh api repos/<repo>/actions/runs/<run id>/attempts/<n>/jobs`(`failure` の実行の attempt ごとに 1 回)、`gh run rerun --failed`(runner が付かなかったとき、run ごとに 3 回まで)、`gh run list --branch <base>`(止めたリポジトリ)、作るときだけ `gh pr list --head`、`git fetch`、`revert`、`push`(新しいブランチ)、`gh pr create`、`gh issue comment` | gh(REST)、git | マージごとに 1 + 見ている間 1 分に 1。止めたリポジトリごとに 1 分に 1 | `[merge] revert = on`(既定)のとき、マージのあと `ci_minutes` まで。`resume = ack` なら止めたリポジトリは読まない |
| チームの `PROJECT_QUERY`、`gh issue create`、`gh issue comment`(task-hub のコメントの数)、`gh project item-add`、`item-edit`(Status と既定の欄の数)、個人の Issue へのコメント、開いている PR があれば `gh pr view` と `gh pr edit` | GraphQL、gh | 1 回あたり GraphQL 1 + 内容を作る要求が数回 | `task share` だけ。watch と実行の呼び出しは増えない |
| つないだタスクの写し(4.6): `TEAM_CARD_QUERY`、列が変わるときだけ `item-edit`、`gh issue edit`、`gh issue comment`、`gh issue close` | GraphQL、gh | Status の変化 1 回につき GraphQL 1 + mutation 0〜1。開始ごとに `issue edit` 1、task-hub のコメントごとに 1、閉じるとき 1 | つないだタスクの Status が変わるとき、開始、コメント、閉じるときだけ。つなぎ先は読み直さない。つないでいないタスクと、動かないタスクの毎分の同期では呼ばない |
| Issue のコメント(task-rs の `COMMENTS_QUERY`、`comments(last: 100)`) | GraphQL(query だけ) | 1 前後(推測) | 人が `task-rs tui` で判断の画面か Issue を開いたとき 1 回、そこで `f` を押したとき |
| PR の大きさ(task-rs の `fetch_pr_diff`): `gh pr view <PR の URL> --json files,additions,deletions,changedFiles` | GraphQL(gh。読むだけ) | 1 前後(推測)。ファイルは 100 個まで | 人が `task-rs tui` で PR のあるカードの判断の画面を開いたとき 1 回、レポートが別の PR を指したとき、そこで `f` を押したとき。別のスレッドで読み、画面は待たない |
| `task merge <id>`、`task start <id>`、`task send-back <id> -`、`task comment <id> -`(task-rs の判断の画面。`comment` は Issue の表示からも。`rust/src/actions.rs` の `run`) | 子プロセス。自分のプロセスグループで動かすので、ターミナルを閉じても最後まで動く。標準入力は、差し戻しとメモでは文、ほかは空。文と出力は、名前を消した一時ファイル(読めるのは本人だけ)で受け渡す。5 分で止める(グループに TERM、2 秒後に KILL)。動かす `task` は `TASK_RS_TASK`、なければ PATH の `task` | それぞれのコマンドと同じ。成功したらボードの読み直し(task-rs の `fetch`: `ITEMS_QUERY` と、1 時間より古ければ `PROJECT_QUERY`)を 1 回。失敗したときとメモのあとは Issue のコメントを 1 回 | 人が `a`、`s`、`m` を押し、`y` で確かめたときだけ。一度に 1 つ |
| `herdr pane split`、`pane run`(task-rs の `open_in_herdr_pane`)、`$REX_BIN_DIR/rex --autostart=false split -b $REX_BLOCK --ratio 40 -- <自分> tui`(`open_in_rex_block`。`rust/src/tui.rs`) | 子プロセス。失敗したらやり直さずにエラーで終わる。`rex` は、答えないサーバーを自分の既定の 10 秒であきらめる | - | 端末のないところ(エージェント)から `task-rs tui` を起動したとき 1 回。`HERDR_PANE_ID` があれば herdr、なければ `REX_BLOCK` で Rex。`TASK_HERDR=0`、`TASK_REX=0` でそれぞれ使わない。`--frames` では開かない |
| `task-rs tui --frames`(`rust/src/tui/frames.rs` の `run`、`serve`) | 標準入力と標準出力で、1 行 1 つの JSON。形式は [rust/README.md](../../rust/README.md#the-screen-for-another-program---frames)、版は `VERSION`。描くのは `App::draw`(メモリの上の画面)、キー、クリック、貼り付けは `App::take` で、端末の `main_loop` と同じ関数。書くのは別のスレッド(`Output`)で、書き終えた画面の番号を `Said::Written` で返す。画面のほかに、カードへの移動(`select`、`open`。`App::go`)と、一覧と開いているカードの中身の問い合わせ(`cards`、`detail`)にも答える。確かめの画面が書き終わるまで、`serve` はキー、クリック、貼り付けを捨てる(`Input::sees`)。`gh`、`git`、`task open` は `rust/src/children.rs` の `output` が自分のプロセスグループで動かし、終わるときに `stop` が TERM、残れば 0.5 秒後に KILL で止める | `task-rs tui` と同じ | 別のプログラム(Rex の block)が起動したとき。標準入力が閉じるか `end` の行が来たら終わる。操作の `task` が動いていれば、その終わりを待つ |
| Rex の block の `task-rs tui --frames` と `/bin/cat`(`rex/init.lua` の `look_after_programs`) | 子プロセス(`rex.exec.start`)。Rex は、始めたコールバックが終わるとプログラムを止め、`rex.after` のコールバックを 1 つずつしか動かさない。そこで全部の block の task-rs を 1 つのコールバックが始め、終わりまで残る。待つ間は `cat` 1 つの終わりを待ち、仕事が来たら `wake_up` がその標準入力を閉じて起こす(コールバックが使える CPU が合わせて 1 秒なので、繰り返し見に行かない)。Rex の既定の 30 秒の期限は外す | `task-rs tui` と同じ | block を開いたとき、task-rs が 1 つ。`cat` は Rex のサーバーに 1 つ。block を閉じると、task-rs の標準入力を閉じる(`let_go`)。落ちても自動では始め直さず、`r` を待つ |
| `task list`(Kiro の拡張) | 子プロセス(`src/task.ts` の `execTask`)。Mac は `~/.local/bin/task`、Windows は `~\.local\bin\task.cmd` を `cmd.exe` で(Node は .cmd をシェルなしで動かせない。引数は `list` と `--max-age 0` だけ) | `task list` と同じ。`board-cache.stale` が変わったあとは、開いているカードを 1 回読む(窓がいくつあっても 1 つだけ) | `board-cache.json`、`board-cache.stale`、`events.jsonl`、`runs/` の更新時刻が変わったとき(`src/extension.ts` の `watchFiles` が 1 秒ごとに stat だけで見る)、1 分ごと、操作が済んだあと、更新ボタン(これだけ `--max-age 0`)。同時に 1 つ。動いている間に変わったら、終わったあと 1 回だけ。動いている間に更新ボタンが押されたら、その 1 回が `--max-age 0` になる |
| `task show <id> --json --files`(Kiro の拡張の判断の画面。古い `task` なら `--files` なしでもう 1 回) | 同じ子プロセス。1 回を 60 秒で止める | `task show` と同じ。PR があれば、下の `gh pr view` も 1 回。開いているカードで、キャッシュが新しければ `issue()` の `gh issue view` 1 回だけ。古ければ開いているカードの読み(`ITEMS_QUERY`)を足す。開いているカードになければ(Done など)Project と、Done を含む全部のカードも読む | 判断できるカードが増えたか Status が変わったとき(先読み。窓ごとに 1 枚 1 回、同時に 1 つ)、人が判断の画面を開いたとき、「読み直す」、操作が済んだあと(次のカード。とどまるときは同じカード) |
| PR の大きさ(`task show <id> --json --files` の `pr_diff`): `gh pr view <PR の URL> --json files,additions,deletions,changedFiles` | GraphQL(gh。読むだけ) | 1 前後(推測)。ファイルは 100 個までで、PR のファイルがそれより多ければ `truncated` が true | `--files` を付けたときだけ 1 回。PR はカードの `pr`(このマシンの実行の記録)、なければレポートの最後の `PR:` の行。カードの `pr` があれば、`gh issue view` と同時に別のスレッドで読む。なければ Issue を読んだあと。PR がなければ呼ばず、欄もない。10 秒(`PR_SECONDS`)で止め、理由を `pr_files.error` に入れる。呼ぶのは Kiro の拡張の判断の画面(上の行) |
| `task merge <id>`、`task send-back <id> -`、`task comment <id> -`、`task start <id>`、`task done <id>`(Kiro の拡張の判断の画面とボードの行) | 同じ子プロセス。文は標準入力。5 分で止める | それぞれのコマンドと同じ。済んだらボードの読み直し(`task list`。`--max-age 0` は付けない)と、次のカードの `task show --json --files` を 1 回ずつ | 人がボタンかキーで操作したときだけ(メモのボタンのほかは確かめてから) |
| ボードの拡張の更新と、かんたんセットアップでの追加(`kiro_extension_run`): IDE の CLI の `--list-extensions --show-versions`、古ければ(`--install-missing` では、記録がなく拡張のない Kiro も) `gh release download <tag> -p task-hub-board-<版>.vsix` と `--install-extension <vsix> --force` | 子プロセス(`ide_clis` が PATH の `kiro`、`code` と、Mac のアプリの中、Windows の `%LOCALAPPDATA%\Programs` から IDE ごとに 1 つ)。1 回 120 秒で止める | GitHub はリリースのファイルの読み 1 回(gh。拡張が古い IDE があるときだけ)。API の点数は使わない | `task update`、インストーラの 9 の段階 |
| `git merge-base`、`diff`、`ls-files`、`cat-file` など(読むだけ) | git(Kiro の拡張。`src/inspect.ts` の `READ_ONLY` だけ、index の写しで) | - | 人が変更のタブを開いたとき |
| エージェントの CLI(`[agents]` のコマンド) | 子プロセス(自分のプロセスグループ。stdout と stderr を 1 行ずつ読む) | エージェント側の課金 | 実行ごと(agent、retry、reviewer、replanner)。`[runner] review_mode = goldfish` ではレビューごとに視点の数(既定 2 体、順に)。差し戻しの後の `re_review = delta` のレビューは、どちらでも 1 体。文書だけの PR の `light_review = docs` のレビューも、どちらでも 1 体。`task check` ごとに Goldfish 5 体(批評の 3 体は同時に) |
| `task check` の書き込み: `gh issue comment`、`gh project item-edit`(Pre-start check 欄。blocked は `--clear`)、欄がなければボードの読み直しと `gh project field-create` を 1 回ずつ | gh(GraphQL) | 判定ごとに 2。欄を作るときは 4 | `task check` だけ(`--no-write` は 0) |
| Review 欄(`set_review`): `gh project item-edit`(判定、レビューがなければ `--clear`)、欄がなければボードの読み直しと `gh project field-create` を 1 回ずつ。`ITEMS_QUERY` は欄があるときだけ `review` も読む(同じ呼び出し) | gh(GraphQL) | 実行の終わりに 1。欄を作るときは 3。欄がなくレビューもない実行は 0 | `finish` ごと |
| `readiness_gate` の `gh issue view`(本文、ラベル、コメント) | gh(GraphQL) | 1 回 | `[runner] pre_start_check` が `warn`(既定)か `require` で、Ready のカード(と `[autopilot]` の Backlog のカード)の Goal かカードが前に読んだときから変わったときだけ。`off` では 0 |
| 再開のエージェント(`[resume]` のコマンド、組み込みの `pi` と `claude` は `DEFAULT_RESUME`、なければ `[agents]`) | 同上。`{session}` で前の会話を続ける(pi は `--session-id`、claude は `--resume`) | 元のプロンプト(数 KB)を 1 回送り直す。会話を続けると、前の会話もモデルに送る(pi 1.4.0 では cache の読み込みになった) | 再開ごと(1 実行に 1 回まで) |
| B の実行役のモデル(`durable/`、既定は `openai-codex/gpt-6-luna`、thinking `medium`) | pi-ai の `openai-codex` provider。pi の `auth.json` を読むだけ(`CredentialStore` の `modify` を断るので、切れかけたトークンは更新せず理由つきで 1 で終わる) | ChatGPT のサブスクリプション。再開では元のプロンプトを送り直さず、SQLite の会話から続ける | エージェントのターンごと |
| `ps -p <pid> -o etime=`、`ps -A -o pgid=,stat=`(`stop_left_agent`) | 子プロセス。GitHub は 0 | - | 落ちた実行を片付けるとき(`stop_left`、`relaunch`、`cleanup`)、`agent_pid` が残っていれば |
| `powershell.exe -Command Get-CimInstance Win32_Process ...`(Windows だけ。`windows_children`) | 子プロセス。GitHub は 0 | - | 同じとき、段階が残っていれば |
| `[balance]` のコマンド(Goal に `paid api:` があるときだけ) | 子プロセス(`sh -c`、自分のプロセスグループ。`[sandbox]` では `as_agent`)。60 秒で終わらなければグループごと止める | API 側(確かめ方による) | 最初から始める実行ごと、名前ごとに 1 回 |
| Rex の CLI(`RexDisplay.rex`): `whoami`、`ls`、`window new`、`session inspect`、`block close`、`client ls`、`block call ... program_status` | 子プロセス。いつも `--autostart=false`(サーバーを自分で起こさない)と `--timeout 5s` を付け、返らなければ 10 秒で切る。`whoami` のほかは `-S` でサーバーを名指しする(`REX_SERVER` の相手がいないと、Rex は黙って既定のサーバーにつなぐため) | - | Rex のペインでの `task new` と、記録のないカードの `task start` で 2 回(`whoami`、`ls`)。Rex で頼んだカードの開始で 2 回(`ls`、`window new`)、タブを閉じるとき(Done、次の開始)に 2 回(`session inspect`、`block close`)。Rex のタブがあるカードの Blocked と In review の通知で 1 回(`client ls`)。アプリがつながっていれば、`program_status` を 0.1 秒おきに 3 秒まで(ふつうは数回)。頼んだ場所の記録がないカードの開始で 4 回(`whoami`、`ls`、`client ls`、`window new`)。`rex` がなければ 0 回、Rex が動いていなければ 1 回。herdr で頼んだカードの開始は 0 回 |
| 通知(herdr、`osascript`、PowerShell のトースト、`notify-send`) | 切り離した子プロセス(待たない) | - | `notify`、`[notify] events` に入っている出来事ごと。Rex のアプリが同じ通知を出したときは 0 回(`told_in_display`) |
| ntfy の購読(`task intake`) | `urllib` で `GET <サーバー>/<[intake] topic>/json?since=...` を開いたまま、1 行ずつ読む(トークンは `[notify] ntfy_token`。120 秒何も来なければ切ってつなぎ直す。失敗のあとは 5 秒から倍にして 300 秒まで待つ) | ntfy 側。GitHub は文ごとに `task new` と同じ | 常駐のあいだずっと |
| ntfy への送信(`[notify] ntfy` があるときだけ) | 切り離した `python -I -c NTFY_POST` が `urllib` で JSON を POST(`ntfy_post` が作る。10 秒で切る)。`finish` が push した In review の出来事には `sha` が付き、`task intake` を設定していれば `review_actions` が `actions`(ntfy のボタン)を足す | ntfy 側(ntfy.sh は無料の範囲で回数の上限あり) | 上と同じ出来事ごと、このマシンの通知に加えて |
| 毎日のまとめの ntfy への送信(`[digest] at` と `[notify] ntfy` があるときだけ) | 上と同じ(`daily_digest` が `ntfy_send` で) | 同上 | `task watch` が 1 日 1 回、`[digest] at` を過ぎた最初の確認で |
| ボタンの文(`task intake`) | `gh pr view`(PR の今の先頭のコミット)、Merge は `cmd_merge` と同じ呼び出し、Reject は `gh pr close --comment`、`gh issue comment`、Status | ボタン 1 回につき ボードの読み 1 + GraphQL 1 + 操作の分 | 人がボタンを押したときだけ。合わないトークン、使ったトークンは GitHub を呼ばない |
| `sudo -n -u <user> -H -D <dir> --`(`[sandbox] mode = user` のときだけ) | エージェントの CLI、`[check]`、`[setup]`、clone と worktree への git、そこのファイルの読み書き(`as_agent`)。開始の前に `check_sandbox` が共有のフォルダに書けるかを試す | - | エージェントの起動ごと、git ごと |
| `ps -A -o pid=,ppid=,pgid=,stat=,time=,comm=`(Windows にはない) | `agent_descendants`: watchdog がエージェントの子孫と CPU 時間を読む | - | エージェントの出力が 45 分近く途切れている間だけ、60 秒ごと |
| `gh api repos/<repo>/compare/<base>...<branch>`(`[sandbox] mode = user` のときだけ) | `branch_compare`: 専用ユーザーが push したあと、先に進んでいるか(`ahead_by`)と PR の大きさ(`files`)を GitHub から読む | REST 1 回 | 実行の終わりに 2 回 |

GraphQL は 1 時間 5000 ポイント、REST は 1 時間 5000 回です(アカウント全体で共有)。

落ちたテストの名前(`failed_tests`)は、`macos-test-evidence` の成果物ではなく、ジョブのログから読みます。理由は次のとおりです。

- どのリポジトリでも使える。マージキューは task-hub 以外のリポジトリの PR もマージする。成果物の名前と中身は task-hub の
  CI だけの決まりで、ほかのリポジトリにはない。ジョブのログは GitHub Actions のジョブならどれにもある
- 呼び出しが少ない。ログは、落ちたチェックの `link` にある job id から REST 1 回で読める。成果物は、run の成果物の一覧を
  読み、zip を取ってきて展開する(2 回とファイル)
- 落ちたときだけ呼ぶ。チェックが通った PR では読まない。走らせ直すときに、落ちたジョブごとに 1 回だけ読む
  (走らせ直しが断られて Blocked にするとき、2 回目に落ちたときは読まない)

ログには色などの制御文字が入ることがあり、gh 2.101 は `--allow-escape-sequences` なしだと終了コード 1 で読ませません。
そのため `failed_tests` は `gh api --allow-escape-sequences` で読み(制御文字は `test_names` が消す)、このフラグを知らない
古い gh(エラーにフラグの名前が出る)では、フラグなしで呼び直します。

ログはテストの出力の形に頼ります(`FAILED_TEST`。形は [usage.md](../usage.md#ときどき落ちるテストtask-stats-の-flaky_tests))。
読めないときも、走らせ直しは変えません。

組み込みのエージェントは、手順ごとに JSON の 1 行を出すフラグ付きで動きます。`agent_process` は、コマンド(プロンプトは
見ない)からどの CLI の JSON かを `step_format` で決め、`STEPS` のクラス(`Steps` の子)で 1 行ずつ直します。
どれでもなければ `Steps` そのもので、出力をそのまま書きます。

| `step_format` | コマンドの条件 | クラス | 確かめた版 |
|---|---|---|---|
| `claude` | `--output-format stream-json`(kiro-cli でない) | `ClaudeSteps`(`stream_json_lines`) | claude 2.1.296 |
| `codex` | `codex`、`exec`、`--json` | `CodexSteps` | codex-cli 0.160.0 |
| `pi` | `pi`、`--mode json` | `PiSteps` | pi 1.1.0、1.4.0 |
| `kiro` | `kiro-cli`、`--output-format stream-json` | `KiroSteps` | kiro-cli 2.28.0 |

- ツールの呼び出しは `· <名前>: <入力の 1 つ>`(`tool_step`。パスは worktree からの相対、`shown_path`)。
  - claude: `assistant` の `tool_use`。
  - codex: `item.started` の項目(`command_execution` は `shell` で、`/bin/zsh -lc '...'` の中のコマンド(`unwrapped`)、
    `file_change` は `apply_patch` とパス、`mcp_tool_call` は `<server>.<tool>`)。
  - pi: `tool_execution_start`。
  - kiro: `sessionUpdate` の `tool_call`(`_meta.kiro.toolName`。`execute` でなければ `rawInput.command` は使わない)。
- エージェントの文は先頭の 1 行(`first_line`)。最後の結果は全文。
  - claude: `assistant` の `text` が 1 行、`result` の `result` が全文。
  - codex: `agent_message` を次の項目まで持ち、次の項目が来たら 1 行、`turn.completed` で全文。
  - pi: ツールを呼ぶ `message_end` の文が 1 行。`agent_end` の最後のメッセージは持つだけで、`willRetry` なら持たない。
    `agent_settled` か出力が閉じたときに、持っているものを全文で書く。pi は context overflow や `length` で
    止まった後に compact して続けることがある。そのときは次の `agent_start` で、持っていたものを 1 行にする
    (`error` なら書かない)。失敗かどうかも、最後に持っているメッセージの `stopReason` で決める。
  - kiro: `agent_message_chunk` をためて、`tool_call` で 1 行、`runFinished` で全文。
- pi 1.4.0 の `--mode json` は 1.1.0 と同じ出来事で、`PiSteps` は同じに直す(本物の出力で確かめた)。違いは、最初に
  `role: system` の `message_start` と `message_end` が出る(assistant でないので書かない)ことと、`message_update` に
  `usage` が付くことだけ。`--session-id` の初回は stderr に `Warning: No project session found with id ...` が出る
  (JSON でない行なのでそのまま書く)。
- pi 1.4.0 の `--session-id` の動き(本物で確かめた): その ID の会話がなければ作り、あれば読んで続ける。会話は
  `~/.pi/agent/sessions/--<cwd の / を - にしたもの>--/<時刻>_<id>.jsonl`。kill -9 で終わっていないツールの呼び出しは、
  結果のないまま記録に残り、次の起動で pi-ai が `No result provided`(`isError`)の結果を補ってモデルに送る。
  使った量は、記録の assistant のメッセージの `usage`(`input`、`output`、`cacheRead`、`cacheWrite`、`reasoning`、
  `totalTokens`、`cost`)と `model`、`provider`。`agent_usage` の `pi_usage` が読む(見出しの `cwd`、行の `timestamp`。
  `type: usage` の行と、圧縮の要約の `usage` も数える。ディレクトリ名の規則には頼らない)。
- pi 1.4.0 の `bash` ツールのコマンドは自分のプロセスグループで動く。エージェントのグループを止めても(`stop_group`、
  `stop_left_agent`)そのコマンドは残り、親が launchd に替わって最後まで動く(本物で確かめた)。Claude Code 2.1.310 の
  `Bash` も同じ(`detached: true`、本物で確かめた)。task-hub は pi の `bash` を `pi/task-groups.ts`(同じ名前のツールで
  置き換え、`shellPath` を `worker/group-shell` にする。`session_start` で登録し、ほかの拡張の `bash` があれば何もしない。
  pi の設定は `pi.getSettings()` で読むだけ。`shellPath` の `~/` と `file://` は pi と同じく `pi/shell-path.ts` で
  パスにしてから `TASK_HUB_SHELL` に入れる)で、Claude Code の `Bash` を
  `CLAUDE_CODE_SHELL_PREFIX`(コマンドの文字列を `<prefix> '<コマンド>'` の形で渡す)で、`group-shell` に通す(2 章)。
- B の実行役(`durable/`)は `step_format` が None(`Steps` そのもの)で、自分で `· <名前>: <入力の 1 つ>` と文の 1 行、
  最後の答えの全文をテキストで出す。Pi Durable 1.4.0 の `NodeExecutionEnv` も bash のコマンドを自分のプロセスグループで
  動かす(`detached`)ので、実行役はシェルを `durable/scripts/group-shell` にして、そのグループを `.task-durable/<session>.groups`
  に残す。同じ `{session}` の次の起動が、続ける前にそれを止める(task-hub の `stop_group` は届かないため)。
  止めるのは先頭の開始時刻が記録と同じグループだけで、別のプロセスに渡った古い番号は止めない。
- 失敗: claude は `== claude ended with <subtype>`、codex は `ERROR: <message>`(`error` と `turn.failed` の同じ文は 1 回)、
  pi は `== pi ended with <stopReason>: <errorMessage>`、kiro は `== kiro ended with an error: <message>`。
  pi の `--mode json` は失敗でも 0 で終わる(`pi -p` は 1)ので、`Steps.failed` が立ったら `agent_process` は 1 を返す。
- 書かないもの: ツールの結果(claude の `user`、codex の `item.completed` のコマンドの出力、pi の `tool_execution_end`、
  kiro の `tool_call_update`)、考えたこと(`thinking`、`reasoning`、`agent_thought_chunk`)、途中の差分(`stream_event`、
  `message_update`、`agent_message_chunk` そのもの)、セッションの情報(`system`、`session`、`metadata` など)。
- JSON でない行(stderr の警告など)はそのまま、知らない種類や形の JSON は `LOG_LINE_MAX` 字に切って書く。
- 出力が終わったときにまだ持っている文(codex、pi、kiro)は全文で書く(`Steps.end`)。
- `agent_process` は `Steps.read` と `Steps.close` を呼ぶ。中の `lines` と `end` がどんな例外を出しても、run は続く。
  `lines` ならその行を `LOG_LINE_MAX` 字に切って書き、`end` なら `== cannot show the end of the agent's output (...)`
  を書く。ログの見せ方のせいで、エージェントの作業が push されないことはない。

使った量はこの出力からは読まず、今までどおり `agent_usage` が手元の記録から読みます(kiro の stream-json の実行も、
v2 のセッションのファイルに残ることを 2.28.0 で確かめた)。

### 返事のない呼び出しの時間制限(`NET_SECONDS`)

GitHub と話す呼び出しは `run(..., timeout=)` で時間を区切ります。スリープと復帰のあとで接続が消えると、`gh` は返事を
待ち続け、`task watch` は生きたまま止まって、launchd も再起動しないためです。`run()` 全体には付けません(`[setup]`、
エージェント、レビュアーは長くかかってよい)。

- 秒数は `NET_SECONDS`(既定 120。テストは `TASK_NET_SECONDS` で短くする)。CI のログの取得や大きな push のような
  長い正常な呼び出しを切らず、止まった watch が 1 回の確認で戻ってくる長さにした。`git clone` だけは 5 倍(`git_wait`)
- `task show --json --files` の `gh pr view` だけは `PR_SECONDS`(10 秒。テストは `TASK_PR_SECONDS`)で止めます。PR の大きさは
  おまけなので、拡張が `task show` を止める 60 秒より前にあきらめて、カードを出すためです。理由は `pr_files.error` に入ります
- 時間切れは、子と、その子が起こしたプロセスをまとめて止め(`kill_call`。`start_new_session` の組、Windows は子だけ)、
  出力の管を閉じ、`NetTimeout`(`RuntimeError`)を出します。孫が出力を開いたままでも待ちません
- Ctrl-C(`KeyboardInterrupt`)でも、同じように `kill_call` で止めてから、そのまま上に投げます。子は別のセッションにいて、
  端末の Ctrl-C が届かないためです。止めた書き込みは、時間切れと同じく、もう GitHub に届いているかもしれません。
  `task show --json --files` の `gh pr view` は、Ctrl-C では別のスレッドで動くので止めません(読むだけなので、残っても何も変えません)。
  `task _run` が git や GitHub の呼び出しの途中で受けた SIGHUP と SIGTERM は、今までどおりその場で終わり、呼び出しは止めません
- `[sandbox] mode = user` の git は `sudo` の先の専用ユーザーで動くので、こちらの SIGKILL は届きません(`sudo` も SIGKILL を
  中継できない)。`kill_call` は、専用ユーザーの `kill` でもグループを止めます(`kill_as_agent`)。起動した直後で `sudo` が
  まだ専用ユーザーになっていないときのために、グループが空になるまで 5 秒ほど試します。止められなくても例外は出しません
- エラーの文は `gh api repos/<repo>/pulls timed out after 120s` の形です。呼び出しの名前(プログラムとサブコマンド、
  `gh api` は `?` の前まで)と秒数だけで、`-f` や `-F` の値、トークン、本文は出ません(`call_name`)
- `watch` は `RuntimeError` として受け、1 行の `error: ...` を出して次の回に進みます
- 書き込みは済んでいるかもしれないので、すぐにやり直しません。`gh()` の `finally` は時間切れでも `board-cache.stale` を
  書くので、次の回はボードを読み直します。開始の中の時間切れ(`NetTimeout`)と、しばらくすれば直る失敗(`GitHubAway`。
  下の節)はカードを Blocked にしません。
  Status が動いていても、2 分の猶予(`alive`)のあとは、いつもの止まった実行の扱いになります。ただし `task _run` が
  始まらなかった記録(`never_ran`: 段階が `preparing`、`pid` が空、まだ再開していない)は、エージェントが動いていないので、
  始め直しても 1 回の再開(`MAX_RESUMES`)に数えません(`uncounted`)。`relaunch` が `resumed_at` を
  書くので、数えないのは 1 つの実行で 1 回だけです。また止まれば 1 回の再開と数え、その次は Blocked にします。
  再開を数えて記録したあと、`task _run` を始める前に同期が落ちたとき(`resume_stage` が残り、`pid` が空)も、同じ再開を
  もう 1 回だけ、数えずに始めます。利用の上限のあとの再開も同じです。
  始め直しに失敗したときも Blocked です。同期の出力と実行のログの文は、数えたかどうかで違います。

  | 再開 | 同期の出力 | 実行のログ |
  |---|---|---|
  | 数えた | `resumed: task 1 at agent (<わけ>), once` | `== resumed at agent, once: it was cut short there (<わけ>)` |
  | 数えない | `resumed: task 1 at preparing (<わけ>), not counted: its agent never ran` | `== resumed at preparing: its agent never ran (not counted)` |
  | 数えない(再開した実行が始まらなかった) | `resumed: task 1 at agent (<わけ>), not counted: the resumed run never began` | `== resumed at agent: the resumed run never began (not counted)` |

  Status が動かなかったときは次の回にもう一度 `launch` します。
  そのとき人のコメントは、止まった開始が読み始めた所(`comments_since`)から読むので、答えが落ちません

| 時間制限を付けた | 付けない | 理由 |
|---|---|---|
| `gh()` を通るすべて(`gh_json`、`graphql`、Issue、PR、Project の読み書き) | | 同期、マージキュー、トリガーの GitHub はここを通る |
| `gh pr checks`、`gh run rerun`、ジョブのログの取得(`pr_checks`、`merge_rerun`、`failed_tests`) | | `run(GH, ...)` で直接動かす。ログの取得は時間切れなら名前なしで進む |
| `git_shared` の `fetch`、`push`、`ls-remote`、`pull`、`ensure_clone` と `revert` の `push` | | 同期とマージキューから動く |
| `git clone`(5 倍) | | 初めての大きなリポジトリで長くかかってよい |
| | ローカルの `git`(`status`、`add`、`commit`、`merge`、`worktree` など) | ネットワークを使わない |
| `task show --json --files` の `gh pr view`(10 秒) | | カードを待たせない |
| | `[setup]`、エージェント、reviewer、replanner、Goldfish、`[balance]`(60 秒の制限が別にある) | 長くかかってよい。固まりは Watchdog が見る |
| | `task update` の `ls-remote`、`fetch`、`gh release download` | 時間制限が別にある |

### しばらくすれば直る失敗(`GitHubAway`、`outlast`)

`gh` と `git` の失敗は 2 つに分けます(`github_error`)。

| 失敗 | 型 | 例 |
|---|---|---|
| しばらくすれば直る | `GitHubAway`(`NetTimeout` はその子) | 返事がない、HTTP 5xx、408、429、利用の上限(403 でも `rate limit` とあれば)、接続が切れた、断られた、名前を引けない、TLS の途中で切れた |
| 断られた | ただの `RuntimeError` | HTTP 401、403、404、422、断られた push、証明書の誤り |

- 見分けるのは、`gh` と `git` が出した文です(`FAILS_FOR_NOW`、`REFUSED`)。知らない文は、断られたほうに数えます
- `git` の文は、`unable to access` か `RPC failed` があるときだけ見ます。ほかはリポジトリのフックの出力かもしれないためです
- 言葉を足して投げ直す所(`board`、`signed_in`)は、型を変えません
- 実行の終わり(`take_card` と `finish`、`pr_size`)とレビューの前の Issue の読み取りは、`outlast` を通します。
  `GitHubAway` なら、間を置いてもう一度です。間は 30 秒(`FINISH_PAUSE`)から倍にして 15 分までです
- 12 時間(`FINISH_GIVE_UP`)続いたら、あきらめて今までの扱いにします。スリープの間は数えません
- `finish` は、何度やっても同じ結果になります(2 回目からは `again=True`)。待っている間に落ちても、段階は `finishing` なので再開できます
- 待っている間、実行は生きているので枠を 1 つ使います。ログには `== GitHub: <失敗>; trying again in 30 s` が出ます
- テストは `TASK_FINISH_PAUSE_SECONDS` と `TASK_FINISH_GIVE_UP_SECONDS` で短くします

### `task watch` が止まったことに気づく(`watch_lines`)

時間制限のない所で固まると、`task watch` は生きたまま止まり、自分では知らせられません。そこで、読む側の `task list` と `task` が
`watch.json` を見て判定します。ファイルを読むだけで、GitHub は呼びません。

- `checked_at` と `alive_at` の新しい方から `WATCH_LATE`(300 秒)を超えたら異常です。`wait` がそれより長ければ(`git clone` の
  600 秒)、`wait` + 60 秒まで待ちます
- `alive_at` があるのは、1 回の確認が正当に 5 分を超えることがあるためです(時間切れ 120 秒 × カードの数、clone)。しきい値を
  延ばすと、本当に止まったことに 10 分以内に気づけません。`run()` が次のコマンドを始めるたびに、前のコマンドが終わったと分かります
- `task watch` を始めたときは、前の `checked_at` を残します。最初の確認の前に落ちるのを繰り返しても、動いているように見せないためです
- 異常が `WATCH_FORGET`(7 日)続き、`pid` が `task watch` でなくなっていれば、何も出しません。プロセスが残っていれば(固まっている)
  出し続けます
- ない、壊れた、1 分より先の未来の時刻のファイルは、ないものとして扱います
- 足した行は、空白 2 つで始めません(カードの行は空白 2 つで始まる)。mod の `parseList`、Rex のプラグイン、古い Kiro の拡張は
  読み飛ばします。新しい Kiro の拡張は、この行から `watchStopped` を作るだけで、判定はしません(`toBoard`、`statusBar`)

## 8. 失敗の扱い

| 失敗 | 扱い |
|---|---|
| `task watch` が固まった、落ちたまま | `task list`、`task`、Kiro のステータスバーが、5 分を超えたら知らせる(`watch_lines`)。自動では動かし直さない |
| GitHub の失敗(同期の中) | その回の `github_errors` に出し、次の回にまた試す。watch は止めない |
| GitHub の呼び出しが `NET_SECONDS` 返事をしない | 子を止めて `NetTimeout`(`RuntimeError`)にする。同期の中なら上の行と同じ。開始の中ならカードを Blocked にしない。書き込みはすぐやり直さない(上の「時間制限」) |
| GitHub のしばらくすれば直る失敗(実行の終わり) | 間を置いてもう一度(`outlast`。12 時間まで)。カードは In progress のまま。上の「しばらくすれば直る失敗」 |
| GitHub に断られた、12 時間続いた(実行の終わり) | Blocked にして、理由とレポートをコメントする。それも GitHub に届かなければ、レポートを worktree に残し、次の同期が止まった実行として Blocked にする(段階が空なので再開しない) |
| GitHub のしばらくすれば直る失敗(開始) | Blocked にしない。`error: task <番号> not started, no answer from GitHub: ...` を出し、次の確認でまた始める |
| レポートが長すぎて GitHub が受け取らない | 送る前に `fit_report` が切り、全文を `share/reports/` に残す。カードの行き先は変わらない |
| 競合の直しのレポートを Issue に書けない | `cmd_fix` が `share/reports/` に残し、ログに置き場所を出す |
| `## Blocked` の選択肢が読めない | `choices_of` は例外を出さず、選択肢なしにする。`finish` が実行のログに 1 行書き、カードは今までの Blocked になる。文は Issue と PR に残り、人は文で答える |
| clone の設定(`.git/config`)を別の git が書いている | `git_config` が 10 秒までやり直す。過ぎたら、開始なら Blocked(理由は git の `could not lock config file ...`)、実行の終わりと片付けなら進む。ロックのファイルは消さない |
| カードを動かしてから、出来事を書く前に止まった。動かした返事が届かなかった | 次の同期が `moves/<id>.json` から出来事を書き、通知も出す(`moved: task <番号> to ...` の 1 行)。動いていなければ捨てる |
| `_run` が pid を書く前にマシンが眠り、起きたら 2 つ目の実行が始まっていた | 先に pid を書いたほうだけが進む(`claim_run`)。もう一方は 1 行出して終わる |
| `gh pr merge` の返事が届かない、返事のすぐあとに止まった | 次の確認で `finish_merges` が PR を読み、そのコミットでマージされていれば、`merged` を出して base の CI を見はじめる。されていなければ、同じ段をやり直す |
| マージキューの先頭の段が、確認のたびに失敗する | 人にしか直せない worktree ならすぐ、ほかは `ci_minutes` 続いたら、カードを Blocked にして次の PR に進む(`step_failed`)。それまでは `github_errors` に出してやり直す |
| 開始の失敗 | カードを Blocked にし、理由をコメントする。herdr のペインが 2 回とも実行を始めなかったときは「the run did not start in herdr ...」。`[sandbox]` が使えない、Goal の Rules に知らない語がある、Goal の Budget に読めない行(`paid api` か `有料 API` を含む行、数字と単位を含む行、`Budget` か `予算` で始まる見出し、Budget の外の `paid api:` の行を含む)がある、`paid api:` の `[balance]` がない、前回より後のコメントがあるのに本人の名前(`gh api user`)が読めない、もここ(エージェントは起動しない) |
| Rex のタブを開けない(サーバーが動いていない、セッションがない、`rex` がない、5 秒で返らない、返事が読めない) | 頼んだ場所の記録がないカードで、Rex が見つからなければ、何も出さずに herdr かバックグラウンドで動かす。ほかは標準エラーに `warning: task <番号>: no tab in Rex, ...` を 1 行出し、バックグラウンドだけで動かす。カードは止めない |
| Rex のタブを閉じられない、人が先に閉じた、名前を変えた | 何もしない(残るのは表示だけ) |
| Rex の通知が出たか確かめられない(アプリを閉じている、タブがない、3 秒で状態が届かない、返事が読めない) | このマシンの通知を今までどおり出す |
| 残高が足りない(`[balance]` が 0 以外、60 秒で終わらない) | エージェントを起動せずに Blocked(`blocked_by: balance`)。理由は終了コードと `task log <番号>` だけで、コマンドの出力は手元のログだけに書く(`without_secrets`)。replanner は動かさない |
| 予算の確認の失敗(`over_budget` の例外) | ログに 1 行出して無視する(実行を止めない) |
| 通知、キャッシュ、集計、カードの並べ替えの失敗 | 無視する(実行とコマンドを止めない) |
| `task intake` の購読の失敗(サーバーが落ちた、トークンが違う、切れた) | 1 行記録して、待ってからつなぎ直す。`since` があるので、その間に来た文も取りこぼさない(ntfy が持っている間) |
| `task intake` の登録の失敗(GitHub) | 1 行記録し、ntfy に「not registered」を返す。その文はもう試さない(同じカードを 2 枚作らないため) |
| `task intake` のボタンの失敗(GitHub)、断った(古いコミット、閉じた PR、キューがオフなど) | 1 行記録し、ntfy に「refused」を理由つきで返す。トークンは使ったことにしないので、理由を直せば同じボタンをまた押せる。合わないトークンは記録だけで返事なし |
| エージェントの異常終了 | レポートがなければ Blocked。途中までの変更は push する |
| エージェントが黙って止まった(出力も CPU もない) | watchdog が子孫を止め、エージェントは続ける。さらに 10 分黙っていればエージェントのグループを止め、`interrupted: silent` として、同じ `task _run` がその場で 1 回だけ起動し直す。再開のあとも同じなら、レポートがなければ Blocked。`ps` が動かないとき(Windows)は子孫の CPU が分からないので、何も止めない |
| `task _run` が SIGHUP、SIGTERM を受けた | エージェントが動いていればグループを止め、`interrupted` を書いて終わる。カードは In progress のままで、次の同期が 1 回だけ再開する |
| `task _run` が落ちた(kill -9、クラッシュ、再起動) | 次の同期が `resumable` を確かめ、通れば `relaunch` で段階から 1 回だけ再開する。カードは In progress のまま。`task _run` が始まらなかった開始(`never_ran`)の始め直しは、この 1 回に数えない |
| エージェントだけが外から kill された | 同じ `task _run` がその場で 1 回だけ起動し直す(POSIX) |
| 再開も止まった(2 回目) | Blocked。理由は `the run stopped unexpectedly again, after resuming once at <段階>`。残ったレポートはコメントに載せる |
| `resumable` でない(段階、Ctrl-C、worktree がない、HEAD が動いた、再開に要るプロンプトがない) | Blocked。理由は `the run stopped unexpectedly; not resumed: <わけ>` |
| `relaunch` の失敗(残ったエージェントが止まらない、herdr のタブが開かない、ファイルが書けない) | Blocked。理由は `the run stopped unexpectedly; could not resume it: <わけ>`。同期の残りは止めない |
| エージェントが利用の上限に当たった(読める形の文で、失敗で終わった) | 段階を残して Blocked(`usage limit of <エージェント>; task-hub resumes it at <時刻>`)。時刻のあとの同期が段階から再開する。上限の間は同じエージェントの Ready のカードを始めない。読めない形なら今までどおり |
| 上限のあとの再開ができない(`resumable` でない、起動の失敗) | Blocked のまま。理由は `the usage limit of <エージェント> reset, but the run does not go on: <わけ>` |
| 上限で止まったときに GitHub に届かなかった | カードは In progress のまま。次の同期が、時刻の前ならコメントと Blocked、時刻のあとなら再開 |
| 再開のコマンドが何もせずに失敗した(会話が見つからないなど) | 同じ再開の中で 1 回だけ `[agents]` のコマンド(新しいセッション)で起動し直す |
| 出来事 `resumed`、metrics の失敗 | 無視する(実行とコマンドを止めない) |
| reviewer か replanner の途中で `task _run` が落ちた(kill -9、クラッシュ) | worktree に書き換えが残る。reviewer なら、再開が `snap` で戻してからレビューし直す。再開しないとき(replanner、2 回目)は、次の確認が `settle_dead_run` で今の worktree を `snap_left` に書いてから Blocked にする。次の `launch` は、worktree がそのままなら `undo_helper` で戻す。変わっていれば(人のファイルかコミットがある)、何も戻さずに続け、`cleanup`(`kept`)で知らせる |
| トリガーの GitHub の失敗 | `trigger_errors` に出し、ほかのリポジトリとトリガーは続ける。次は 5 分後 |
| Project の id が古い | 書き込みが失敗したら `forget_board` で捨て、次は読み直す |
| 手元のテスト(`local_ci`)の失敗 | テストが落ちた、時間切れ、始められない、のどれでも、カードもキューも止めず GitHub の CI を待つ。PR に結果を書けなければ、5 回試して使わない |
| マージキューの段の失敗(GitHub、git) | `github_errors` に出し、キューの同じ段を次の確認でやり直す。解けない競合、落ちたチェック、時間切れ、マージできない `mergeStateStatus`、失敗した push はカードを Blocked(`merge queue: ...`)にしてキューから外す。push が失敗したマージコミットは worktree に残し、`reset --hard` で捨てない。入れ直すと、push するかを `origin/<head>` と比べて決めるので、残したコミットが push される |
| revert の失敗(GitHub、git) | `github_errors` に出し、同じ watch を次の確認でやり直す。PR はブランチから探してから作るので 2 つにならない。`git revert` の競合は PR を作らず、理由を付けて知らせ、キューを止める |
| `task _fix` の失敗 | マージを取り消して何も push しない。カードを Blocked にしてコメント。それも書けなければカードは元の列のまま、キューの次の確認が同じ base でまた競合を見つけて Blocked にする |
| `task stop` の相手がもう終わった、pid が別のプロセスのものになった | `alive` で確かめてから送る。合わなければ `not running on this machine (no-op)` で、終了コード 0 |
| `task _fix` のエージェントの外(git、push)で `task stop` が届いた | エージェントの失敗と同じく、マージを取り消し、カードを Blocked にしてコメントする。取り消しとコメントの間に届いた SIGINT は無視する |
| `task change find` で読めない、AI の失敗、書き換え | その行は `unchecked`。`start` は断る |
| `task change start` が途中で止まった | もう一度動かすと、前のカードを見つけて続ける。カードは増えない |
| A と B の 4 つの確認の失敗、時間切れ | push も PR もせず Blocked。Issue には落ちた確認、終了コード、ログの場所だけを書く。出力はログと、次の実行のプロンプト(終わりの 4,000 字)にだけ入る |
| 相手のリポジトリに書けない | 確認の済んだ変更を `patches/` に残し、Blocked にして場所を書く |
| 約束を読めない | カードを始めず、`github_errors` に出す。実行の終わりなら `outlast` で待つ |
| `task share` の失敗 | チームの Project の列、欄、値がない、チームのリポジトリに書けない: 何も作らずに `error:` と `help:`。Issue を作ったあとの失敗: 作った Issue の URL を出して終わる(つなぎ先のコメントは書いてあるので、もう一度でも Issue は増えない) |
| つないだタスクの写しの失敗(4.6) | 無視して stderr に `warning:` を 1 行(実行の中ならログに)。個人のカード、コメント、PR、実行は写しがないときと同じに進む。次の変化のときにまた写す(`move` は今の列を読むので、取りこぼした Status も次で合う) |

## 9. 守る約束(テストで確かめているもの)

1. エージェントが git と GitHub を操作しなくても、PR の形式はコードで決まる
2. reviewer と replanner の書き換えは結果に残らない。その途中で `task _run` が落ちても、次の実行が始める前に戻す(人が
   触った worktree は戻さない。63)
3. task-hub が動かす Status の遷移は `StatusLifecycle.transitions` の表と、design.md の図と一致する
4. 生きている実行のあるタスクで、2 つ目の実行は始まらない。2 つの task-hub が同じカードを同時に始めても、実行は 1 つで、カードは Blocked にならない
5. 変更の前に読み始めたボードは、変更のあとに表示されない
6. 開いているカードと、Issue が開いている Done のカードはアーカイブされない
7. Ready のカードは作った順に始まる
8. 手元の JSON は、書き込みの途中で読んでも壊れていない
9. アンインストールは、インストーラが記録したものだけを消す。ジャンクションは先を消さずに外す。作業中のタスクがある
   あいだ、Windows のアンインストールは見張りだけを止める
10. `task share` でつないでいないタスクの PR、Status、GitHub の呼び出しは、`task share` を足す前と同じ(`[share]` を書いただけでは何も変わらない)。
    チームのリポジトリに書けないとき、個人のカードと PR は変わらない。同じタスクを 2 回出しても、チームの Issue は 1 つ
11. つないだタスクの Status はチームのカードに対応表で写り、チームの列が変わらない変化では mutation を呼ばない。Report と仕分けは
    同じ本文がチームの Issue にも付き、人のコメントは写らない。開始ごとにチームの本文が今の Goal になる。`task done` と、GitHub が
    閉じなかったマージでチームの Issue も閉じる。チームへの写しが失敗しても、個人のカードと実行は写しがないときと同じに進む
12. トリガーは同じ CI の実行、Issue、周期にカードを 2 枚作らない。`ci` と `issues` のカードは Backlog に入る。`[triggers]` がなければ何も変わらない
13. マージキューは、人が承認した PR(`task merge`、wait for merge の列)だけをマージし、リポジトリごとに承認した順に 1 つずつ
    マージする。解けない競合と落ちたチェックではマージせず、カードを Blocked にする。`[merge] queue` がオフ(既定)なら、
    GitHub の呼び出しもカードの動きも足す前と同じ
14. `[sandbox] mode = user` のとき、task-hub は自分のユーザーで、clone と worktree に git を動かさず、そこのファイルを直接読み書きしない(`git_shared`、`shared_read`、`shared_write`、`shared_unlink`、`as_agent` を通して専用ユーザーで)。エージェントの用意した hook や git の設定は、動いても専用ユーザーの権限でしか動かない。task-hub 自身のプロセス(herdr のペイン、`task _run`)の作業フォルダも worktree の外に置く。それでも commit、push(専用ユーザーのログイン)、PR(あなたの `gh` で API だけ)はできる。`mode = off` でも、`repos` か `worktrees` に専用ユーザーかそのグループの ACL(access か default)が残る間と、`share/sandbox-used` があって `repos` か `worktrees` がまだある(空でも)間は、あなたのユーザーでそこに git を動かさず、ファイルも触らない(`refuse_after_user`、`agent_acl`)
15. Goal の Rules は `.claude/settings.local.json` になり、コミットされない
16. `[autopilot]` は、書いたリポジトリの一度も Backlog から出ていないカードだけを Ready に移し、最後の実行の自動レビューが
    `pass` で、その後に変わっていない PR だけをレビューごとに 1 回マージキューに入れる。待ち先のあるカード、`Autopilot: off`
    のカード、前に動いたカード、閉じた Issue、人がキューから外した PR、レビューのあとに変わった PR、draft、Blocked のカードは
    動かさない。`[merge] queue` がオフか、`reviewer` が `off` か空なら何もせずに止まる(省略は既定のレビューなので動く)。
    `[autopilot]` がなければ何も変わらない
17. 予期せず止まった実行は 1 回だけ自動で再開し、2 回目は Blocked にする。Ctrl-C で止めた実行は再開しない。同じ worktree で 2 つのエージェントは動かない。
    落ちたエージェントが `group-shell` を通して動かしていたツールのコマンドは、次のエージェントを起動する前に止まる。
    番号が別のプロセスに渡ったグループは止めない
18. 再開しても、reviewer と replanner の書き換えは結果に残らず、Issue のレポートは 1 つ
19. `task check` の Goldfish は Goal とコードだけを受け取り(過去のレポート、ほかのカードは渡さない)、3 段(批評は 4 体を同時に)を
    それぞれ自分の worktree で動く。ファイルを変えた Goldfish の変更は戻り、判定は `blocked`。判定のコメントの `Verdict:` と Goal の
    ハッシュは読み戻され、Pre-start check 欄に GO / NO-GO が入る。Goal を編集すると前の GO は `stale`。`[runner] pre_start_check = require` では
    今の Goal への GO がない Ready のカードは始まらず、オートパイロットも Ready に移さない。`off` では何も読まず、何も変わらない。
    task-hub は判定でカードを動かさない
20. `[runner] review_mode = goldfish` の視点は、実装エージェントのレポートをプロンプトでも worktree のファイル(`.task-report.md`)
    でも受け取らない。視点が動く間に実行が止まっても、レポートは失われず、再開した実行か `sync` が Issue に書く
21. 差し戻しの後のレビューは、`[runner] re_review = delta`(既定)なら、前のレビューが見た tree(`prompts/<id>-review.json` の
    `tree`)からの差分、前のレビューが差し戻した指摘と Known issues だけを 1 体で読む(`build_re_review_prompt`。
    worker/REVIEW.md の 5 つ目と 6 つ目の部分)。`review_mode` によらず、実装エージェントのレポートはプロンプトでも worktree
    からも渡さない。テストの結果も渡さず、レビュアーが自分でテストを動かす。その差分が `RE_REVIEW_LINES`(300 行)か
    `RE_REVIEW_FILES`(10 ファイル)を超えるとき、`research` のタスク、`tree` がないか git で読めないとき、`full` では PR の全部を読む。どちらで
    読んだかは、レビューの節の `Scope:` の行(delta と、線を超えて全部を読んだとき)、機械が読む 1 行の `scope`、
    `metrics.jsonl` の `review_scopes` に必ず残る。`(again)` で差し戻しが止まるのは full と同じ
22. エージェントが読める形で利用の上限を言って失敗で終わったら、カードは Blocked で、理由に再開の時刻が入る。時刻を過ぎた最初の
    同期が止まった段階から再開する。上限の間は同じエージェントの Ready のカードを始めず、時刻を過ぎたら始める。読めない形と
    `[runner] limit_resume = off` は足す前と同じ Blocked
23. PR の全部を読むレビュー(1 回目と、delta にならなかった差し戻しの後)は、`[runner] light_review = docs`(既定)で、PR が
    分かれた所から変えたファイル(`pr_files`。名前を変えた前と後も)が全部文書(`is_doc`)なら、1 体が Goal と差分だけを読む
    (`build_light_review_prompt`。worker/REVIEW.md の 7 つ目の部分。レポートは渡さず worktree からも外す)。
    文書でないファイルが 1 つでもあるとき、`research` のタスク、`off` では今までどおり。軽くしたことは、レビューの節の
    `Scope:` の行、機械が読む 1 行の `scope`(`light`)、`metrics.jsonl` の `review_scopes` に必ず残る
24. マージキューは、落ちたチェックを走らせ直すときだけ、落ちたジョブごとに 1 回ログを読み、落ちたテストの名前を `ci-rerun` に
    残す。チェックが通った PR ではログを読まない。名前を読めなくても、走らせ直しの回数(コミットごとに 1 回)と Blocked に
    する条件は変わらない。`task stats` は、その名前を回数の多い順に出す
25. キューのマージで base の CI が新しく落ちたら、revert の PR は 1 つだけで、`reverted` の通知も 1 回。直前のコミットでも
    落ちていたワークフローだけなら戻さない。base には push しない。止めたキューは、緑に戻るか `task merge --resume` まで進まない。
    runner が付かずに cancel された CI は、PR でも base でも失敗に数えず、3 回まで動かし直す。それでも付かなければ人に知らせ、
    revert もキューの停止もしない
26. `task comment` と `task send-back` の文は、引数、`--file`、標準入力のどれからでも、何行あっても日本語でも、そのまま
    印のない Issue のコメントになり、次の実行のプロンプトに入る。`task comment` はほかを何も変えない。`task send-back` は
    In review、wait for merge、Blocked のカードだけを Ready に戻し、同じ PR を更新する(新しい PR を作らない)。キューにある PR は
    先にキューから出す。ほかの列と空の文は、何も書かずに断る
27. Kiro の拡張が動かす `task` は、`list [--max-age 0]`、`show <id> --json [--files]`、`merge <id>`、`send-back <id> -`、
    `comment <id> -`、`start <id>`、`done <id>` だけ(`<id>` は数字だけ。`--files` なしは、
    古い `task` が知らないときの読み直しだけ)。コメントの文はいつも標準入力で、引数にもシェルにも入らない。判断の画面はどの列のカードでも開けるが、Backlog で動くのは `start` とメモ、Ready と In progress ではメモだけ。
    メモのボタン以外は人が確かめたときだけ動き(「やめる」なら `task` は 1 回も動かない)、使えない列では動かない。同じカードの操作は 1 つずつ。
    `task start` が始めなかったとき(待ち先がある、枠がない)は、始まったと出さない。チェックは最新のレポートの分だけが残る
28. `task update` は、ボードの拡張が入っていて版が古い IDE にだけ、そのリリースの VSIX を入れる。拡張のない IDE には
    何もしない。拡張のない Kiro に入れるのは、かんたんセットアップ(`task _kiro-extension --install-missing`)だけで、
    VS Code には入れない。入れたら `install-manifest.json` の `installed.kiro-extension`(`<拡張の ID>@<タグ>`)に残し、
    記録があるのに拡張がない Kiro は、利用者が外したと見なして入れ直さない。アンインストールは記録があるときだけ外す。
    `config.ini` の `[merge] queue = on` は、ファイルを新しく作るときだけ書く。VSIX が取れない、入れられないときも更新は成功し、手で入れる案内を出す。VSIX の版は `bin/task` の
    `VERSION` と同じ(`npm run package`)
29. macOS で、リポジトリが NFD の名前で追跡しているファイルは、PR に NFC の名前でもう一度入らない。エージェントが
    `precomposeunicode` を戻しても、そのファイルを NFC の名前で作り直しても、それを自分で commit しても同じ(作り直した中身は
    追跡している名前の変更になる)。自動レビューの後片付けでも、そのファイルは消えない。
    Linux と Windows の `add -A` は足す前と同じ
30. `[runner] fallback` を書かなければ、開始は足す前と同じ。書いても、カードのエージェントの `[check]` が通れば
    代わりは使わない。代わりで始めても、カードの Agent 欄は変えない
31. 返事のない `gh` や、GitHub へつなぐ `git` は `NET_SECONDS` で止まり、子も孫も残らず、`task watch` は 1 行の `error:` を出して次の回に進む。
    時間切れの書き込みはすぐやり直さず、カードを Blocked にも二重に始めもしない(`test_watch_goes_on_when_gh_never_answers`、
    `test_a_write_that_timed_out_is_not_done_twice`)。`task _run` が始まらなかった開始は、再開の回数を使わず
    (`test_a_start_that_timed_out_after_reaching_github_is_no_resume`)、そのあとに止まれば 1 回だけ再開して、次は Blocked になり
    (`test_a_run_that_stops_after_an_uncounted_resume_is_resumed_once_then_blocked`)、人のコメントを次の開始に渡す
    (`test_a_start_that_timed_out_keeps_the_comments_for_the_next_start`)
32. 作業メモ `.task-notes.md` は、コミット、PR、Issue、通知、reviewer のプロンプトと worktree のどれにも出ない。メモを知らない
    前の版が始めた実行を再開しても同じ(前の版がすでに commit したメモは外さない)。レビューの前後で
    中身は変わらず、レビュー中に止まっても残る。ない、空、壊れた文字、`NOTES_LIMIT` より大きいメモでも再開は進む。
    メモは再開のプロンプトと、レポートなしで終わった実行の次の開始のプロンプトに入り、レポートがある実行の終わりに消える
33. Blocked の選択肢の答え(`task send-back --choice`)は、いちばん新しい質問にだけ効く。選択肢がない、番号が範囲の外、新しい Status の
    出来事がある、カードが Blocked でない、のどれでも何も書かずに断る。答えは人のコメントを残してから Ready に戻し、Goal は変えない。
    読めない選択肢は選択肢のない Blocked と同じに扱い、実行を止めない。digest の `reason` は選択肢の有無にかかわらず 1 行目だけ
    (`test_send_back_choice_answers_with_one_comment_and_reruns_on_the_same_pr`、`test_send_back_choice_refuses_without_writing_anything`、
    `test_an_old_one_line_blocked_and_a_broken_one_keep_the_text_and_never_stop_the_run`)
34. エージェントのレポートは、見出しの決まりを守っていなくても、長すぎても、本文が消えない。Issue に全部あるか、全文が
    `share/reports/` にあり、置き場所がログに出る。長すぎて切ったときと、前の実行のレポートが Issue に出ていないときと、差し戻しの
    あとにレポートが書かれなかったときは、Issue にも置き場所が出る。決まりどおりのレポートのコメントは、見出しも本文も書いたまま。書いたコメントを読み直すと同じ節に分かれる
    (`test_a_report_with_headings_of_its_own_loses_nothing`、`test_a_report_too_long_for_a_comment_is_cut_and_kept_whole_here`、
    `test_report_sections_and_fences`、`test_the_report_before_a_retry_that_crashes_is_kept_and_the_issue_says_where`、
    `test_a_report_left_by_a_usage_limit_is_kept_when_the_card_is_started_by_hand_or_done`)
35. 聞く人(`gh` でログインしている本人と、`[comments] from`、`<repo>.from` の人)でない人の文は、プロンプトと reviewer に
    入らない。task-hub の印(`<!-- task-hub report -->` など)を付けた偽のレポートと仕分けも同じ。渡さなかった分は、
    レポートのコメントに名前とリンクが出る。`<repo>.from` はそのリポジトリのカードだけに効く。設定がなく本人だけが
    書いたカードのプロンプトは、足す前と同じ。本人の名前が読めなければ開始の失敗として Blocked、設定の書き間違いは
    何も変える前に `error:` で止まる(`test_only_you_and_the_people_in_comments_from_are_heard`、
    `test_a_forged_task_hub_comment_is_not_read_as_a_report`、`test_comments_from_of_a_repo_counts_for_its_cards_only`、
    `test_without_comments_from_your_own_comments_make_the_same_prompt`、
    `test_a_rerun_that_cannot_tell_who_you_are_is_blocked`、`test_a_wrong_comments_config_stops_before_anything_changes`)
36. `task watch` が 5 分を超えて進まなければ、`task list` と Kiro のステータスバーに出る。進んでいる長い確認、GitHub のエラーが続くだけの
    ときは出ない。`task watch` を動かしていない人と、読めない `watch.json` では、`task list` の出力は足す前と同じ
    (`test_list_tells_a_watch_stuck_in_a_check_after_five_minutes`、`test_a_long_check_that_goes_on_is_not_a_stopped_watch`、
    `test_a_watch_github_fails_goes_round_and_list_says_so_with_the_error`、`test_list_is_unchanged_by_a_watch_mark_it_cannot_read`)
37. `task list` と `task` の先頭には、In review と Blocked のカードだけが待ち時間の長い順に出る。1 枚は 80 桁で 2 行までで、
    行は空白 2 つで始まらない(`test_list_begins_with_what_waits_for_a_decision_the_longest_wait_first`、
    `test_a_decision_fits_two_lines_of_80_columns_and_never_reads_as_a_card`、`test_next_step_matches_the_task_board_table`、
    `test_home_and_the_watched_list_begin_with_the_decisions_too_and_a_bad_event_line_costs_only_its_wait`)
38. task-rs が動かす `task` は `merge <id>`、`start <id>`、`send-back <id> -`、`comment <id> -`、`open <id>` だけ(`open` 以外の `<id>` は
    数字だけ)。差し戻しとメモの文はいつも標準入力で、書いたまま(改行、日本語、引用符)渡す。空の文では動かない。`open` 以外は、番号と
    タイトルを全部出した確かめに、0.3 秒の静かな時間のあとの `y` で答えたときだけ、1 回動く。動かすカード、操作、文は、確かめを出した
    ときに決まる。クリックは操作にも確かめの答えにもならない(動かすのはチェック、畳んだ見出し、PR の URL だけ)。
    貼り付けた文は操作にならず、Lazygit も開かない。コメント欄の中では文になり、欄の外では捨てる。欄にいる間は、Esc の
    ほかのキーも操作にならない。書きかけの文はメモリだけに残り、残っている間の `q` は続けて 2 回で終わる。操作が失敗しても文は消えない。
    ターミナルが貼り付けの印(bracketed paste)を通さないときは、静かな時間と、続けて届いたキーを断ることだけが
    守る(Lazygit は `g` の直後の Enter を断る)。`task-rs tui --frames` でも同じで、確かめの画面を標準出力に書き終える前に
    届いたキーは答えにせず、静かな時間は書き終えたときに始まる(`FramesTest`)。Rex の block は
    キーをそのまま渡すだけで、カードを動かす method を持たない(`tests/test_rex.py` の `BlockTest`)。task-rs 自身が `gh` で呼ぶのは query と `pr view` だけで、GitHub に書かない
    (`tests/test_task_rs.py` の `ActionsTest` と、本物の `bin/task` を使う `SendBackEndToEndTest`、`rust/src/actions.rs` の
    `only_a_y_after_the_quiet_time_is_a_yes`、`the_text_reaches_stdin_as_it_was_written_and_never_the_command_line`)
39. Rex のタブが開けなくても、Rex が動いていなくても、カードを Blocked にせず、バックグラウンドで動かす。warning は 1 行
    (`test_without_its_rex_the_run_goes_in_the_background_with_one_warning`)
40. Rex の表示役は、実行を Rex のサーバーの中で動かさない。タブを閉じても、Rex のサーバーを止めても、実行は続く
    (`test_a_task_asked_for_in_rex_shows_its_log_there_until_done`、本物の Rex では
    `test_closing_the_tab_or_stopping_the_server_leaves_the_run_going`)
41. 実行とエージェントには、表示役の `scrub` の環境変数(`REX_BLOCK`、`REX_SESSION`、`OSC7577_TOKEN`)を渡さない
    (`test_the_run_and_its_agent_do_not_get_what_marks_a_rex_pane`)
42. task-hub は自分が開いた Rex の窓だけを、記録の id と名前で確かめて閉じる。Rex のサーバーを自分で起こさない
    (`--autostart=false`。`test_a_rex_tab_that_is_no_longer_this_tasks_is_not_closed`、
    `test_every_rex_call_leaves_a_stopped_server_stopped`)
43. Rex のタブに、ログの中の制御の並びを出さない。タブの状態(OSC 7501)を決めるのは `task _view` だけ
    (`test_control_sequences_in_the_log_and_in_a_reason_never_reach_rex`、本物の Rex では `test_a_status_in_the_log_is_not_the_tabs`)
44. Rex のアプリが通知を出したと確かめられたときだけ、このマシンの通知を省く。ntfy は省かない
    (`test_the_mac_notification_is_left_out_only_when_the_rex_app_shows_one`、`test_what_counts_as_told_by_rex`)。
    Done では省かない(`test_a_blocked_card_that_becomes_done_is_notified_on_this_mac`)
45. 読むだけの `task show` は、開いているカードを、90 秒以内でボードの変更より後の `board-cache.json` から読む。そのとき GitHub に
    聞くのは Issue(と `--files` の PR)だけで、出力は開いているカードを GitHub から読むときと同じ。
    キャッシュが使えなければ GitHub から読み、開いているカードになければ Done を含む全部を読む。書くコマンドは、いつも GitHub から読む
    (`test_show_of_an_open_card_asks_github_for_its_issue_only_while_the_cache_is_fresh`、
    `test_show_reads_github_for_a_done_card_and_after_a_board_change`)。`--files` の PR が読めなくても `task show` は
    成功し、理由を `pr_files.error` に入れる
    (`test_show_files_says_why_the_pr_could_not_be_read_and_still_shows_the_card`)。`gh pr view` が返事をしなくても、
    10 秒で止めてカードを出す(`test_show_files_shows_the_card_soon_when_the_pr_read_never_answers`)
46. Kiro の拡張は、`board-cache.json`、`board-cache.stale`、`events.jsonl`、`runs/` の更新時刻が変わると `task list` で読み直す。
    見るのは更新時刻だけで、ないものは変化なしとする。GitHub を読むかは `task` が決め、拡張が `--max-age 0` を付けるのは
    更新ボタンだけ。`task list` は同時に 1 つで、動いている間の変化は、終わったあとの 1 回にまとめる。動いている間に更新ボタンが
    押されたら、その 1 回に `--max-age 0` を付ける。拡張を閉じると見るのを
    やめる(`extension.test.ts` の「手元のファイル: ...」、「更新ボタン: ...」、「判断の画面: 承認は確かめてから task merge ...」)
47. Kiro の拡張の判断の画面は、前に読んだ中身(控え)を先に出し、裏で読み直す。読み直しが失敗しても控えを消さず、理由を 1 行で出す。
    操作より前に始めた読みの答えで、操作のあとの中身を上書きしない。控えはメモリだけで、手元のファイルにも globalState にも
    書かない。判断を待つカードの先読みは、増えたか Status が変わったときの 1 回だけで、同時に 2 つ動かず、失敗を知らせない。
    描き直しても、同じカードならコメント欄の文が残り、別のカードの文と、もう送った文は出ない(`extension.test.ts` の
    「判断の画面: 2 回目は、...」、「判断の画面: 読み直しが失敗しても...」、「判断の画面: 読んでいる間に操作しても...」、「先読み: ...」、
    「判断の画面: 描き直しても、...」、「判断の画面: 操作より前に始めた task show が...」、「判断の画面: 失敗した操作より前に...」、
    「拡張はファイルを書かない: ...」)
48. Kiro の拡張の判断の画面は 1 つのタブで、前のページから遅れて届いた知らせは、いまのカードに効かない。操作が成功すると、
    task-gpui の `next_to_decide` と同じ決め方で次の判断を待つカードへ進み、ほかになければタブを閉じる。失敗したときと、
    判断も承認もしないカードへのメモのあとは、同じカードにとどまる。操作の結果は、画面か通知に出る(失敗は、タブが見えていなければ両方)。別のカードに替わると先頭から出し、
    書きかけの文はカードごとに残る(`extension.test.ts` の「次のカード: ...」、「1 つのタブ: ...」、「Backlog: ...」、
    「Ready と In progress: ...」、「判断の画面: 操作が失敗したとき、...」、`report.test.ts` の「次のカード: ...」)
49. Kiro の拡張の判断の画面のキーの表は `page.ts` の `KEYS` だけで、`?` の一覧、下の 1 行、`decide.js` の動きはそこから作る。
    キーは、コメント欄の中、修飾キーつき、変換中には効かず、そのカードでできない操作のキーは何もしない。キーの操作は、メモも
    含めて、人が確かめたときだけ `task` を動かす(`extension.test.ts` の「キー: ...」。kiro-ide.md の表が同じことは
    `test_docs.py` の `test_the_decision_views_keys_are_the_extensions_table`)
50. Kiro の拡張の判断の画面は、PR の大きさと変えたファイルが読めなくても(`error`、`--files` を知らない古い `task`)、レポートと
    ボタンを出す。一覧が全部でないときはそう出し、ファイルの名前を HTML としても Markdown としても解釈しない
    (`extension.test.ts` の「PR の大きさ: ...」)
51. Kiro の拡張の出来事のビューは、`events.jsonl` の最新 50 を新しい順に出す。カードで絞ると、そのカードのものを 50 より古くても
    全部出す。読めない行は飛ばし、ファイルがなければ空にする。`events.jsonl` に行が足されると描き直す。ビューのために
    子プロセスを起動しない(`extension.test.ts` の「出来事のビュー: ...」、「素の task を呼ぶコードがない: ...」)
52. 同じリポジトリの 2 枚が clone の設定を書く瞬間に重なっても、2 枚とも始まり、終わりまで進む。ロックが外れなければ、
    上限の時間で git の言葉を理由に Blocked にし、ロックのファイルは消さない。ほかの理由で落ちた git はやり直さない
    (`test_two_cards_of_one_repo_that_write_the_clones_config_at_once_both_run_to_their_end`、`test_a_config_lock_that_...`、
    `test_a_git_refused_for_another_reason_is_not_run_again`)
53. 手元のテスト(`[merge] <repo>.local_ci`)は、runner が付かなかった `local_ci_check` のチェックだけの代わりになる。設定がなければ
    呼び出しも動きも足す前と同じ。fork、ほかの人の PR、`.github/` か `tests/ci/` を変えた PR では始めない。結果は、テストした
    コミットと base のままのときだけ使う。手元で落ちてもカードを Blocked にしない。1 台で同時に 1 つで、`task watch` が
    再起動しても二重に始めず、止めるときは子も残さない。トークンの環境変数はテストに渡らず、コメントにホームのパスも値も出ない
54. このマシンにしかない変更(コミットしていないファイル、push していないコミット)は、カードが Done になっても、アーカイブされても、
    Project から外されても、片付けで消えない。worktree、ブランチ、記録が残り、わけが出る。push するか、人が捨てると、次の確認で
    片付く。カードを戻せば続きから動く。git が無視するファイルは数えない
    (`test_files_nobody_committed_stay_when_their_card_leaves_the_board`、`test_commits_nobody_pushed_stay_when_their_card_leaves_the_board`)
55. GitHub のしばらくすれば直る失敗(5xx、利用の上限、切れた接続)が実行の終わりに出ても、できた仕事は Blocked にならない。
    PR もレポートも出来事も 1 つ。断られた失敗(422 など)は、やり直さずに Blocked にする。開始のときの同じ失敗は、
    次の確認でまた始める(`test_a_short_failure_of_github_at_the_end_of_a_run_does_not_block_the_finished_work`、
    `test_a_refusal_at_the_end_of_a_run_is_not_tried_again`、`test_which_failures_of_github_pass`、
    `test_a_start_that_meets_a_short_failure_of_github_is_tried_at_the_next_check`)
56. カードを動かした直後に実行が止まっても、その出来事は次の同期で 1 回だけ書かれる。判定とコミットも入っているので、
    オートパイロットはその PR をマージキューに入れる。動いていないカードの出来事は書かない
    (`test_a_run_killed_right_after_it_moved_its_card_still_gets_its_event`、
    `test_a_move_whose_answer_was_lost_gets_its_event_and_one_that_failed_gets_none`、
    `test_the_next_move_of_a_card_writes_the_event_the_last_one_lost`)
57. 始まった直後のスリープで同じタスクの `_run` が 2 つになっても、進むのは 1 つだけで、エージェントも 1 つだけ
    (`test_a_run_that_slept_through_its_own_restart_leaves_the_task_to_the_new_one`)
58. キューのマージの返事が届かなくても、直後に止まっても、`merged` は 1 回だけ出て、base の CI を見る。赤くなれば revert の PR は 1 つ。
    断られたあとに人がマージした PR は、キューのマージと数えない
    (`test_a_merge_whose_answer_was_lost_is_finished_and_its_base_ci_watched`、
    `test_a_merge_killed_before_it_was_noted_is_finished_even_with_the_queue_paused`、
    `test_a_refused_merge_that_someone_makes_by_hand_later_is_not_the_queues`)
59. 前に作ったコミットを今 push しても、チェックが出てくるのを待ってからマージする
    (`test_a_commit_made_earlier_and_pushed_now_waits_for_its_checks_to_appear`)
60. キューの先頭の PR が、人にしか直せない worktree か、続く失敗で進めないとき、カードは理由付きで Blocked になり、次の PR が進む。
    worktree の変更には触らない(`test_a_worktree_only_a_person_can_fix_blocks_its_card_and_the_next_pr_goes_on`、
    `test_an_error_of_the_first_pr_that_lasts_as_long_as_its_checks_may_blocks_it`、
    `test_an_error_that_went_away_does_not_count_for_the_next_one`)
61. オートパイロットが入れた PR は、レビューしたコミットと、その上に base をきれいにマージしたコミットだけをマージする。競合を解いた
    コミットや push が入ると、1 回だけ知らせて人に戻す。人の `task merge` のあとは、それもマージする
    (`test_what_a_conflict_fix_wrote_is_never_merged_by_autopilot_alone`、
    `test_autopilot_still_merges_after_a_clean_merge_of_the_base`、
    `test_a_push_to_a_pr_autopilot_queued_waits_for_a_person_whose_task_merge_then_lets_it_go_on`)
62. Base branch を変えて始め直しても、フォルダを手で消した worktree を作り直しても、このマシンにしかない変更は消えない。前者は
    Blocked にしてわけを書き、後者はコミットを別のブランチに残す(`test_another_base_branch_never_costs_work_that_is_only_here`、
    `test_commits_of_a_worktree_deleted_by_hand_stay_on_a_branch_when_the_task_starts_again`)
63. レビューの途中で落ちた実行のあと、人が worktree に足したファイルとコミットは、次の開始で消えない。戻すのは、人が
    触っていない worktree だけで、戻した分もブランチに残る
    (`test_what_a_person_did_in_the_worktree_of_a_review_that_died_is_kept`、
    `test_only_the_reviewers_edits_in_the_worktree_are_undone_at_the_next_start_and_kept_on_a_branch`)
64. 競合の解消は、始める前から worktree にあった新しいファイルを、失敗しても消さず、うまくいっても PR に入れない
    (`test_new_files_a_person_left_in_the_worktree_survive_a_conflict_fix_and_never_join_the_pr`)
65. PR に見えていないコミットは、承認された PR と一緒にマージされない。task-hub が base をマージしたコミットだけは、前の push が
    失敗していても送る(`test_commits_the_pr_never_showed_are_not_merged_with_it`、
    `test_a_conflict_fix_whose_push_failed_is_pushed_and_merged_when_queued_again`)
66. 落ちた実行のエージェントは、次のエージェントが始まる前、カードが Blocked になる前に止まる。pid を書く前に落ちた実行の
    エージェントは始まらない。pid が別のプロセスに渡っていたら止めない
    (`test_an_agent_whose_run_died_while_starting_it_never_works_beside_the_next_one`、
    `test_an_agent_left_by_a_run_that_is_not_resumed_is_stopped_before_its_card_is_blocked`、
    `test_an_agent_left_behind_is_stopped_before_a_person_starts_the_card_again`、
    `test_the_agent_of_a_conflict_fix_that_died_is_stopped_before_the_queue_goes_on`、
    `test_a_process_that_got_the_pid_of_an_old_agent_is_never_stopped`)
67. レビューの段階に入ってから `snap` を書くまでの間に落ちた実行も再開する。その間に誰かがコミットしていれば再開しない
    (`test_a_run_that_died_as_its_review_began_is_resumed_unless_someone_committed_since`)
68. 再開を数えてから、その実行が始まる前に同期が落ちても、再開を使い切ったことにはならない。もう 1 回だけ始める
    (`test_a_resume_cut_short_before_its_run_began_is_made_once_more_and_not_counted_again`)
69. 前から落ちているワークフローが先に終わっても、同じマージのほかのワークフローが新しく落ちれば戻す
    (`test_a_workflow_red_before_the_merge_does_not_hide_one_that_fails_later`)
70. GitHub が Done にしたカードを 2 つの task-hub が同時に見ても、Done の出来事と通知は 1 つ。見て書く間は `moves/<id>.lock` を取る
    (`test_done_by_github_is_told_once_when_two_task_hubs_see_it_at_once`)
71. 利用の上限のあとの再開が GitHub の一時的な失敗に当たっても、カードは人に回らず、次の確認で再開する
    (`test_a_resume_after_a_usage_limit_that_github_does_not_answer_is_made_at_the_next_check`)
72. キューの push が GitHub の一時的な失敗に当たっても、カードは Blocked にならず、同じマージコミットをもう一度 push する
    (`test_one_push_of_the_queue_that_github_did_not_answer_is_made_again`)
73. 途中で落ちた base のマージは、task-hub が始めたと記録したものだけを取り消し、もう 1 回だけやり直す。中の変更はブランチに
    残る。人が始めたマージは取り消さない
    (`test_a_merge_a_conflict_fix_died_in_is_undone_and_made_once_more_and_nothing_in_it_is_lost`、
    `test_a_merge_a_person_began_in_the_worktree_is_never_undone`)

74. 相手のリポジトリの PR は、キュー、autopilot、列の移動、通知のボタンのどれでもマージしない
    (`test_10_a_partners_pr_is_never_merged_by_task_hub`)
75. 相手の PR は、task-hub が動かしたテストが通ったときだけ開く。エージェントの言葉は使わない
    (`test_2_an_agent_that_claims_its_tests_pass_opens_no_pr_when_they_fail`、
    `test_3_new_tests_that_pass_without_the_fix_open_no_pr`)
76. 読めなかったリポジトリは `no` にならず、判定は調べた版だけに効く
    (`test_find_never_says_no_for_what_was_not_read`、`test_a_verdict_counts_only_for_the_version_it_was_made_for`)
77. A の PR がマージされるまで B は始まらず、今の Affects の全部の相手と `task change clean` がそろうまで C は始まらない
    (`test_4_no_partner_card_starts_before_the_new_form_is_merged`、
    `test_5_the_old_form_goes_only_after_every_team_merged_and_the_owner_said_why`、
    `test_the_old_form_stays_while_affects_names_a_team_that_did_not_merge`、`test_a_reverted_fix_holds_the_removal`)
78. `task change start` と B の実行は、途中で kill してやり直しても、カードも PR も増えない
    (`test_9_start_again_or_after_a_kill_makes_nothing_twice`、
    `test_9_a_run_killed_after_it_opened_its_pr_opens_no_second_one`)
79. 版が変わると古い版の PR は止まり、新しい版の分には数えず、催促と知らせは 1 回ずつで、上限を超えると新しい AI は始まらない
    (`test_6_a_contract_changed_midway_stops_the_prs_of_the_old_version`、
    `test_an_edit_and_a_start_between_two_checks_stop_the_open_prs_all_the_same`、
    `test_7_silence_is_told_to_the_tie_break_person_and_is_no_yes`、
    `test_8_no_ai_starts_once_the_budget_of_the_change_is_used_up`)
80. `tests/fast.py` は、`tests/run.py` と同じテストを同じ条件で動かす。温めた Python で動かしたスクリプトの出力、終了コード、シグナル、
    終わりの処理は `python3` と同じで、同じテストの続けて動かす `bin/task` は違う hash の種を持ち、`task_hub.py` が読まないサブモジュールは
    読み込まれていない。後ろの実行と偽物のエージェントは、いつも本物の Python で起動する。失敗、時間切れ、途中で消えたテストは
    失敗に数え、何台かに分けても 1 件も落とさない。1 件が書いた偽物は、ほかのテストに移らないか、実行ごと失敗になる(`test_fast.py`)

## 10. テストの仕組み

- `tests/test_task.py`: `bin/task` を別プロセスで動かすブラックボックスのテスト。GitHub は 1 つの JSON ファイルを
  持つ偽物の `gh`、作業先は手元の bare リポジトリ、エージェントはゴールの `MODE:` で動きを変える偽物の CLI です。
  偽物の `gh` の `pr merge` は bare リポジトリに本当のマージコミットを作り、`mergeStateStatus` と REST の `mergeable_state` も
  bare リポジトリのブランチから計算します(マージキューのテスト)。`pr merge` はマージコミットを覚え、`pr view --json mergeCommit` で
  返します。`run list` は `db["runs"]` を `--branch` と `--commit` で絞ります(revert のテスト)。`db["run_jobs"]`(なければ動いて落ちたジョブ 1 つ)と `db["annotations"]` が cancel のわけを返し、`cancel_reads` が読んだ回数を残します。偽物のエージェントは競合の解消を Goal の `FIX=` で変えます。`MODE:slowtree` は子のプロセスを 1 つ持って待ち続け
  (グループごと止まるかのテスト)、偽物の reviewer の `REVIEW=edithang` は 1 回目だけ書き換えてから待ち続け(約束 2、18 のテスト)、`GOAL=hang` は
  goldfish の Goal Auditor として 1 回目だけ待ち続けます(約束 20 のテスト)。
  `MODE:hang` は黙って `sleep` を待ち、`MODE:busy` は黙って CPU を使う子を待ち、`MODE:silent` は自分が黙って止まり、
  `MODE:silentonce` は「# Resumed」のプロンプトでは `ok` と同じに終わります(watchdog のテスト)。
  再開のテスト(約束 17、18)は、`task _run` とエージェントを外から kill します。`MODE:slow` と `MODE:slowtree` は
  「# Resumed」のプロンプトでは `ok` と同じに終わり、`MODE:frozen` は再開でも待ち続け、`MODE:retryhang` は差し戻しの
  あとで待ち続けます。偽物の `gh` の `hang_status` は、カードをその Status に動かす呼び出しで 1 回だけ止まります(`finishing` の再開のテスト)。
  `MODE:longtest` は、Claude Code と同じく `CLAUDE_CODE_SHELL_PREFIX` を通して(`PISHELL` なら pi と同じく `group-shell -c` で)、
  自分のプロセスグループで 60 秒の長いテストを始めて待ち続け、再開ではその長いテストが残っているかを書いてから `ok` と同じに終わります(約束 17)
- `tests/test_change.py`: `task change` のテスト。`test_task.py` の偽物を使い、エージェントは `script.json` の台本どおりに
  ファイルを書く。相手のリポジトリのテストは本物の unittest で動く
- `tests/test_task.py`、`bench.py`、`durable_bench.py`、`live_board.py`、`media.py` は、環境から `REX_*`、`OSC7577_TOKEN`、`HERDR_*` を
  外し、`TASK_HERDR=0` と `TASK_REX=0` を入れます(Rex や herdr の中でテストを動かしても、本物にタブを開かない)。`test_no_test_environment_has_what_rex_or_herdr_set_in_their_panes` が確かめます。
  `tests/test_task_rs.py` も同じで、`OutsideDisplayTest` が確かめます
- 偽物の `rex`(`FAKE_REX`、`use_rex`): セッション、窓、block と、受けた引数を 1 つの JSON に持ちます。本物と同じく `PATH` には
  置かず、`in_rex` が入れるペインの環境変数だけがたどり着きます。`TASK_TEST_REX_DOWN` で終了コード 4、`TASK_TEST_REX_FAIL` で
  `window new` の失敗、読めない返事、返らない返事をまねます。タブのコマンドは記録するだけです。`RexTab`(`view_in_rex`)が
  それを偽の端末(PTY)で動かし、出た OSC 7501 を偽物の `rex` に渡します。`connect_rex_app` で、Rex のアプリがつながった形になります
- `tests/test_rex.py` の `RexDisplayTest`: テスト用に立てた本物の Rex サーバーで、ペインでの `task new`、ログのタブ、Blocked と
  In review の状態、`task done` で閉じること、サーバーを止めても実行が続くことを確かめます。Rex Server 1.1 以上がなければ skip(CI にはない)
- `tests/test_task.py` の `test_durable_runner_*`: B の実行役を `[agents] durable` と `[resume] durable` で動かす。モデルは
  pi-ai の faux provider(`durable/test/faux-agent.ts`。会話の記録だけから答えるので、kill -9 のあとの起動も同じに続く)。
  K1(エージェントのグループだけ)と K2(`task _run` ごと)で kill -9 して、In review まで続くことを確かめる。`durable/` を
  入れていなければ飛ばす。実行役そのものは `durable/` の `npm test`(同じ faux provider。ツールの途中の kill、ロック、
  `restart_limit`、ログイン)
- `tests/test_install.py`: インストーラ、`doctor`、アンインストール
- `tests/test_windows.py`: Windows だけ(GitHub Actions の windows-latest)。`windows/install.ps1` の段階と
  `windows/doctor.ps1`(診断。ユーザーフォルダーの下のファイルを何も変えないことも確かめる)は、
  一時的なユーザーフォルダー、偽物の GitHub Releases(手元の HTTP サーバー)、HKCU の下のテスト用の鍵を
  ユーザーとマシンの環境(PATH)にして動かし、本物の PATH を変えない。CI の `standard-user` のジョブは、同じテストを
  管理者でない標準のユーザーで動かす(`tests/ci/as-standard-user.ps1`。タスク スケジューラでそのユーザーとして)。
  Kiro の CLI は、ユーザーフォルダーの下の `AppData\Local\Programs\Kiro\bin\kiro.cmd` に置く偽物(`TASK_TEST_IDE_CLIS`。
  空の値は PowerShell から見えないので、テストは「ない」を存在しないパスで表す)。`%TEMP%` も同じフォルダーの下にする。
  拡張の追加、外した拡張が戻らないこと、失敗しても進むこと、アンインストールを確かめる。拡張の追加は、日本語と空白の
  あるユーザーフォルダーで動かし、`kiro.cmd` が受け取った `.vsix` の場所が元のままかも見る
- `tests/live_board.py`: テストではない。本物の GitHub の試験用ボードで、カードを 1 枚 PR まで進めて片付ける
  (windows.yml の `live`。ボタンで動かす。[release.md](../release.md#windows-を本物のボードで確かめる))
- `tests/ci/scope.py`: CI のジョブの最初のステップ。PR が変えたファイル(base との分かれ目から。名前の変更は前と後の両方)が
  全部 docs(一番上の Markdown、`docs/`、`site/`、`assets/`)なら `docs_only=true` を `$GITHUB_OUTPUT` に書く。base がない
  (main への push、手動実行)か変更がなければ `false`。`true` のとき、`macos` の `test` は `DOCS_TESTS`(docs を読むテスト)
  だけを動かし、`windows` の `test` と `standard-user` は判定だけで通る。docs のほかが `rust/` と `tests/test_task_rs.py`
  だけなら、`docs_only=false` の次に `rust_only=true` も書く(ほかのときは書かない)。このとき `macos` の `test` は cargo、
  Ruff、`RUST_TESTS`(task-rs のテスト、それが 1 件以上あることを確かめるテスト、`DOCS_TESTS`)を動かし、`windows` の 2 つは判定だけで通る。止めるのはステップだけで、ジョブの名前と結果は
  いつも返るので、マージキューの `pr_checks` と `ci-wait` は変えていない。`tests/test_ci.py` が判定と workflow の作りを確かめる
- `tests/ci/local.py`: `[merge] <repo>.local_ci` で動かす、task-hub 自身のテスト。`scope.py` の `decide` で範囲を決め、
  `macos.yml` の `test` と同じコマンドを同じ順に動かし、最後に `local-ci: <n> passed, <n> failed, <n> skipped` を出す。
  道具が PATH になければ、何も動かさずに失敗する。`tests/test_ci.py` の `LocalTest` が、`STEPS` と `macos.yml` のずれを見つける
- 手元のテストのテストは、偽物のコマンド `FAKE_LOCAL_TESTS`(別のセッションに出た子を残す)と、偽物の `gh` の `pr comment`、
  `merge_refused`、PR の `head_repo` と `author` を使う
- `tests/test_run.py`: `tests/run.py` そのもの(既定の並べる数、低い優先度、全部のテストのロック、出力の文字コードで書けない失敗の表示)。Windows の CI でも動く
- `claude/task-board/hooks/*.test.tsx`(`claude plugin test`)、`kiro/board-extension/test`(`npm test`。偽物の `vscode` と
  一時的な git リポジトリで、Goal、変更、ログのコマンドを動かす)。`kiro/board-extension/test/host/check.mjs` は、VSIX を
  本物の VS Code か Kiro の使い捨てのプロファイルに入れて同じ流れを確かめる(`suite.cjs`)。そのあと、ふつうに開いた
  ウィンドウを DevTools(`cdp.mjs`)で外から動かし、判断の画面の中身、キー、確かめ、次のカード、時間を見る(`decide.mjs`)。
  どちらも手で動かす。`npm test` には入らない
- `python3 tests/run.py`: テストを 1 件ずつ別プロセスで 2 つずつ、低い優先度で動かす(約 8 分)。GitHub Actions の `macos` は
  `-j 4` で 4 つずつ(`windows` は `unittest` で 1 件ずつ)。全部のテストは 1 台に同時に 1 つ
  (一時ディレクトリの `task-hub-tests.lock`、持ち主の pid が死んでいれば取り直す)
- `python3 tests/fast.py`: 同じテストを少ない CPU で動かす(試し中。必須のチェックは使わない)。`main` が温めた Python
  (`fast_zygote.py`)をいくつか起動し、テストのファイルごとに `Nursery` を 1 つ fork する。`Nursery` はそのファイルだけを読み、
  `run_all` が頼むテスト 1 件ごとに fork する。`serve_modules` が、`SERVED` の偽物の `#!` を `fast_stub.c` を cc でビルドしたものに替え、
  `subprocess.run` で終わりまで待つ `bin/task` も温めた Python に渡す(`served_run`、`ask`)。通信は `/tmp/fast*/zygote<番号>` の
  UNIX ソケットで、標準入出力の fd も渡し、`waitpid` の結果が返る。`Programs` は同じ中身の偽物を 1 つのファイルへの
  ハードリンクにし(macOS の検査を 1 回にする)、終わりに中身を照合する。`git_first` はボードのテストだけに、xcrun を通さない git を
  見せる。全部のテストのロックは `run.py` と同じものを取る。費用の内訳と届いていない所は [fast-tests.md](../fast-tests.md)
- `.github/workflows/macos-fast.yml`: `fast.py` を Mac 4 台で動かす。`result` が `fast.py --check` で、全部のテストが 1 回ずつ動き、
  決めた理由(Windows、Linux、Rex のない Mac)のほかで飛ばしたテストがないことを確かめる。必須ではない
- `tests/faults.py`: `run.py` と `fast.py` の見つける力を比べる。`score` は種から作った隠した不具合、`past` は `tests/past_bugs.json` の
  過去の不具合を、`/tmp` の使い捨ての clone に入れて動かす。macOS では `sandbox-exec` の中で動かす。テストではない
- `tests/bench.py`: 弱い PC 向けの計測。使い捨ての HOME と偽物の `gh` で、1 度に 1 プロセスずつ動かす([benchmark.md](../benchmark.md))。テストではない
- `tests/durable_bench.py`: 止まった実行の再開の A、B、C を、本物のエージェントとモデルで比べる実験。使い捨ての HOME、偽物の `gh`、手元の bare リポジトリで、
  同じ課題を同じ落とし方(T1〜T4 × K1〜K3)で 63 回動かし、1 回ごとに 1 行の JSON を残す([durable-runs-comparison.md](../durable-runs-comparison.md))。テストではない
- `tests/media.py`: README と LP の画像を撮る。使い捨ての HOME、偽物の `gh`、ゲートで待つ偽物のエージェントで、架空のカードを
  Ready からマージまで動かし、mod の盤は `claude plugin test`、Kiro の盤は node で、それぞれのコードに描かせる。Chrome で撮り、
  ffmpeg で GIF、WebM、AVIF にして `assets/media/` に置く([media.md](../media.md))。テストではない。`tests/test_media.py` が、
  置いた画像の大きさと写してはいけないものを確かめ、カードを 2 回動かして同じ文字になることを確かめる
- `tests/test_site.py`: LP(`site/`)の HTML、CSS、JS を、ブラウザを使わずに読んで確かめる。task-hub の動きには関わらない。
  GitHub Actions の `pages`(`.github/workflows/pages.yml`)は、これが通ってから LP を GitHub Pages に出す
  ([site/README.md](../../site/README.md))
