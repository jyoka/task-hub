# Rex の中で task-hub を使う

[Rex](https://www.superlogical.com/rex/docs) は、端末をサーバーが持ち、Mac や iPad のアプリからつないで見るターミナルです。
Ghostty と herdr から Rex に移っても、task-hub は今のまま使えます。設定は要りません。

- **Rex が動いていれば、実行のログは Rex のタブに出ます。** herdr で頼んだタスクは、herdr のタブに出ます。実行はバックグラウンドで動くので、タブを閉じても止まりません
- **返事待ち、完了、失敗は、Rex の印と通知で分かります。** Mac の Rex のアプリで確かめました
- **Rex のタブの中で herdr を使い続けることもできます。** herdr で頼んだタスクのタブと通知は、今までと同じです
- **ほかの端末は、Rex で task-hub の動く Mac につなぎます。** Linux のマシンも足して 2 台で動かすなら、[下の手順](#linux-のマシンを足す)です

2026-12-28 に、macOS と Rex Server 1.1.0-preview.4 をもとに書きました。確かめていないことは、その場所に「未確認」と書いています。
なぜこの形なのかは、設計メモ [rex-migration.md](architecture/designs/rex-migration.md) にあります。

## 移る手順

上から順に進めます。3 は、herdr をやめると決めたときだけ行います。

| # | すること | 理由 |
|---|---|---|
| 1 | `task watch` を launchd で動かす([setup.md](setup.md#launchd-で常駐させるターミナルを開いておかない))。`launchctl list \| grep task-hub` に行が出れば動いています。Rex のタブでは動かしません | Rex のサーバーを再起動すると、Rex の中のプログラムは止まるため |
| 2 | 慣れるまでは、Rex のタブで `herdr` を開き、その中で今までどおり作業する | herdr で頼んだタスクのタブと通知が、今までと変わらないため |
| 3 | herdr をやめるときは、`task list` に In progress のカードがないことを確かめてから `herdr server stop` を打つ | herdr のタブで動く実行は、herdr のサーバーと一緒に止まるため |

herdr のサーバーは Rex のサーバーとは別に動きます。Rex のタブを閉じても、herdr の中のプログラムは動き続けました(2026-12-27 に確認)。
Rex のサーバーを再起動したときも続く見込みですが、未確認です(herdr を使わないバックグラウンドの実行が続くことは確かめました)。

### herdr をやめると変わること

| | herdr を Rex の中で使う | herdr をやめる |
|---|---|---|
| herdr で頼んだタスクの実行の場所 | herdr のタブ | バックグラウンド |
| その見方 | herdr のタブ | herdr をやめる前に頼んだタスクは `task log <番号>`。そのあとに頼んだタスクは [Rex のタブ](#実行のログのタブ) |
| この Mac の通知 | herdr の通知 | Rex のタブがあるタスクの Blocked と In review は [Rex の通知](#印と通知)。ほかは macOS の通知 |
| 実行の止め方 | タブで Ctrl-C、または `task stop <番号>` | `task stop <番号>`(下の「[実行を止める](#実行を止める)」) |

## 実行のログのタブ

Rex のペインで `task new`(エージェントの `/task`、`/chief` も同じ)を動かすと、そのセッションが記録されます。カードが始まると、
そのセッションに `#<番号> <タイトル>` のタブが開き、ログが流れます。見ているタブは切り替わりません。

| 場面 | タブ |
|---|---|
| In review になった | 残る。Done(PR のマージか `task done <番号>`)か次の開始で閉じます |
| Blocked になった | 同じく残る |
| 頼んだ場所の記録がないカード(スマートフォン、トリガー、GitHub の画面で作った、など)を `task watch` が始めた | Rex のアプリで開いているセッションに開く。アプリがつながっていなければ、最初のセッションに開く。herdr が動いていても Rex が先 |
| そのカードを、Rex のペインで `task start` か `task` を打って始めた | 開く。始めた場所を記録するため |
| Rex のタブの中の herdr で頼んだ | herdr のタブに出る |
| 記録がないカードで、Rex が動いていない | herdr が動いていれば herdr に開く。なければバックグラウンドで進み、warning は出ない |
| Rex で頼んだカードで、Rex が動いていない、頼んだセッションを消した。または、Rex は動いているがタブを開けなかった | 開かない。herdr にも出ない。`warning: task <番号>: no tab in Rex` が 1 行出て、実行はバックグラウンドで進みます |

- タブの Ctrl-C で止まるのは、ログの表示だけです。実行の止め方は「[実行を止める](#実行を止める)」にあります
- Rex のサーバーを再起動すると、タブは同じ名前のふつうのシェルに戻ります。実行は続いています。もう一度追うには、そのタブで
  `task _view <番号>` を打ちます。印も戻ります
- ログの色と、画面を動かす制御文字は消して出します。エージェントの出力が、偽の印や通知を出すのを防ぐためです
- 使わないときは、`task` を動かす環境に `TASK_REX=0` を入れます。`task watch` にも効かせるなら、launchd の plist の
  環境変数に足します。task-hub は `rex` を 1 回も呼ばなくなります
- 記録がないカードのために `rex` を探すのは、Mac の Rex.app が置く場所だけです。ほかの場所にあるときは、`task watch` の環境変数
  `REX_BIN_DIR` に、`rex` のあるフォルダーを入れます
- Windows では開きません

### 印と通知

タブは、カードの状態を Rex に知らせます。

| カード | タブの印 | Rex の通知 |
|---|---|---|
| 実行中 | 点が 3 つ | 出ない |
| Blocked | 緑の印。タブの名前が `#<番号> <理由>` に変わる | 出る |
| In review | 緑の印 | 出る |
| 実行のプロセスが途中で消えた | 赤い印。1 分ほどで task-hub が再開するか、Blocked にする | 出る |

- **同じ通知は 2 つ出ません。** Rex のアプリが Blocked か In review を通知したときは、macOS や herdr の通知を省きます
- **Rex のアプリを閉じているときは、今までの通知が出ます。** アプリがつながっているかを、通知のたびに Rex に聞くためです
- Done の通知は、いつも macOS の通知(herdr が動いていれば herdr の通知)です。Done ではタブが閉じ、Rex の通知が残らないためです
- In review のあと、実行なしで Blocked になったカード(PR の競合など)は、印が緑のままです。タブの表示が In review で終わっているためです。
  macOS の通知は出ます
- ntfy はいつも届きます
- タブを閉じると、Rex はそのタブの印と通知を消します。In review のタブを残すのはこのためです
- Rex の通知が出ないときは、macOS の「システム設定」の「通知」と、Rex のアプリの通知の設定を見ます。task-hub はこの 2 つの設定を
  読めないので、切ってあると Blocked と In review の通知はこの Mac に出ません。切ったまま使うなら `TASK_REX=0` か ntfy を使います
- iPad での見え方は未確認です

## 毎日の使い方

どれも Rex のタブで打ちます。

| すること | 打つもの | 理由 |
|---|---|---|
| カードの一覧を見る | `task list` | カードを始めずに読めるため。引数なしの `task` は Ready のカードを始めます |
| 1 枚を読む | `task show <番号>` | Goal とレポートを、ブラウザを開かずに読めるため |
| タブのない実行を追う | `tail -F ~/.local/state/task-hub/logs/<番号>.log` | 増えた行がそのまま出るため。Ctrl-C で止まるのは `tail` だけです |
| task-rs を横に開く | `rex split --ratio 40 -- task-rs tui` | 作業しながらボードを見て、`g` で Lazygit を開けるため |
| ボードを Rex の block で開く | `rex block new --ratio 40 jyoka.task-hub.board` | task-rs と同じ画面とキーで、エージェントが今のカードを読めるため |

- task-rs は別に入れます([rust/README.md](../rust/README.md#install-the-binary-no-rust-needed))
- Rex の中のエージェントには「`task-rs tui` を動かして」と頼めます。端末のないところから起動すると、エージェントの block の右に自分で開きます。
  開かせないときは `TASK_REX=0` を付けます。`task-rs-v0.4.0` 以降のバイナリで使えます
- block は試作で、Rex Server 1.1(今はプレビュー版だけ)と、`tui --frames` のある task-rs(`task-rs-v0.4.3` 以降)が要ります。
  足りないときは、block に理由と直し方が出ます。Lazygit(`g`)は端末が要るので、block では開きません。入れ方、外し方は
  [rex/README.md](../rex/README.md) にあります

### 実行を止める

どの Rex のタブからでも、次の順で止めます。

| # | すること | 理由 |
|---|---|---|
| 1 | `task log <番号>` を読む | 止めたい実行かを、中身で確かめるため |
| 2 | `task stop <番号>` を打つ | 実行はバックグラウンドで動き、ログのタブの Ctrl-C では止まらないため |

エージェントが動いている間に止めると、途中までの変更は push され、カードは Blocked になります
([operations.md](operations.md#実行中のタスクを止める))。herdr のタブで動いている実行は、そのタブの Ctrl-C でも止まります。

## 複数の端末から使う

iPad やもう 1 台の Mac からは、Rex で「task-hub が動いている Mac」につなぎます。つないだ端末には、Rex のセッションが
全部見えます。そこで打った `task` は、その Mac の上で動きます。

2 台目からの接続は未確認です。次の手順は、Rex の文書と、1 台の Mac の中での試験から書いています。

| # | すること | 理由 |
|---|---|---|
| 1 | Mac の Rex のタブで `rex version` と `rex server status` を打ち、どちらも 1.0.1 以上かを見る | 古い `rex` では SSH の接続が失敗したため |
| 2 | 古ければ、Rex の中のプログラムを終わらせてから、コマンドパレットの Restart Server を選ぶ | 再起動すると、Rex の中のプログラムは全部止まるため |
| 3 | Mac のシステム設定で「リモートログイン」を入れる | Rex が SSH でつなぐため |
| 4 | つなぐ端末の公開鍵を、Mac の `~/.ssh/authorized_keys` に 1 行足す。iPad の鍵は Rex の Settings > Remote Hosts > SSH Key にあります | この行を消せば、その端末をいつでも外せるため |
| 5 | つなぐ端末の Rex で Add Host を選び、`ssh://<ユーザー名>@<Mac の名前>` を入れる。外出先からは Tailscale などの名前を使う | 家の中の名前は、外からは届かないため |
| 6 | つないだ端末で `task list` を打つ | `task` に `PATH` が通っているかが分かるため |
| 7 | Mac を電源につなぎ、`config.ini` の `[runner]` に `keep_awake = always` を書いて `task watch` を動かす。ふたは開けておく | Mac が眠ると実行は一時停止し、端末からもつながらない見込みのため。`runs` では、実行のない間に眠る。ふたを閉じたときは防げない([operations.md](operations.md#実行中にマシンを眠らせないkeep_awake)) |
| 8 | 席を外すときの通知に `[notify] ntfy` を設定する([operations.md](operations.md#スマートフォンに届けるntfy)) | macOS の通知は Mac の画面にしか出ないため |

してはいけないことは 2 つです。

| しないこと | 理由 |
|---|---|
| `[machine]` を書かずに、2 台目のマシンで `task watch` や引数なしの `task` を動かす | 2 台目が、1 台目で実行中のカードを Blocked にするため。2 台で動かすなら、先に [setup.md の手順](setup.md#2-台以上で-1-つのボードを使うmachine)で設定します |
| `rex run --host` で、task-hub を別のマシンで動かす | 上と同じで、2 台で動かすことになるため |

## Linux のマシンを足す

Mac と Linux の 2 台でカードを動かし、どちらの前でも、同じボードを見て操作できるようにします。Rex は必須ではありません。
1 から 4 と 6 は、Rex を使わない人も同じです。

ボードの分け方と、`task` の動きは [setup.md](setup.md#2-台以上で-1-つのボードを使うmachine) にあります。ここは、つなぎ方だけです。

| # | すること | 理由 |
|---|---|---|
| 1 | 両方に Tailscale を入れ、同じアカウントで入る。`tailscale status` に相手の名前が出れば、つながっている | 家の外でも、同じ名前で届くため |
| 2 | Mac から Linux に入れるようにする。Linux で `tailscale set --ssh` を打つか、Mac の公開鍵を Linux の `~/.ssh/authorized_keys` に足す | Mac の前で、Linux のログを読み、止めるため |
| 3 | Linux から Mac に入れるようにする。Mac の「リモートログイン」を入れ、**この用だけに作った鍵**の公開鍵を Mac の `~/.ssh/authorized_keys` に足す | Linux の前でも同じことをするため。要らなければ飛ばす。専用の鍵なら、ほかに響かずに外せる |
| 4 | それぞれで 1 回、`ssh linux`、`ssh mac` と手で入る | ホストの鍵の確認は、`task` からは答えられないため |
| 5 | Rex を使うなら、Linux に Rex のサーバーを入れ、Mac のアプリの Add Remote Host に `ssh://<ユーザー名>@<Linux の名前>` を入れる | Linux の端末を、Mac の画面に出すため |
| 6 | 両方の `config.ini` に `[machines]` を書き、`task machine check linux`(Linux では `mac`)を打つ | `task log` と `task stop` が届くかを、1 段ずつ見るため([setup.md](setup.md#ほかのマシンのログを読む止める)) |

- 手順 2 の `tailscale set --ssh` は、Tailscale を通る今の SSH の接続を止めます。Linux の画面の前で打ちます
- Tailscale SSH の設定に確認(check mode)があると、ブラウザーでの確認を求められ、`task` からは入れません。`task machine check` の `log_in` で止まります
- Mac を Tailscale SSH の受け手にできるのは、オープンソース版の `tailscaled` を使うときだけです。アプリ版の Mac では、手順 3 の鍵を使います
- Linux の Rex は、サーバーと `rex` コマンドだけです。Linux の画面に Mac の Rex のタブを出すアプリは、まだありません。`ssh mac` で入ります

### 両方向の鍵を置く前に

**手順 2 と 3 の両方をすると、片方のマシンで動く AI からも、もう片方のシェルに届きます。** エージェントはあなたのユーザーで動き、
あなたの SSH の設定と鍵を使えるためです。`task log` と `task stop` だけには絞られません。届く範囲を狭める方法は 3 つです。

| 方法 | やり方 | 残ること |
|---|---|---|
| 片方向だけにする | 手順 2 か 3 の片方をしない。ない向きでは、`help:` に相手で打つ命令が出る | 残した向きには届く |
| 鍵を使える場所を絞る | 相手の `authorized_keys` のその行の先頭に `from="100.64.0.5"`(つなぐ側の Tailscale のアドレス)と `restrict` を付ける | そのマシンの AI からは、今までどおり届く。防げるのは、盗まれた鍵を別の場所で使われること |
| エージェントを別のユーザーで動かす | Linux は [sandbox.md](sandbox.md) の専用ユーザーにする | Mac では使えない |

```text
from="100.64.0.5",restrict ssh-ed25519 AAAA... task-hub linux
```

会社のマシンや、同僚に渡す窓には使いません。入れた端末は、相手のマシンのシェルと同じことができるためです。

### 外し方

| 外すもの | すること |
|---|---|
| Linux から Mac | Mac の `~/.ssh/authorized_keys` から、その鍵の行を消す |
| Mac から Linux | Linux で `tailscale set --ssh=false`(先に、ほかの入り方を用意する)。鍵なら、同じように行を消す |
| `task` の道 | 両方の `config.ini` から `[machines]` を消す。カードはそのまま 2 台で動く |
| Linux でカードを動かすこと | `task machine pause linux`。やめるなら [setup.md の「マシンを休ませる」](setup.md#マシンを休ませる) |
| Rex のつなぎ先 | アプリの Remote Hosts から消す(消す画面は未確認) |

### 確かめたことと、読んだだけのこと

2027-01-01 の時点です。

| こと | どう確かめたか |
|---|---|
| Mac から `ssh you@linux`、Linux から `ssh mac` で入れる。Mac の Rex に Linux のつなぎ先を登録できる | 本物の 2 台で、持ち主が確かめた(2026-12-31) |
| Mac から Linux に `task machine check` を打つと、`reach`、`log_in`、`task` が通る | 本物で確かめた。Linux は v0.20.0 なので、`protocol` で「古い」と出て止まる |
| 両方向の一覧、差し戻し、承認、ログ、停止。固まった接続、切れた接続の扱い | 偽物の GitHub と、偽物の接続のテストだけ。**本物の 2 台では未確認** |
| `rex -S` に渡せるのは Rex のコマンドで、`rex run` は新しい block で動く | Rex 1.1.0-preview.4 の `--help` で読んだ |
| `tailscale set --ssh` とその外し方、check mode、Mac が受け手になれる条件 | [Tailscale の文書](https://tailscale.com/kb/1193/tailscale-ssh)で読んだだけ |
| `from=` と `restrict` | [sshd の文書](https://man.openbsd.org/sshd#AUTHORIZED_KEYS_FILE_FORMAT)で読んだだけ |
| Linux の Rex の入れ方、Add Remote Host | [Rex の文書](https://www.superlogical.com/rex/docs/linux/remote-access)で読んだだけ |

## この文書のもと

複数の端末からつなぐ形は、カード #463 の調べものをもとにしています。結論は公開の Issue
[#172(#463 の元の Issue)](https://github.com/jyoka/task-hub/issues/172) で読めます。#463 のカードは非公開のボードにあります。

## 安全

**Rex につながる端末は、Mac のシェルと同じことができます。** `task merge` も打てます。

| 守ること | 理由 |
|---|---|
| 自分の端末だけをつなぐ。SSH の鍵と同じ重さで扱う | 端末ごとに、できることを絞れないため |
| なくした端末の鍵は、すぐ `~/.ssh/authorized_keys` から消す | 鍵が残っていると、Mac にそのまま入れるため |
| Rex のタブの印や通知だけで、カードの状態を判断しない。`task list` で確かめる | 印は task-hub が動かしたカードの記録から作り、GitHub の画面で動かしたカードには付いてこないため |
| `rex run --env` に秘密(API キーなど)を入れない | Rex が端末と一緒に保存するため |
