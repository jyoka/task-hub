# Rex への移行(task-hub を Rex の中で使う)

設計メモです(2026-12-28)。「タスクの分け方」の A から G は入りました。今の動きは [lld.md](../lld.md) が正です。

D で、このメモと変えたところは 3 つです。

- `whoami` の答えにはセッションの名前がないので、`here()` は `ls` も呼びます(2 回)
- 記録の `server` は `REX_SERVER` ではなく、`whoami` の `endpoint` です。`rex server run` で立てたサーバーのペインには
  `REX_SERVER` がなく、`REX_SERVER` の相手がいないと Rex は黙って既定のサーバーにつなぐためです
- `available` は、warning にカードの番号を出すために `t` も受け取ります

E で決めたこと、このメモに足したことは 3 つです。

- Windows では断ります。裏の実行は別の見えないコンソールで動き、`CTRL_BREAK_EVENT` も届かないためです(推測。Windows の実機では確かめていない)
- 2 回目の `task stop` は何も送りません。1 回目の後始末(push、PR)を途中で切らないためです(`runs/<id>.json` の `stopping`)
- `task _fix`(競合の解消)にも送ります。`alive` が同じく実行とみなすためです

カード B の結果(#486)は、この作りのままでよいというものでした。Rex のサーバーを止めても実行は続き、再起動のあとも
セッションと block の id は同じです。ログの中の OSC 7501 が Rex に届くことは、D では受け入れました(F で防いだ)。

F で決めたこと、このメモと変えたところは 4 つです。

- **Rex のタブは In review でも閉じません。** 閉じると、Rex が `done` の印と通知を取り消すためです。macOS の通知も省くので、
  閉じると何も残りません。Done か次の開始で閉じます。窓は `--keep-open` で開き、`_view` が終わってもタブを残します
- 通知を省くのは、Rex のアプリがつながり、そのタブの状態を Rex が受け取ったと確かめたときだけです(`RexDisplay.told`)。
  Blocked と In review だけが対象です。Done では省きません(タブがすぐ閉じるため)
- `error` は、カードが In progress のまま実行のプロセスが消えたときです。Ctrl-C や準備の失敗でも、カードが Blocked になれば `blocked` です
- iPad は確かめないまま、Mac だけの利点で作りました(持ち主が 2026-12-28 に決めた)

2026-12-30 に、持ち主が「決まったこと」の 2 を変えました。頼んだ場所の記録がないカードも、Rex が動いていれば Rex のタブに
開きます。ボードで承認したカードを `task watch` が始めたとき、動いたままの herdr に開いて、Rex からは見えなかったためです。
設定は足さず、Rex のアプリで開いているセッションを使います(`Display.anywhere`)。

持ち主は、作業の場所を Ghostty と herdr から Rex(Superlogical のターミナル)に移すつもりです。このメモは「task-hub を
Rex の中で使えるようにするには、何を、どの順で変えるか」を決めます。並行の設計 [task-rs-decision-view.md](task-rs-decision-view.md)
(PR #215。まだ main にない。判断の画面を task-rs に移す)とは役目を分けます。あちらは「判断する画面」、こちらは「実行を見せる場所と通知」です。

## 何を、なぜ

### 困っていること

- task-hub は実行ごとに herdr のタブを開き、そこで `task _run` を動かす。Rex には herdr 互換の層がない。Rex の中で
  作業すると、実行のタブは Rex に出ない
- `/task` を頼んだ場所(herdr の `HERDR_WORKSPACE_ID`)の隣にタブを開く仕組みも、Rex では働かない
- 通知は、herdr が動いていれば herdr にだけ出る。Rex だけを見ていると気づかない
- Rex のサーバーを再起動すると、Rex の中のふつうのプログラムは止まる(#463 で確かめた)。実行を Rex の中で動かすと、
  再起動のたびに「1 回だけの再開」を使う
- task-rs の `tui` は、エージェントから起動されると herdr のペインを分けて開く。Rex では開けない

### やること

1. 「表示役」の差し替えの口を `bin/task_hub.py` に作る。今の herdr をその 1 つにする(動きは変えない)
2. Rex の表示役を足す。Rex では実行をバックグラウンドで動かし、Rex のタブはログを追う表示だけにする
3. `task stop <番号>` を足す。タブの Ctrl-C の代わり。Rex でも、herdr のないマシンでも使える
4. Rex で今すぐできる移行の手順を docs に書く(コードは変えない)
5. あとで: Rex の Activity に出す(Program Status Protocol、OSC 7501)。task-rs を Rex の中で横に開く

### やらないこと

- Rex の block(`rex/`)に `task` の操作の method を足すこと。rex/README.md の決めのまま
- 複数のマシンで task-hub を動かすこと。1 つの Project は 1 台で使う(design.md の既知の制限)のまま
- Rex のサーバーの中で実行を動かすこと(下の「作りの案」の b1。選ばない理由もそこ)
- herdr の表示役の動きを変えること。herdr の利用者は今のまま使える
- `rex run --host` で別のマシンに実行を置くこと
- GitHub の呼び出しを増やすこと
- tuios の対応(別の作業の未追跡のメモ `tuios-support.md`)。ただし、そのメモの「相手を記録する」考えは、この口に入る

## 確かめたこと、読んだだけのこと、推測、不明

### この Mac の Rex で確かめたこと(2026-12-28、Rex Server 1.1.0-preview.4)

使い捨てのセッション `taskhub-design-test` だけで試し、最後に `rex kill` で消しました。「Onboarding」には触っていません。

| 試したこと | 結果 |
|---|---|
| `rex run` で開いた block の環境変数 | `REX_BLOCK`(その block の id)、`REX_SERVER`(unix socket)、`REX_BIN_DIR`、`REX_APP`、`TERM_PROGRAM=rex`、`OSC7577_TOKEN` が入る。`PATH` に `REX_BIN_DIR` が入り、`rex` が見つかる |
| `--shell=none` で開いた block | 同じ変数が入る。ログインシェルの設定は読まないが、`PATH` の先頭に `REX_BIN_DIR` がある |
| `-s <block の id>` | その block のセッションに窓が開いた(セッションは増えなかった) |
| `rex window new <名前> --focus=false --keep-open --shell=none --json -- <コマンド>` | `window_id` と `block_ids` が返る。`block call ... process` で終了コードが読める |
| `--keep-open` なしでコマンドが終わる | block と、その block だけの窓が消える |
| `rex block close` で閉じる | 中のプログラムに SIGHUP が約 0.02 秒で届き、約 1 秒のうちに消えた(herdr は約 0.5 秒。lessons.md) |
| 閉じたのが窓のただ 1 つの block | 窓も消えた |
| block の中から OSC 7501(`state=blocked:kind=question:app=task-hub:title=...:msg=...`)を出す | `com.superlogical.terminal.program_status` にその記録が出た |
| Claude Code の SessionStart の hook(`rex __internal session-start --agent claude`)を、偽の入力で、自分のセッションのプロセス(task-hub のエージェントと同じ形)からと、ふつうに、動かす | どちらも `program_resume_records` は空のまま。hook は「Rex の中にいる」という文を出すだけだった。親が本物の `claude` ではないので、本物で記録が付くかは分からない |
| `rex config check` の resume rules | 8 つ(claude、codex、copilot、crush、gemini、opencode、pi、vibe)。どれにも `detect:` の行がない |
| `rex skill status` | Claude Code と Codex に Rex の skill と hook が 1 つずつ入っている(もう 1 つの hook は missing) |
| `rex ls --json` などの時間 | 1 回約 0.01 秒 |
| 動いていないサーバーに `--autostart=false` で呼ぶ | 終了コード 4、`no Rex server is running at ..., and autostart is disabled` |
| サーバーの状態 | 1.1.0-preview.4。plugin `task-hub` は running(`rex server status`) |

### コードで確かめたこと

| こと | 場所 |
|---|---|
| herdr の部分は `herdr`、`herdr_available`、`herdr_json`、`remember_where_asked`、`read_asked`、`task_workspace`、`close_herdr` と、`start_run` の中のタブとランチャー | `bin/task_hub.py` の「herdr」の節、`start_run` |
| herdr がなければ `start_logged` でバックグラウンド(ログに追記、`start_new_session`) | `start_logged` |
| `task _run` は In review でタブを閉じ、Blocked では残す | `run_task` の終わり |
| `cleanup`(Done、`task done`)もタブを閉じる | `cleanup` |
| 通知は herdr が動いていれば herdr だけ、なければ osascript など。待たない(切り離す) | `notify` |
| エージェントは自分のセッションで動き、制御端末がない。stdout は `task _run` へのパイプ | `agent_process`、`AGENT_GROUP` |
| herdr のランチャーは `exec env K=V ... task _run` で、ペインの環境に足すだけ(消さない) | `start_run` |
| `herdr` の呼び出しに時間切れがない | `run` を `timeout` なしで呼ぶ |
| task-rs は `runs/<id>.json` を `serde_json::Value` で読み、`tab`、`workspace`、`asked/` を読まない | `rust/src/main.rs`、`rust/src/tui.rs` |
| task-rs の `g`(Lazygit)は端末を貸すだけで、herdr を使わない | `rust/src/tui.rs` の `lazygit` |
| task-rs の `open_in_herdr_pane` は `HERDR_PANE_ID` があり、端末がないときだけ動く | `rust/src/tui.rs` |
| テストは `TASK_HERDR=0` で herdr を切るが、環境の `REX_*`、`OSC7577_TOKEN` は外していない | `tests/test_task.py` の `setUp` |
| `task log` に追いかける機能はない(最後の 40 行か `--full`) | `cmd_log` |
| 実行を止めるコマンドはない。止めるのはタブの Ctrl-C だけ | `COMMANDS` |

### 文書で読んだだけのこと(superlogical.com/rex/docs、`rex skill show`、`--help`)

- Program Status Protocol(OSC 7501): 状態は `idle`、`working`、`done`、`blocked`、`error`。Rex はセッションの一覧の印、
  見えていないタブの頭の印、Lua の出来事に使う。スマートフォンへのプッシュは「これから」。`working` と `blocked` の記録は、
  そのプロセスが終わると消える。`done` と `error` は残る
- Program Resume Protocol(OSC 7577): プログラムが `OSC7577_TOKEN` で署名して、再起動のあとのコマンドを知らせる。
  Rex は信頼の決まり(resume rules)に合うものだけを再起動のあとに動かす
- サーバーを再起動すると、セッション、タブ、ペインとラベルは戻る。プログラムは、OSC 7577 を出したもの、`detect` の決まりに
  合う前面のプログラムだけが戻り、ほかは新しいシェルになる。前面でない(バックグラウンドの)プログラムは検出しない
- Claude Code は「Rex の hook が会話を知らせる」ので戻る。Pi は 1.6.1 より後の版が自分で知らせる
- アプリの設定に、Activity の状態ごとの通知(タブ、Dock の印、システムの通知、音)がある(`rex -C <アプリ> actions` の名前)
- `rex open` は Rex のアプリの側のマシンで URL を開く
- `rex run --env` は「端末と一緒に保存する。秘密には使わない」
- つながった端末は、サーバーでできることを全部できる(#463 のレポート)

### カード B(#486)で確かめたこと(2026-12-28)

はじめは「推測」「不明」としていた点です。

| こと | 結果 |
|---|---|
| Rex のサーバーを止めたときの、バックグラウンドの実行(`start_new_session`) | 止まらない。同じ pid で動き続けた。SIGHUP も SIGTERM も届かなかった(SIGTERM で止めた場合だけを試した) |
| 再起動のあとのセッションと block の id | 同じ。窓の名前も同じ。中のプログラムは新しいシェルになった |
| herdr のペインの OSC 7501 | 字は出ない。herdr は対応の問い合わせにも答えない。Ghostty だけの場合は試していない |
| 本物の `claude -p` と Rex の再開の記録 | 付かない。`REX_BLOCK` と `OSC7577_TOKEN` を渡しても、外しても同じ |
| Mac のアプリでの OSC 7501 | `blocked`、`done`、`error` は、タブの印、Dock の数字、macOS の通知に出る。`working` は印だけ |
| `--focus=false` | セッションの見ている窓も、アプリの窓も変わらない |

カード F で、もう 3 つ確かめました(2026-12-29)。

- タブ(block)を閉じると、Rex は出した通知を取り消す。`idle` に変わったときも同じ
- `--keep-open` のタブなら、プログラムが終わっても `done` の印と通知は残る
- `blocked` のまま `msg` だけを変えても、通知はもう出ない

### 不明

- iPad での見え方と、Activity の一覧の中身
- アプリが見ているセッションに `--focus=false` で開いたときの画面
- Rex の Windows 版での CLI の形

## 今の herdr と、Rex で困ること

| できること | herdr(今) | Rex(コードを変えない今) | Rex(この設計のあと) |
|---|---|---|---|
| 実行ごとのタブ | タブで `task _run` を動かす | 出ない。実行はバックグラウンド(herdr が止まっているとき) | ログを追うタブ(`tail -F`)。実行はバックグラウンド |
| 頼んだ場所に開く | `HERDR_WORKSPACE_ID` を `asked/<id>.json` に記録 | 働かない | `REX_BLOCK` のセッションを記録して、そこに開く |
| 頼んだ記録がないカード(スマートフォン、トリガー) | checkout のある workspace、なければ専用の workspace | - | タブを開かない(決めてほしいこと 2) |
| タブを閉じる | In review で閉じる。Blocked は残す。名前で確かめる | - | 同じ。block の id と窓の名前で確かめる |
| 通知 | herdr の通知。なければ osascript | herdr が止まっていれば osascript | 同じ。あとで OSC 7501(カード F) |
| 実行を止める | タブで Ctrl-C | 手で `kill -INT <pid>` | `task stop <番号>`(カード E) |
| task-rs の Lazygit(`g`) | 端末を貸す | 動く(herdr を使わないため) | 動く |
| task-rs をエージェントから開く | herdr のペインを分ける | 端末がないと失敗 | `rex split`(カード G) |
| launchd の `task watch` | herdr のタブを開く | バックグラウンド | 頼んだ場所が Rex なら Rex のタブ |
| 表示役の再起動 | herdr のサーバーが止まるとタブの実行も止まり、1 回だけ再開 | 実行は Rex の外なので止まらない(推測) | 同じ。Rex の再起動は実行に触らない |

## 作りの案

| 案 | 中身 | 決定事項 4(処理の流れに相手の名前の分岐を持たない) | 決定事項 6(表示役であって依存先ではない) | 困るところ |
|---|---|---|---|---|
| a. herdr 互換の shim | `herdr` という名前のスクリプトが、herdr の CLI を Rex の CLI に訳す。`bin/task` は変えない | `bin/task` に分岐は入らない | 守る | Rex のペインには `HERDR_ENV`、`HERDR_WORKSPACE_ID` がないので、頼んだ場所が記録されない(シェルの設定で偽の変数を入れることになる)。`pane list` の `cwd` は block ごとに `pwd` を聞く。`notification show` は Rex に当てるものがない。本物の herdr と PATH で取り合う(tuios のメモの穴 1)。2 つの CLI の JSON の形に追いつき続ける |
| b. 表示役の口(おすすめ) | `bin/task_hub.py` に「表示役」の小さな部品を作る。herdr と Rex を並べる。どちらを使うかは、頼んだ場所の記録で決まる | 流れは `display_for(t)` の結果の `open`、`close` を呼ぶだけ。名前はそれぞれの部品の中だけ。つなぎ手(`TeamGitHub`)と同じ作り | 強める。Rex では、タブを閉じても Rex を再起動しても実行に触らない | コードが増える(下の見積もり)。herdr と Rex でタブの意味が違う(herdr は実行、Rex は表示) |
| c. 表示役を使わない | Rex ではバックグラウンドだけ。見るのは task-rs、`task log`、`tail -F` | 変えない | 変えない | 頼んだ場所の隣にタブが出ない。止める手段がない |

b の中に、Rex のタブで何を動かすかで 2 つの形があります。

| 形 | 中身 | よいところ | 困るところ |
|---|---|---|---|
| b1. タブで実行 | herdr と同じく、Rex のタブで `task _run` を動かす | タブの Ctrl-C で止められる。herdr と同じ動き | Rex の再起動のたびに実行が止まり、1 回だけの再開を使う。2 回目は Blocked。エージェントがタブの `REX_BLOCK` と `OSC7577_TOKEN` を受け継ぎ、Rex の再開とぶつかりうる(下の「再起動」) |
| b2. タブは表示だけ(おすすめ) | 実行は今のバックグラウンド(`start_logged`)。タブはログを `tail -F` で追う | Rex の再起動、タブを閉じる、iPad の接続が切れる、のどれも実行に触らない。再開の回数を使わない。ランチャーのファイル(API キー)も要らない | タブの Ctrl-C は実行を止めない(`task stop` が要る)。タブで Blocked の質問に答えることはできない(今もできない) |

### おすすめ: b2(表示役の口と、表示だけの Rex のタブ)

理由:

- 決定事項 6 をそのまま強められる。Rex は、herdr 以上に「つないで見るもの」です(サーバー型、ほかの端末からつなぐ)。
  見る場所の都合で実行が止まらないほうがよい
- Rex のサーバーの版を上げるには、再起動が要ります(#463、rex/README.md)。持ち主は block の plugin のために snapshot の
  チャンネルを使っています。rex/README.md はこれを「頻繁で、不安定かもしれない版」と書きます。b1 では、上げるたびに
  実行の「1 回だけの再開」を使います
- エージェントが Rex のペインの中にいないので、Rex の再開の決まり(Claude Code の hook、Pi の自己申告)とぶつかる道がない
- 決定事項 4 を崩さない。流れから見えるのは表示役の部品だけです
- a は、Rex の作り(セッション、窓、block、環境変数)を herdr の形に押し込むことになり、壊れやすい

まずは c(コードを変えない)で移り始め、b2 を足していく順にします(下の「今すぐできる手順」と「タスクの分け方」)。

## 変わる部品(HLD)

| 部品 | 役割 | 書いてよいもの |
|---|---|---|
| 表示役(新規、`bin/task_hub.py` の中) | 実行の場所を見せる。`herdr`(タブで実行)と `rex`(ログを追うタブ)の 2 つ。どれを使うかは頼んだ場所の記録で決める。使えなければバックグラウンドだけ。失敗しても実行、watch、コマンドを止めない | 自分が開いたタブだけを閉じる。`asked/<id>.json`(今と同じ書く者) |
| `task stop <番号>`(新規コマンド) | 動いている `task _run` に SIGINT を送る。タブの Ctrl-C と同じ扱い(途中までを push して Blocked) | そのタスクの実行のプロセスへのシグナルだけ |
| `task _run`(変更) | In review で表示役のタブを閉じる(今は herdr だけ) | 今と同じ |

```mermaid
flowchart LR
    subgraph core["bin/task_hub.py"]
        asked["remember_where_asked(変更)<br/>herdr か Rex の、頼んだ場所を記録"]
        pick["display_for(新規)<br/>記録から表示役を選ぶ"]
        start["start_run(変更)<br/>表示役の open、なければバックグラウンド"]
        close["close_display(変更、もとは close_herdr)"]
        stop["task stop(新規)"]
        hd["HerdrDisplay(新規。中身は今の herdr の関数)"]
        rd["RexDisplay(新規)"]
    end
    herdr["herdr<br/>タブで task _run"]
    rex["Rex のサーバー<br/>窓で tail -F ログ"]
    bg["task _run<br/>バックグラウンド(今の start_logged)"]
    asked --> pick
    pick --> start
    start --> hd
    start --> rd
    hd --> herdr
    rd --> rex
    rd -. "実行は" .-> bg
    start -. "表示役なし" .-> bg
    close --> hd
    close --> rd
    stop -- "SIGINT" --> bg
```

hld.md の 2 章と 3 章の herdr の箱は「表示役(herdr、Rex)」になります。

## 流れ(LLD)

### 表示役の部品

| 部品 | 中身 |
|---|---|
| `Display`(新規) | 表示役の形。`name`、`here()`(呼んだプロセスがその表示役の中なら、頼んだ場所の記録を返す)、`available(asked)`、`open(t, asked, here_dir, cmd)`(開いた id を `t` に入れる。実行を自分で動かしたかを返す)、`close(t, asked)`、`scrub`(実行に渡さない環境変数の名前) |
| `HerdrDisplay`(新規) | 今の `herdr`、`herdr_available`、`herdr_json`、`task_workspace`、`close_herdr`、`start_run` の herdr の部分を移すだけ。動きは変えない |
| `RexDisplay`(新規) | 下の表 |
| `display_for(t)`(新規) | 頼んだ場所の記録の表示役が使えればそれ。記録がなければ herdr が動いていれば herdr(今と同じ)。どれもなければ `None`(バックグラウンド) |
| `remember_where_asked`(変更) | 表示役を順に `here()` で聞き、最初に答えたものを記録する。順は herdr、Rex(herdr のペインの中の Rex、またはその逆は、内側のほうが先に答える。下の「入れ子」) |
| `close_display(t)`(変更、もとは `close_herdr`) | `runs/<id>.json` の `display` の表示役の `close` |
| `start_run`(変更) | 下の図 |

`RexDisplay` の中身:

| 関数 | 中身 |
|---|---|
| `here()` | `REX_BLOCK` があるときだけ。`$REX_BIN_DIR/rex --autostart=false whoami --json` でセッションの id と名前を読む。`{display: "rex", workspace: <セッションの id>, label: <セッションの名前>, bin: <rex のパス>, server: REX_SERVER}` |
| `available(asked)` | 記録の `bin` が実行でき、`ls --json` に記録のセッションがある |
| `open(...)` | `rex window new -s <セッション> "#<id> <タイトル>" --focus=false --shell=none -c <フォルダ> --json -- tail -n 200 -F <ログ>`。返った `block_ids[0]` を `t["tab"]`、セッションを `t["workspace"]` に入れる。実行は自分で動かさない(`start_run` が `start_logged` を呼ぶ) |
| `close(t, asked)` | `session inspect <セッション> --json` で、その block を持つ窓の名前が `#<id> ` で始まるときだけ `block close` |
| `scrub` | `REX_BLOCK`、`REX_SESSION`、`OSC7577_TOKEN` |

どの呼び出しにも `--autostart=false` と `--timeout 5s` を付け、`run(..., timeout=10)` で呼びます。launchd の `task watch` が
ログインの直後に Rex のサーバーを起こさないためと、固まった Rex で watch を止めないためです。

### 開始(`start_run`)

```mermaid
sequenceDiagram
    autonumber
    participant S as start_run(task watch、task start)
    participant A as asked/番号.json
    participant R as Rex のサーバー(rex CLI)
    participant F as runs/番号.json
    participant GH as GitHub
    participant Run as task _run(バックグラウンド)
    S->>A: 読む(display: rex、セッション、bin、server)
    S->>R: ls(セッションがあるか)
    S->>F: 前の実行の display で close(relaunch のとき、前のタブ)
    alt Rex が使える
        S->>R: window new(tail -F ログ)
        R-->>S: block の id
    else 使えない、失敗した
        S->>S: warning を 1 行。tab は空
    end
    S->>F: save_run(display、tab、workspace)
    S->>GH: set_status(In progress)
    S->>Run: start_logged(環境から scrub の名前を外す)
    Run->>Run: 実行、In review か Blocked
    opt In review
        Run->>R: session inspect、block close(自分の記録のタブだけ)
    end
```

- タブを開いてから `save_run` し、そのあと実行を始めます。`runs/<id>.json` を書くのは、`task _run` が始まるまでは `launch`、
  そのあとは `task _run` だけ、のままです(lld.md 6 章)
- `tail -F` はログのファイルがまだなくても待ちます。実行の最初の行から見えます
- herdr の表示役は今のまま(タブ、ランチャー、始まったかを確かめる、始まらなければ Blocked)
- どの表示役でも、`start_logged` とランチャーに渡す環境から、全部の表示役の `scrub` の名前を外します。流れに名前は出ません

### 入れ子

herdr を Rex のタブの中で動かすと、そのペインには `HERDR_ENV` と `REX_BLOCK` の両方があります(推測。herdr のペインは Rex の
block の中のプロセス)。そのときは内側の herdr を記録します。持ち主が見ているのは herdr の画面だからです。`remember_where_asked`
は herdr を先に聞くので、そうなります。

### task stop

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた(Rex のシェル、iPad から)
    participant T as task stop 12
    participant F as runs/12.json
    participant Run as task _run 12
    You->>T: task stop 12
    T->>F: pid を読む
    T->>T: alive(pid が task _run 12 のまま)
    T->>Run: SIGINT
    Run->>Run: Ctrl-C と同じ(エージェントを止め、途中までを push、Blocked)
    T-->>You: stopping: task 12 (pid ...). The card goes Blocked
```

- 動いていなければ `task: #12 is not running on this machine (no-op)`
- `[sandbox] mode = user` でも、`task _run` はあなたのユーザーなので届きます
- Windows は SIGINT を送れないので、`CTRL_BREAK_EVENT` を送るか、断るかは実装で決めます(推測: 断って `task log` を案内する)

### 再起動と再開(問い 3)

おすすめの b2 では、実行は Rex の外です。Rex のサーバーを再起動しても、実行は止まらず、再開の回数も使いません(推測。カード B で
確かめる)。ログを追うタブは、新しいシェルで戻ります(文書)。次の開始か `cleanup` が、記録の id と窓の名前で閉じます。

b1(タブで実行)を選んだ場合の話も書いておきます。

- 再起動は、タブを閉じたのと同じ SIGHUP です(タブを閉じたときは確かめた)。次の同期が段階から 1 回だけ再開します
  (決定事項 7、durable-runs.md)。同じ実行の中で 2 回目の再起動があれば Blocked です
- Rex の再開とぶつかる道は 3 つあります
  - `detect` の決まり: 組み込みの 8 つに `detect` はなく(確かめた)、タブの前面は `task _run`(python)です。検出されません
  - Claude Code の hook: 偽の親で試した限り、記録は付きませんでした。本物の `claude -p` では不明です
  - Pi の自己申告: `OSC7577_TOKEN` を受け継ぐと、自分の出力に OSC 7577 を出しうる(推測)。task-hub の `say` がそれを
    タブに出すと、Rex が「再起動のあとに `pi --session <id>` を動かす」記録を持ちうる
- ぶつかると、Rex がタブで会話を対話で再開し、task-hub の再開も同じ会話を `[resume]` で続け、同じ worktree に 2 つの
  エージェントが入ります。lld.md 9 章の「同じ worktree で 2 つのエージェントを動かさない」を破ります
- `scrub` で `OSC7577_TOKEN` と `REX_BLOCK` を外せば、この道はなくなります。b2 でも同じ外し方をします(`task start` を Rex の
  シェルで打つと、バックグラウンドの実行も変数を受け継ぐため)

持ち主が対話で使う Claude Code(`/chief` など)が Rex の再起動のあとに戻るのは、task-hub とは関係なく、よいことです。

### 通知(今は変えない)

- `notify` は今のままです。herdr が動いていれば herdr、なければ osascript。席を外しているときは ntfy(notifications.md)
- Rex に移りきって herdr のサーバーを止めれば、macOS の通知になります。Rex のアプリの外の通知なので、iPad には届きません
- herdr が動いたまま Rex だけを見ていると、通知を見落とします。移行の間は herdr を Rex のタブの中で開いておくか(下の手順)、
  tuios のメモの「herdr の通知が失敗したら OS の通知」を入れるかです
- Rex から通知を出す CLI や API は見つかりませんでした(`rex api list`、`rex actions`、アプリの actions)。Rex に状態を知らせる
  方法は、ターミナルの中のプログラムが出す OSC 7501 だけです(確かめた)。launchd の watch や、切り離した `notify` の子には
  ターミナルがないので出せません
- カード F(あとで): ログを追うタブの中身を `tail -F` から `task _view <番号>` に替え、その中から OSC 7501 を出します。
  動いている間は `working`、Blocked で `blocked`(`kind=question`、理由を `msg`)、Ctrl-C や失敗で `error`。
  OSC 7501 はどのターミナルにも出してよい汎用の約束で、Rex の名前はコードに出ません

## データ

| ファイル、欄 | 書く者 | 読む者 | 形式 |
|---|---|---|---|
| `state/asked/<id>.json`(変更) | `remember_where_asked`(`task new`、`task`、`task start`、`task intake` の登録。今と同じ) | `display_for`、各表示役の `available`、`open`、`close` | `{workspace, label}` に、任意の `display`(`"rex"`。ないときは herdr)、`bin`、`server` を足す。Rex では `workspace` がセッションの id、`label` がセッションの名前。`write_atomic` のまま |
| `state/runs/<id>.json` の `display`(新規、`RUN_KEYS`) | `launch`(`start_run`) | `close_display`(`task _run` の In review、`cleanup`、次の `start_run`) | `""`、`"herdr"`、`"rex"`。空で `tab` か `workspace` があれば herdr(今の記録) |
| `state/runs/<id>.json` の `tab`、`workspace`(意味が広がる) | 同上 | 同上 | `display` の表示役の id。Rex では `tab` が block の id、`workspace` がセッションの id |
| `share/run/<id>.sh` | herdr のときだけ(今と同じ) | ペインの `sh` | 変わらない。Rex では作らない |

- 1 つのファイルを書くのは 1 者のままです
- task-rs と Kiro の拡張は `display` を読みません。欄が増えても壊れません(task-rs は `Value` で読む。確かめた)
- 設定(`config.ini`)に増えるものはありません(決めてほしいこと 2 で設定を足すなら別)
- GitHub に増える欄も、人が画面ですることもありません

## 外部の呼び出しと費用

- GitHub の呼び出しは増えません。`task watch` は 1 時間で約 60 ポイントのままです
- Rex の CLI(1 回約 0.01 秒、確かめた)
  - `task new`、`task start` を Rex のペインで: `whoami` を 1 回
  - Rex に開く開始: `ls` と `window new` で 2 回。relaunch では前のタブを閉じる 2 回(`session inspect`、`block close`)を足す
  - In review と Done: 2 回
  - herdr だけの利用者、Rex に頼んでいないカード: 0 回
- `tail -F` のプロセスが、開いているタブごとに 1 つ。Blocked のタブは Done の片付けまで残ります
- `task stop`: `ps` を 1 回(`alive`)

## 失敗したとき

| 失敗 | そのとき |
|---|---|
| 記録の Rex のサーバーが動いていない、`rex` がない(終了コード 4、ファイルがない) | Rex は使えないとみなす。バックグラウンドで動かす。warning を 1 行。カードは止めない |
| 記録のセッションが消えた | 同上 |
| `window new` が失敗した、5 秒で返らない、JSON が読めない | 同上。実行はまだ始めていないので、そのまま `start_logged` へ |
| `block close` が失敗した | 何もしない(タブが残る。閉じるのは見た目だけ) |
| 人がタブを先に閉じた | 実行は続く。`close` は窓が見つからず何もしない |
| Rex のサーバーの再起動 | 実行は続く(推測)。タブは新しいシェルで戻り、次の `close` が名前で確かめて閉じる |
| `task stop` の相手がもう終わった、別のプロセスの pid になった | `alive` で確かめてから送る。合わなければ「not running」で何もしない |
| `rex` が固まる | `--timeout 5s` と `run(..., timeout=10)` で切る。切れたら「使えない」と同じ |

実行、watch、コマンドを止めるものはありません(hld.md 8 章の「止まらない」)。

## 互換性

- **herdr だけの利用者**: カード C は中身を移すだけで、動きは変わりません。今の herdr のテストを変えずに通します
- **Rex が入っているが、Rex で頼んでいない利用者**: Rex のタブは開きません(記録がないため)。今と同じ
- **今ある手元のファイル**: `display` のない `asked` と `runs` は herdr として読みます
- **古い bin/task に戻したとき**: `asked` の Rex のセッションの id を herdr の workspace として探し、見つからず、今の順(checkout の
  ある workspace、専用の workspace)に進みます。`runs` の Rex の block の id は `herdr tab get` で見つからず、閉じません。
  Rex のタブは人が閉じます
- **task-rs**: 読む欄は変わりません。`rust/` を変えるのはカード G だけです
- **Rex の block(`rex/`)**: 変えません
- **Windows**: `tail` がないので、Rex の表示役は Windows では使えないとみなします(`available` が `tail` を探す)。Rex の
  Windows 版は確かめていません。`task stop` の Windows の扱いはカード E で決めます
- **TASK_HERDR=0**: herdr を切るだけです。Rex を切る変数を足すか(`TASK_REX=0`)は、テストのためにカード D で足します

## 確かめ方

### 再現テスト(tests/test_task.py。先に書いて、今のコードで落ちることを確かめる)

偽物の `rex`(`FAKE_REX`、`use_rex`)を、偽物の herdr と同じ作りで足します。セッション、窓、block を 1 つの JSON に持ち、
受けた引数と環境を記録します。`whoami --json`、`ls --json`、`window new ... --json -- <コマンド>`(コマンドは動かさずに記録)、
`session inspect --json`、`block close` に答えます。`TASK_TEST_REX_DOWN=1` で、終了コード 4 で断ります。

| テスト | 今のコードでは |
|---|---|
| Rex のペイン(`REX_BLOCK`、`REX_BIN_DIR`、`REX_SERVER`)で `task new` → `asked` に `display: rex` とセッション | 記録されない |
| そのカードを、Rex の変数がなく PATH に `rex` がない環境(launchd の代わり)で `task start` → 記録のセッションに `#<id> ` の窓が開き、コマンドは `tail -n 200 -F <ログ>`。実行はバックグラウンドで In review、窓が閉じる | 窓が開かない |
| Blocked で終わる → 窓は残る。`task done` で閉じる | 窓が開かない |
| Rex が動いていない、記録のセッションがない → バックグラウンドで In review。warning が 1 行。Blocked にならない | 同じ結果(守る) |
| 頼んだ記録のないカード、Rex は動いている → 窓は開かない | 開かない(守る) |
| 実行を kill → relaunch で新しい窓が開き、古い窓が閉じる | 窓が開かない |
| どの `rex` の呼び出しにも `--autostart=false` がある | 呼ばない |
| エージェントの環境に `OSC7577_TOKEN`、`REX_BLOCK` がない(偽のエージェントが記録) | ある(テストの環境に入れれば) |
| `task stop` で、動いている実行が Ctrl-C と同じく Blocked、途中までが push される。動いていなければ no-op | コマンドがない |
| 今の herdr のテスト(頼んだ workspace、checkout の隣、id の使い回し、再開で新しいタブ、通知) | 通る(守る) |

`setUp` の環境から `REX_*`、`OSC7577_TOKEN`、`HERDR_*` を外し、`TASK_REX=0` を入れます。持ち主は Rex の中でテストを動かす
ので、外さないと本物の Rex のセッションに窓を開きます(lessons.md「何かを変える前に、テストの分離を確認します」)。
`tests/test_task_rs.py`、`tests/bench.py`、`tests/durable_bench.py`、`tests/live_board.py`、`tests/media.py` も同じにします。

直した部分を戻すとテストが落ちるか(ミューテーション)も確かめます。

### 本物の Rex のテスト(tests/test_rex.py と同じやり方。CI では skip)

テスト用の Rex のサーバー(`rex server run --listen unix://... --state-dir ... --restore=false`)を立て、本物の `bin/task` と
偽物の GitHub で、上の 1 行目と 2 行目を通します。持ち主のサーバーには触りません。

### 守る約束(lld.md 9 章に足す。PR #215 が 38 を使うので、その次の番号から)

- 表示役のタブが開けなくても、表示役が動いていなくても、カードを Blocked にせず、バックグラウンドで動かす(Rex)
- Rex の表示役は、実行を Rex のサーバーの中で動かさない。タブを閉じても、Rex を再起動しても、実行は続く
- 実行とエージェントには、表示役の `scrub` の環境変数(`OSC7577_TOKEN`、`REX_BLOCK` など)を渡さない
- task-hub は自分が開いた窓だけを、記録の id と名前で確かめて閉じる。Rex のサーバーを自分で起こさない(`--autostart=false`)

### 手で確かめること(カード B と、各カードの PR)

使い捨てのセッション(名前に `taskhub-design-test`)か、テスト用のサーバーで行い、終わったら消します。本物のボードは使いません。

- テスト用のサーバーで: Rex の中のシェルから `start_new_session` で始めたプロセスが、サーバーの停止で止まるか。再起動のあと
  セッションと block の id が同じか
- 持ち主の Rex のアプリで: OSC 7501 の `blocked` と `done` がタブ、Activity、通知、iPad にどう出るか(写真)
- 本物の `claude -p`(task-hub の形: 自分のセッション、端末なし、stdout はパイプ)で、Rex に再開の記録が付くか
- herdr のペインの中で OSC 7501 を出して、画面に字が出ないか
- `rex window new --focus=false` で、アプリの見ている窓が変わらないか

## 今すぐできる手順(コードを変えない)

| # | すること | 理由 |
|---|---|---|
| 1 | `task watch` は launchd のまま動かす(`launchctl list \| grep task-hub` で確かめる)。Rex のタブでは動かさない | Rex を再起動しても watch が止まらない |
| 2 | 移行の間は、Rex のタブの中で `herdr` を開いて使う | 実行のタブと通知が今まで通り出る。herdr のサーバーは Rex と別に動くので、Rex の再起動で実行は止まらない見込み(#463) |
| 3 | herdr をやめたら、herdr のサーバーを止める | 実行はバックグラウンドになり、通知は macOS の通知になる(今のコードのまま) |
| 4 | 見るのは Rex のタブで `task list`、`task show <番号>`、`tail -F ~/.local/state/task-hub/logs/<番号>.log` | どれも読むだけ |
| 5 | task-rs を横に開く: `rex split --ratio 40 -- task-rs tui`(PR #215 の README の案) | ボード、Lazygit(`g`)が Rex の中で使える |
| 6 | Rex の block のボード(`rex/`)はそのまま使う | 承認、差し戻し、メモが 1 行でできる |
| 7 | 実行を止めるときは、herdr のタブの Ctrl-C。herdr がなければ `task log <番号>` で確かめてから `kill -INT <task _run の pid>` | `task stop` ができるまでの代わり。SIGINT は Ctrl-C と同じ扱い |
| 8 | iPad からは #463 の手順 A(SSH)でつなぐ。席を外すときの通知は ntfy | Rex から外に出る通知はまだない |
| 9 | `rex run --host` で task-hub を別のマシンに置かない。2 台目で `task watch` を動かさない | 1 つの Project は 1 台 |

コードが要るのは、Rex で頼んだカードのタブを Rex に開くこと(C、D)、`task stop`(E)、Rex の Activity(F)、
task-rs をエージェントから Rex に開くこと(G)です。

## 複数の端末(問い 4)

前提は変えません。task-hub は Mac 1 台で動き、ほかの端末は Rex でその Mac につなぎます。

- 要るもの: Mac が起きていること、Rex のサーバーが SSH かペアリングで受けられる版であること(今は 1.1.0-preview.4)、Rex の
  ログインシェルの `PATH` に `task` があること(確かめた: `~/.local/bin` が入っている)
- つないだ端末で見えるもの: Rex のセッション全部。ログを追うタブ、task-rs、Rex の block のボード
- つないだ端末でする判断: シェルで `task send-back`、`task merge`、task-rs の判断の画面(PR #215)。どれも Mac の上で動く
- 届かないもの: macOS の通知(Mac の画面だけ)。ntfy を使う。Rex の Activity はカード F のあと
- task-rs の `b` は Mac のブラウザで開きます(PR #215 の決まったこと 9)。つないだ端末で開くには `rex open <URL>` が使えます
  (文書)。変えるかは決めてほしいこと 7
- 2 台目のマシンを Rex の「host」としてつないでも、その上で `task` を動かさない

## 安全(問い 5)

- Rex につながった端末は、Mac のシェルと同じことができます。`task merge` も打てます。SSH の鍵と同じ重さで扱います
- このメモは、Rex の block に method を足しません。task-hub が Rex に頼むのは、窓を開く、閉じる、セッションを読む、だけです。
  Rex から task-hub を呼ぶ道は増えません。rex/README.md の「カードを動かす method を付けない」と合います
- ログを追うタブで打った文字は `tail` に届くだけです。Ctrl-C は `tail` を止めるだけで、実行は止めません(b2 のよいところ)
- 実行を止める `task stop` は CLI です。block の method にはしません
- タブの画面の履歴は Rex のサーバーが持ち、アプリを再起動しても履歴ごと戻ります(文書)。ログのファイルと同じ中身です。秘密を `rex run --env`
  に入れないのは、Rex の文書の注意どおりです。Rex の表示役はランチャーのファイルも作りません
- `scrub` で、エージェントは `REX_BLOCK` を持ちません。Rex の skill を持つエージェントが、持ち主のセッションにペインを開くことを防ぎます

## タスクの分け方

```mermaid
flowchart LR
    A["A docs: Rex への移行の手順(コードなし)"]
    B["B research: 本物の Rex で確かめる"]
    C["C 表示役の口(herdr だけ、動きは同じ)"]
    D["D Rex の表示役"]
    E["E task stop"]
    F["F task _view と OSC 7501"]
    G["G task-rs を Rex に開く"]
    P["PR #215 のカード 6(tui.rs の最後)"]
    C --> D
    B --> D
    D --> E
    E --> F
    B --> F
    P --> G
```

C、D、E、F は `bin/task_hub.py` と `tests/test_task.py` を触るので、直列にします。A と B は並べて始められます。
G は PR #215 のカード(`rust/src/tui.rs`、`tests/test_task_rs.py` を触る 3 から 6、作るなら 7)の後にします。

1. **A. Rex への移行の手順**(docs だけ。`docs/rex.md` 新規、`docs/setup.md` と `docs/usage.md` からリンク)
   - 上の「今すぐできる手順」と「複数の端末」「安全」を、使う人の向けに書く。まだないもの(Rex のタブ、`task stop`)は書かない
   - 受け入れ条件: docs だけの PR の線のテスト(CONTRIBUTING.md の「docs だけの PR」)が通る。手順の各行に理由がある。#463 と rex/README.md にリンクがある
2. **B. 本物の Rex で確かめる**(research。PR なし)
   - 上の「手で確かめること」の 5 つ。テスト用のサーバー(`tests/test_rex.py` のやり方)か、`taskhub-design-test` の使い捨ての
     セッションで行い、消す。持ち主のサーバーの再起動と `~/.config/rex/init.lua` の変更はしない
   - 受け入れ条件: 各行に、確かめた結果(コマンドの出力、写真)か「不明」がある。D と F の設計を変える結果があれば、その案がある
3. **C. 表示役の口**(`bin/task_hub.py`、`tests/test_task.py` ほか、lld.md)
   - 最初のコミット: テストの環境から `REX_*`、`OSC7577_TOKEN`、`HERDR_*` を外す
   - `Display`、`HerdrDisplay`、`display_for`、`close_display`、`runs` の `display`。herdr の関数を移すだけ
   - 受け入れ条件: 今の herdr のテストを変えずに通る。`display` のない古い `runs` と `asked` でも、タブを閉じるテストが通る。
     流れの関数(`start_run`、`run_task`、`cleanup`、`sync`)に `herdr` という語がない(`grep` で確かめる)
4. **D. Rex の表示役**(`--blocked-by C, B`。`bin/task_hub.py`、`tests/test_task.py`、`tests/test_rex.py`、hld.md、lld.md、design.md、usage.md、setup.md、`docs/rex.md`)
   - `RexDisplay`、`remember_where_asked` の Rex、`scrub`、`TASK_REX=0`
   - 受け入れ条件: 「再現テスト」の表の Rex の行(`task stop` 以外)が通る。本物の Rex のテストが手元で通った記録が PR にある
     (CI では skip)。design.md の決定事項 6 が表示役の言葉になっている
5. **E. task stop**(`--blocked-by D`。`bin/task_hub.py`、`tests/test_task.py`、README.md、README.ja.md、usage.md、`skills/chief/SKILL.md`)
   - 受け入れ条件: 「再現テスト」の `task stop` の行が通る。Windows の扱いが決まり、テストかドキュメントにある。
     `/chief` の「herdr のタブで Ctrl-C」の文に `task stop` が足されている
6. **F. task _view と OSC 7501**(`--blocked-by E, B`。`bin/task_hub.py`、テスト、lld.md、`docs/rex.md`)
   - Rex の表示役のタブの中身を `task _view <番号>` に替える。ログを追い、状態を OSC 7501 で出す。B で Rex に見えると分かったときだけ作る
   - 受け入れ条件: 偽の端末(PTY)で、Blocked のときに `ESC ] 7501 ; state=blocked:kind=question:app=task-hub:...` が 1 回出る。
     In review で `done`。`msg` に制御文字が入らない(OSC 7501 の決まり)
7. **G. task-rs を Rex に開く**(`--blocked-by` PR #215 のカード 6。7 を作るなら 7。`rust/src/tui.rs`、`tests/test_task_rs.py`、`rust/README.md`)
   - `open_in_herdr_pane` の隣に、`REX_BLOCK` があって端末がないとき `$REX_BIN_DIR/rex --autostart=false split -b $REX_BLOCK --ratio 40 -- <自分> tui` を足す
   - 受け入れ条件: 偽物の `rex`(`REX_BIN_DIR` に置く)で、引数と 1 行の出力を確かめるテストが通る。`TASK_REX=0` で開かない。失敗は待たずにエラー

C から F の 4 枚と G で、コードの変更は 5 枚です。A は docs、B は調べものです。

## HLD・LLD に入れる変更

- hld.md
  - 2 章の図: 「herdr タブ、通知」を「表示役(herdr、Rex)。通知は herdr か OS」に
  - 3 章の図と表: `bin/task` の中に「表示役」。外のものの箱を「herdr、Rex、OS の通知」に。`task _run` の行に「In review で表示役のタブを閉じる」
  - 4.1 の図: 「起動(herdr のタブ、またはバックグラウンド)」を「起動(herdr のタブ、バックグラウンドと Rex のログのタブ、またはバックグラウンド)」に
  - 7 章: launchd の `task watch` を勧める理由に「Rex の再起動で止まらない」。「Rex のタブの task watch は勧めない」
  - 8 章「止まらない」: 表示役が開けないとき、Rex が動いていないときも止めない
  - 9 章: 「表示役」の行(`Display` の実装を足す)
- lld.md
  - 1 章: herdr の箱を「display: Display、HerdrDisplay、RexDisplay、display_for、close_display、remember_where_asked」に。行数(約 7,800 → 実数)
  - 2 章: Rex ではバックグラウンドとログのタブ。環境から `scrub` の名前を外すこと。「絞ります」の文を直す(下の「ずれ」1)
  - 3 章: `task stop` の行
  - 4.2 の図: `task_workspace` を表示役の `open` に。Rex の分かれ道
  - 5 章: `asked/<id>.json` の形式(`display`、`bin`、`server`)、`runs/<id>.json` の `display` と `tab`、`workspace` の意味
  - 7 章: `rex` の呼び出しの行(`whoami`、`ls`、`window new`、`session inspect`、`block close`。`--autostart=false`、5 秒)
  - 8 章: 表示役の失敗の行、`task stop` の失敗の行
  - 9 章: 上の「守る約束」の 4 つ
  - 10 章: 偽物の `rex`、テストの環境から `REX_*`、`OSC7577_TOKEN` を外すこと、本物の Rex のテスト
- design.md
  - 決定事項 6: 「herdr は表示役」を「表示役(herdr、Rex)」に。Rex のタブは表示だけで、実行はバックグラウンド。頼んだ場所の記録の決め方
  - 決定事項 7: Rex の再起動は実行に触らない(b2)。表示役の再起動で止まった実行の扱いは今のまま
  - 既知の制限: Rex から外に出る通知はまだない。Rex の表示役は Windows で使わない
  - 「CLI の形」: 「必要に応じて herdr と fzf」を「必要に応じて herdr か Rex、fzf」に

## ドキュメントとのずれ

1. lld.md 2 章は「herdr のタブで動かすときは、環境変数を `HOME`、`PATH`、`TASK_*`、... だけに絞ります」と書きます。コードの
   ランチャーは `exec env K=V ... task _run` で、ペインの環境に足すだけです(`env -i` ではない)。ペイン自身の環境(herdr の
   サーバーのもの、Rex なら `REX_BLOCK`、`OSC7577_TOKEN`)は残ります。テストの偽物の herdr はペインの環境を `PATH` だけにするので、
   この違いはテストに出ません
2. lld.md 1 章は `bin/task_hub.py` を「約 7,800 行」と書きます。今は 9,887 行です
3. `herdr` の呼び出しに時間切れがありません(`run` を `timeout` なしで呼ぶ)。herdr が固まると、`notify` と `start_run` が待ち続けます
   (tuios のメモでも指摘)
4. rex/README.md は「Rex のアプリではまだ開いていない」と書きます。今のサーバーでは plugin `task-hub` が running です
   (`rex server status`)。アプリで開いたかは確かめていません

## 決まったこと(2026-12-28)

持ち主が、下の 8 つをおすすめどおりに決めました。

1. **作りの案。** おすすめは b2(表示役の口と、表示だけの Rex のタブ)。理由は「おすすめ」の節のとおり、Rex の再起動や
   切断で実行が止まらず、再開の回数を使わず、Rex の再開の決まりとぶつからないこと。代わりは b1(herdr と同じくタブで実行。
   Ctrl-C で止められる)と c(コードを足さない)
2. **Rex で頼んでいないカードのタブ。** スマートフォン、トリガー、`gh issue create` のカードを、launchd の watch が始めたとき。
   おすすめは「タブを開かない」(Rex のサイドバーが増えない、見るのは task-rs)。代わりは「`task-hub` という名前の 1 つのセッションに開く」
   (設定 `[display] rex_session` が要る)
3. **`task stop` を足すか。** おすすめは足す。b2 では Ctrl-C が実行を止めないため。herdr のないマシン(Windows を含む)にも
   止める手段が今はない
4. **Rex の Activity(カード F)。** おすすめは、B で Rex のアプリと iPad に見えると分かってから作る。Rex の文書は、OSC 7501 の
   スマートフォンへのプッシュを「これから」と書いている
5. **移行の間の herdr。** おすすめは、Rex のタブの中で herdr を開いて使い続け、D ができたら herdr をやめる。herdr のサーバーを
   今止めると、通知は macOS だけになり、実行のタブは出ない
6. **本物の Rex のテスト。** おすすめは、`tests/test_rex.py` と同じく手元だけで動かし、CI では skip。Rex 1.1 はプレビュー版で、
   CI に入れると合否が Rex の版に左右される
7. **task-rs の `b` をつないだ端末で開くか。** `rex open` で Rex のアプリの側に開ける(文書)。PR #215 の決まったこと 9(Mac で開く)
   と違うので、#215 が入ってから別に決める。おすすめは今は変えない
8. **Windows。** おすすめは、Rex の表示役を Windows では使わない(`tail` がない、Rex の Windows 版を確かめていない)。
   F の `task _view` ができれば外せる
