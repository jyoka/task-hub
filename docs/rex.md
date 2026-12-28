# Rex の中で task-hub を使う

[Rex](https://www.superlogical.com/rex/docs) は、端末をサーバーが持ち、Mac や iPad のアプリからつないで見るターミナルです。
Ghostty と herdr から Rex に移っても、task-hub は今のまま使えます。設定もコードも変えません。

- **先に移すのは、見る場所だけです。** Rex のタブの中で herdr を開けば、実行のタブと通知は今までと同じです
- **herdr をやめると、実行のタブは出ません。** 実行はバックグラウンドで動き、ログで追います
- **task-hub を動かす Mac は 1 台のままです。** ほかの端末は、Rex でその Mac につなぎます

2026-12-28 に、macOS と Rex Server 1.1.0-preview.4 をもとに書きました。確かめていないことは、その場所に「未確認」と書いています。
なぜこの形なのかは、設計メモ [rex-migration.md](architecture/designs/rex-migration.md) にあります。

## 移る手順

上から順に進めます。3 は、herdr をやめると決めたときだけ行います。

| # | すること | 理由 |
|---|---|---|
| 1 | `task watch` を launchd で動かす([setup.md](setup.md#launchd-で常駐させるターミナルを開いておかない))。`launchctl list \| grep task-hub` に行が出れば動いています。Rex のタブでは動かしません | Rex のサーバーを再起動すると、Rex の中のプログラムは止まるため |
| 2 | Rex のタブで `herdr` を開き、その中で今までどおり作業する | 実行のタブと通知は herdr が出すため |
| 3 | herdr をやめるときは、`task list` に In progress のカードがないことを確かめてから `herdr server stop` を打つ | herdr のタブで動く実行は、herdr のサーバーと一緒に止まるため |

herdr のサーバーは Rex のサーバーとは別に動きます。Rex のタブを閉じても、herdr の中のプログラムは動き続けました(2026-12-27 に確認)。
Rex のサーバーを再起動したときも続く見込みですが、未確認です。

### herdr をやめると変わること

| | herdr を Rex の中で使う | herdr をやめる |
|---|---|---|
| 実行の場所 | herdr のタブ | バックグラウンド |
| 実行の見方 | herdr のタブ | `task log <番号>` か、下の `tail -F` |
| この Mac の通知 | herdr の通知 | macOS の通知 |
| 実行の止め方 | タブで Ctrl-C | 下の「[実行を止める](#実行を止める)」 |

## 毎日の使い方

どれも Rex のタブで打ちます。

| すること | 打つもの | 理由 |
|---|---|---|
| カードの一覧を見る | `task list` | カードを始めずに読めるため。引数なしの `task` は Ready のカードを始めます |
| 1 枚を読む | `task show <番号>` | Goal とレポートを、ブラウザを開かずに読めるため |
| 実行を追う | `tail -F ~/.local/state/task-hub/logs/<番号>.log` | 増えた行がそのまま出るため。Ctrl-C で止まるのは `tail` だけです |
| task-rs を横に開く | `rex split --ratio 40 -- task-rs tui` | 作業しながらボードを見て、`g` で Lazygit を開けるため |
| ボードを Rex の block で開く | `rex block new jyoka.task-hub.board` | 承認、差し戻し、メモを、その場でできるため |

- task-rs は別に入れます([rust/README.md](../rust/README.md#install-the-binary-no-rust-needed))
- Rex の中のエージェントには「`task-rs tui` を動かして」と頼めます。端末のないところから起動すると、エージェントの block の右に自分で開きます。
  開かせないときは `TASK_REX=0` を付けます。`task-rs-v0.3.0` のバイナリにはまだないので、ソースからビルドします
- block は試作で、Rex Server 1.1(今はプレビュー版だけ)が要ります。入れ方、キー、外し方は [rex/README.md](../rex/README.md) にあります

### 実行を止める

herdr のタブで動いている実行は、そのタブで Ctrl-C を押します。バックグラウンドの実行は、次の順で止めます。

| # | すること | 理由 |
|---|---|---|
| 1 | `task log <番号>` を読む | 止めたい実行かを、中身で確かめるため |
| 2 | `pgrep -fl '_run <番号>$'` で、`task _run` の番号(行の先頭の pid)を調べる | カードの番号と pid は別のものだから |
| 3 | `kill -INT <pid>` を打つ。`-INT` を省きません | Ctrl-C と同じ扱いになるため。省くと予期しない停止とみなされ、task-hub が 1 回だけ再開します |

エージェントが動いている間に止めると、途中までの変更は push され、カードは Blocked になります
([operations.md](operations.md#実行中のタスクを止める))。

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
| 7 | Mac を電源につなぎ、眠らない設定にする | Mac が眠ると実行は一時停止し、端末からもつながらない見込みのため |
| 8 | 席を外すときの通知に `[notify] ntfy` を設定する([operations.md](operations.md#スマートフォンに届けるntfy)) | macOS の通知は Mac の画面にしか出ないため |

してはいけないことは 2 つです。

| しないこと | 理由 |
|---|---|
| 2 台目のマシンで `task watch` や引数なしの `task` を動かす | 1 つの Project は 1 台で使う決まりのため。2 台目は、1 台目で実行中のカードを Blocked にします([design.md](design.md#既知の制限)) |
| `rex run --host` で、task-hub を別のマシンで動かす | 上と同じで、2 台で動かすことになるため |

この形は、カード #463 の調べものをもとにしています。結論は公開の Issue
[#172(#463 の元の Issue)](https://github.com/jyoka/task-hub/issues/172) で読めます。#463 のカードは非公開のボードにあります。

## 安全

**Rex につながる端末は、Mac のシェルと同じことができます。** `task merge` も打てます。

| 守ること | 理由 |
|---|---|
| 自分の端末だけをつなぐ。SSH の鍵と同じ重さで扱う | 端末ごとに、できることを絞れないため |
| なくした端末の鍵は、すぐ `~/.ssh/authorized_keys` から消す | 鍵が残っていると、Mac にそのまま入れるため |
| `rex run --env` に秘密(API キーなど)を入れない | Rex が端末と一緒に保存するため |
