# Kiro IDE 版のセットアップ

> **はじめて使う人は [kiro-quickstart.md](kiro-quickstart.md) へ。** Kiro IDE でこのリポジトリを開き、チャットに
> 「セットアップして」と言うだけで、このページの手順をインストーラ(`sh kiro/install.sh`)が行います。
> このページは、**インストーラが行うこと** の説明です。中身を知りたいとき、手で入れるとき、うまくいかないときに読みます。

Kiro しか使えない仕事用の Mac で、ターミナルを開かずに task-hub の一周(登録 → Ready → 実行 → 知らせ → レビュー →
マージ)を回すための手順です。

GitHub 側の準備(タスク用リポジトリ、Project の Status と欄)と、動かす用の clone のインストールは
[setup.md](setup.md) と同じです。このページは、その上で Kiro に合わせて変えるところと足すものだけを書きます。
`bin/task` は Kiro でもほかのエージェントでも同じもので、Kiro 用の部品はリポジトリの `kiro/` にあります。

| 部品 | 役割 |
|---|---|
| `kiro/steering/task-hub.md` | `/task` と `/chief` を頼まれたときだけ使う、という約束(steering)。あわせて、普通の話し言葉(「〜をタスクにして」「#12 を始めて」「今どうなってる?」)で頼む、始める、様子を聞く決まりと、承認などはボタンか `/chief` へ案内する決まり |
| `kiro/hooks/task-hub-events.json` と `kiro/task-events-since` | 話しかけたときに、前回からの出来事をチャットの文脈に足すフック |
| `kiro/workflows/task-hub-events.workflow.json` と `kiro/task-events-watch` | 話しかけていないときに出来事を待ち、`/chief` のチャットに届けるワークフロー |
| `kiro/board-extension/` | ボードをサイドバーとステータスバーに出し、カードの Goal、変更、ログを読み取り専用のタブで開く拡張。判断の画面では、要対応のカードの承認、差し戻し、もう一度、完了にする、Backlog のカードの承認(Ready)、どのカードにもメモができる(キーでも操作できる)。ボードの行からは始める、取り消すができる(VSIX。VS Code でも動く。かんたんセットアップ(Mac、Windows)が拡張のない Kiro に入れます。[10 章](#10-ボードをサイドバーとステータスバーに出す拡張)) |

### インストーラが行うこと

`sh kiro/install.sh` は、次の段階を順に確かめ、済んでいないものだけを行います(何度実行しても安全です)。
このページの各章の手作業は、その段階が行うことの説明です。

| 段階 | 行うこと | このページ |
|---|---|---|
| 1. 前提の確認 | macOS、CPU、git(無ければ情シスへの依頼文で止まる)、GitHub に届くか、システム設定のプロキシ | 1 章 |
| 2. Python | 3.10 以上が無ければ uv を入れ、uv で Python 3.12 を取る | 1 章 |
| 3. gh | 無ければ GitHub Releases の zip をチェックサムで確かめて `~/.local/bin` に置く | 1 章 |
| 4. kiro-cli | あるものを `~/.local/bin/kiro-cli` にリンク(同じ場所の `kiro-cli-chat` と `kiro-cli-term` も。kiro-cli はこれらをリンクの置き場所で探します)。無ければ公式の DMG を `~/Applications` に展開する(**公式の手順ではありません**。公式のスクリプトは管理者権限の要る `/Applications` に入れます) | 1 章 |
| 5. ログイン | gh と kiro-cli(開いたターミナルの案内に沿ってブラウザで承認。git にも gh のログインを使わせる)。ここで止まり、本人がログインしてからもう一度実行する。task-hub は private なので、clone より前に行う | 1 章 |
| 6. task-hub 本体 | `~/.local/lib/task-hub` に clone し(配布する版、つまり v0.12.0 以上で一番新しいリリースのタグ。2 回目からは新しいタグがあれば切り替える)、`~/.local/bin/task`(その Python で動かす wrapper)と `~/.zprofile` の PATH | 1 章、9 章 |
| 7. ボード | `<you>/tasks`(private)と Project「task-hub」を作り、Status と欄をそろえる | [setup.md](setup.md#github-側の準備1-回だけ) |
| 8. 設定 | config.ini に足りない項目だけを足し、`task list` で確かめる | 2 章 |
| 9. Kiro との連携 | スキルと steering はリンク、フックとワークフローはコピー、Workflows を有効に | 3〜5 章 |
| 10. 常駐(任意) | `--with-launchd` で plist を置き、`--start-launchd` で始める | 6 章 |
| 11. Slackトリアージ | 起動キーのプログラムを swiftc でビルドし、`~/.local/bin/slack-triage` と、⌃⌥S を待つ常駐の plist を置いて始める(`slack-triage off` で止めていれば止めたまま) | [slack-triage.md](slack-triage.md) |
| 12. 診断 | `sh kiro/doctor.sh` を呼び、全段階を ○ / × の一覧で出す(何も変えない) | — |

- GitHub と kiro-cli のログインは同じ Terminal の起動経路を使います。システム設定から取得したプロキシと、
  明示したプロキシ・証明書・`GH_CONFIG_DIR` の設定をログインにも渡します。ログイン用ファイルは本人だけが読める
  権限で作り、開始時に自分自身を消します。
- **診断** `sh kiro/doctor.sh` は、いつでも単独で実行できます。× の行の下に、次にすることが出ます。
  判定するのは「インストーラの形か」ではなく「task-hub が動くか」です。[setup.md](setup.md) の手順で手で入れた構成
  (`~/.local/bin/task` が clone の `bin/task` へのリンク、PATH にある kiro-cli、gh 以外のログインで GitHub に届く git、
  説明だけが違うフックのコピー)は、動いていれば ○ にして、その下に「手で入れた構成です」などの注記を出します。
- **アンインストール** `sh kiro/uninstall.sh` は、消すものの一覧を出すだけで、`--yes` を付けると消します。消すのは、
  インストーラが `~/.local/state/task-hub/install-manifest.json` に記録したものだけです。GitHub のボード、ログイン、
  Kiro の settings.json、task-hub のデータ(worktree、ログ)は消しません(ボードの消し方は出力に出ます)。
  uv にもとからあった Python 3.12 も、その上に作った仮想環境が動かなくなるので消しません。インストーラが入れた gh を
  消すときは、git がその gh でログインする設定(`~/.gitconfig` の `credential.<URL>.helper`)だけを外します。
  Kiro のスキルや steering のリンク先を変えた場合、フックやワークフローのコピーを編集・置換した場合も残します。
  コピーの内容は SHA-256 で記録し、再インストールによる更新にも同じ確認を使います。手動で作ったスキルのリンクは
  新たな削除対象にしません。旧版の記録に SHA-256 がないコピーは、更新前の配布ファイルと完全に同じときに
  識別情報を補ってから更新します。異なるコピーは自動で更新・削除できないため、内容を確認して別の場所に移してから
  再実行してください。kiro-cli のリンク(`kiro-cli-chat`、`kiro-cli-term` も)も作成時のリンク先を記録し、
  付け替えられたものは残します。旧版の記録にリンク先がない kiro-cli のリンクは、自動削除せず残します。
- Kiro のチャットで「セットアップして」と言ったときにこれらを実行させる約束は、リポジトリの
  `.kiro/steering/setup.md` にあります(`inclusion: auto`。セットアップの話のときだけ読み込まれます)。

実機ではまだ確かめていないところがあります。入れ終わったら、8 章の「人が実機で確かめること」を順に試してください。

## 1. 前提

- **Kiro IDE**: グローバルのフック(`~/.kiro/hooks/`)は **1.0.182 から**、Workflows は **1.2 から** です。
  版はメニューの Kiro → About Kiro で確かめます。
- **kiro-cli**: タスクの実行は kiro-cli で動きます。ログイン済みか確かめます:

  ```
  kiro-cli whoami; echo $?
  ```

- **`gh`**: GitHub にログイン済みで、Projects の権限があること([setup.md](setup.md#必要なもの)):

  ```
  gh auth refresh -s project
  gh auth status
  ```

- **Pro 以上のプラン**: 無人で動かす(launchd の `task watch`)には、`KIRO_API_KEY`(`ksk_` で始まる API キー)が
  確実です。API キーは Pro 以上のプランで作れます。クレジットは IDE、CLI、Web で共通なので、task-hub の実行も
  同じクレジットを使います。
- **`kiro` コマンド**: `task open` が worktree を Kiro IDE で開くのに使います。PATH にあるか確かめます:

  ```
  command -v kiro
  ```

  何も出なければ、Kiro の公式ドキュメント(https://kiro.dev/docs/ide/setup/ )の手順で `kiro` を PATH に入れます。
- Python 3.10 以上と git(macOS の開発者ツール)。

インストールは [setup.md](setup.md#インストール) のとおりです:

```
git clone https://github.com/jyoka/task-hub.git ~/.local/lib/task-hub
mkdir -p ~/.local/bin && ln -sfn ~/.local/lib/task-hub/bin/task ~/.local/bin/task
task --version
```

## 2. config.ini

`~/.config/task-hub/config.ini` に、[setup.md](setup.md#github-側の準備1-回だけ) の `[board]` に加えて次を書きます:

```ini
[board]
project = <you>/<番号>        ; Project の URL の users/<you>/projects/<番号>
issues = <you>/tasks

[runner]
agent = kiro                  ; 実行は kiro-cli(kiro-cli chat --no-interactive --trust-all-tools --output-format stream-json)
reviewer = agent              ; 自動レビューもタスクと同じ kiro で、実装を見ていない新しいコンテキストで動かす
replanner = agent             ; Blocked の仕分けも kiro。クレジットを節約したいなら、どちらも off にする
pass_env = KIRO_API_KEY       ; herdr のペインで動く実行にも渡す変数の名前

[check]
kiro = kiro-cli whoami        ; 始める前に実行し、失敗したらクレジットを使う前に Blocked にする

[ide]
open = kiro {path}            ; task open <番号> で worktree を Kiro IDE で開く
```

- **`reviewer` と `replanner`**: Kiro しかないマシンでは、別のベンダーのモデルで見直すことはできないので、`agent`
  (タスクと同じ kiro を、新しいコンテキストで起動)にします。どちらも kiro-cli を 1 回ずつ余分に動かし、
  クレジットを使います。費用を抑えたいときは `off` にすると、そのしくみは動きません。`reviewer` は行ごと消すと
  既定の `agent` になり、レビューは動きます(`replanner` は消すと動きません。[agents.md](agents.md#自動レビュー))。
- **`[check]`**: `[runner] agent`、`reviewer`、`replanner` のエージェントを、タスクを始める前(worktree を作る前、
  クレジットを使う前)に確かめます。0 以外で終わると、そのコマンドと出力の最後の数行を理由に Blocked にします。
  **`KIRO_API_KEY` だけで(ブラウザでのログインなしに)使うときに `kiro-cli whoami` が 0 で終わるかは確かめていません。**
  キーだけで使うなら、ブラウザでログインしていない状態で、キー(6 章の手順でキーチェーンに入れたもの)を渡して
  0 になるか確かめてから書いてください:

  ```
  KIRO_API_KEY=$(security find-generic-password -s task-hub-kiro-api-key -w) kiro-cli whoami; echo $?
  ```

- **`pass_env`**: herdr のペインで動く実行に、`KIRO_API_KEY` を渡します。値は起動スクリプトに一度だけ書かれ、
  始まった直後に消えます。`[check]` の出力に値が出ても、コメントと出来事では `***` に置き換えます
  ([agents.md](agents.md#始める前の確認と実行に渡す環境変数))。herdr がなければ、実行はもともと `task watch` の
  環境をすべて引き継ぎます。
- **`[ide] open`**: `{path}` は worktree のパス 1 つに置き換わります(シェルは通しません)。新しいウィンドウで
  開く `kiro -n` は Kiro の公式ドキュメントに載っていません。**`kiro -n <フォルダ>` で新しいウィンドウが開くことを
  確かめてから**、`open = kiro -n {path}` にしてください。確かめるまでは `kiro {path}` のままにします。

設定を書いたら、読めているか確かめます(読むだけで、何も始めません):

```
task list
```

## 3. スキル(/task と /chief)

`/task` と `/chief` は、ほかのエージェントと同じスキルフォルダを使います。Kiro のグローバルのスキルの場所
`~/.kiro/skills/` にリンクします:

```
mkdir -p ~/.kiro/skills
for s in task chief; do ln -sfn ~/.local/lib/task-hub/skills/$s ~/.kiro/skills/$s; done
```

ほかのエージェントも同じマシンで使うなら、[setup.md](setup.md#task-と-chief-スキルのインストール) のループで
まとめて入れても同じです(Kiro には `~/.agents/skills/` を経由したリンクができます)。

- **既定のエージェント**では、`~/.kiro/skills/` のスキルが自動で読み込まれ、チャットで `/task`、`/chief` と打って呼べます。
- **カスタムエージェント**では自動で読み込まれません。エージェントの設定の `resources` に `skill://` で足します:

  ```json
  {
    "resources": ["skill://~/.kiro/skills/*/SKILL.md"]
  }
  ```

- Kiro IDE はスキルの引数(`$ARGUMENTS`)を置き換えません。`/task` に添えたいこと(作業先のリポジトリ、
  使うエージェント、やらないこと)は、同じメッセージにふつうの文で書きます。

## 4. steering(頼まれたときだけ使う約束)

`skills/task/SKILL.md` と `skills/chief/SKILL.md` は、「ユーザーが明示的に頼んだときだけ使う」ことにしています
(Claude Code では、`/chief` は `disable-model-invocation: true` で、`/task` は skill の説明で)。Kiro のスキルには
この項目が載っていないので、同じ約束を steering で入れます。
`kiro/steering/task-hub.md` は、次のことを書いています:

- `/task` と `/chief` は、ユーザーが明示的に頼んだとき(`/task`、`/chief` と打った、またはタスクにしてと言った)だけ使う
- タスクを自分から登録(`task new`)、開始(`task start`、引数なしの `task`)、承認しない
- `/chief` の中では、提案への「うん」か、対象を名指しした明示的な依頼(開始・`task done`・マージ)にだけ従う
- フックが足した出来事は知らせるためのもので、何かを始める合図ではない

グローバルの steering の場所 `~/.kiro/steering/` にリンクします(IDE と CLI の両方で、すべてのワークスペースに効きます):

```
mkdir -p ~/.kiro/steering && ln -sfn ~/.local/lib/task-hub/kiro/steering/task-hub.md ~/.kiro/steering/task-hub.md
```

**`inclusion: always` にした理由。** steering の読み込み方は `always`(毎回)、`auto`(説明文を見て、関係がありそうなときだけ)、
`manual`(`#task-hub` と書いたときだけ)、`fileMatch`(特定のファイルを開いているときだけ)の 4 つです
(https://kiro.dev/docs/steering/ )。この約束が要るのは、モデルが「これはタスクにできそうだ」と自分で判断しかけた
ときで、そのときにこそ読み込まれていなければなりません。`auto` はその判断をモデルに任せ、`manual` と `fileMatch` は
ユーザーやファイルの操作に頼るので、肝心のときに抜けるおそれがあります。中身は数行なので、毎回読み込む
`always` にしても文脈はほとんど増えません。

## 5. フックとワークフロー(出来事をチャットで知る)

In review、Blocked、replan、Done、slow は、何もしなくても macOS の通知で届きます([operations.md](operations.md#通知llm-なし))。
次の 2 つを入れると、IDE のチャットでも知れます。どちらも `task events --after <番号>` を読むだけで、`task` が
PATH になければ `~/.local/lib/task-hub/bin/task` を使います。

### 話しかけたとき: Prompt Submit のフック

```
mkdir -p ~/.kiro/hooks && rm -f ~/.kiro/hooks/task-hub-events.json && cp ~/.local/lib/task-hub/kiro/hooks/task-hub-events.json ~/.kiro/hooks/task-hub-events.json
```

ワークフローと同じく、リンクではなく **コピー** します(Kiro はフックのシンボリックリンクを読みません。下の「Workflows の watch」の 2)。
task-hub を `task update` で更新すると、入っているコピーを新しい内容でコピーし直します(インストーラで入れた clone は、
`sh kiro/install.sh` を実行し直すと同じことをします)。

- トリガーは `UserPromptSubmit` です。チャットで送信するたびに `kiro/task-events-since` が動き(LLM は使いません)、
  前回からの出来事を `task-hub: new events since your last message:` に続けて文脈に足します。
- 最初の 1 回は、読んだ位置(`~/.local/state/task-hub/kiro-cursor`)を今に合わせるだけで、何も足しません(過去の出来事は
  知らせません)。
- 失敗しても送信を止めないよう、いつもコード 0 で終わり、1 行の注意だけを出します。
- 手で試すとき: 2 回続けて動かします。1 回目は(初めてなら)何も出さず、2 回目は、その間に出来事があればそれを出します。

  ```
  ~/.local/lib/task-hub/kiro/task-events-since; ~/.local/lib/task-hub/kiro/task-events-since
  ```

`~/.kiro/hooks/` のフックが Kiro の Hooks の一覧に出なければ、IDE の版(1.0.182 以上)を確かめます。

### 話しかけていないとき: Workflows の watch

1. Workflows を有効にします。設定(Settings)で Workflows をオンにするか、`settings.json` に次を足します:

   ```json
   "kiroAgent.workflows.enabled": true
   ```

   設定に Workflows がなければ、まだそのアカウントでは使えません(フックと通知だけで使えます)。
2. ワークフローの定義をユーザーの場所 `~/.kiro/workflows/` に **コピー** します(リンクにはしません):

   ```
   mkdir -p ~/.kiro/workflows && rm -f ~/.kiro/workflows/task-hub-events.workflow.json && cp ~/.local/lib/task-hub/kiro/workflows/task-hub-events.workflow.json ~/.kiro/workflows/task-hub-events.workflow.json
   ```

   Kiro は、ワークフローのファイルが許可された場所(`~/.kiro/workflows/` など)の中にあるかを、リンクの先の実体の
   パスでも判定します。シンボリックリンクだと実体が `~/.local/lib/task-hub/kiro/workflows/` にあるので、Recipes に
   出ず、`run_workflow` も拒否されます。コピーしたあとは、Kiro のコマンド「Refresh Recipes」を実行するか、
   新しいチャットを開くと読み直されます。先に `rm -f` するのは、前の手順で作ったリンクが残っていると、`cp` が
   リンク先と同じファイルだとして何もせずに失敗するためです。

   **task-hub を更新したら**(`task update`。コピーし直しもします)、「Refresh Recipes」か新しいチャットで
   読み直させます。コピーなので、clone を進めるだけでは変わりません(`task update` を使わずに pull したときは、
   上の同じコマンドでコピーし直します)。
3. `/chief` 専用のチャットを開いて `/chief` と打ちます。`/chief` は始めるときに `run_workflow` で
   `task-hub-events` を 1 回動かします。

ワークフローの `watch`(`events`)は 60 秒ごとに `kiro/task-events-watch` を動かし、`task events --after` で新しい
出来事を確かめます。待っている間はモデルを使わないので、クレジットを使いません。出来事があれば、次のステップ
(`tell-chief`)が要点をまとめ、`send_message` で `/chief` のチャットに届けます。これは出来事のまとまりごとに
繰り返し、500 回で一時停止します。ワークフローが動いていない、または止まったときは、`/chief` がそう伝え、
返答のたびに確かめる動きに戻ります。

`/chief` を重ねて開いても、古いワークフローは 1 分以内に自分で終わり、出来事は一番新しい `/chief` にだけ届きます
(`/chief` が起動のたびに新しい印を `~/.local/state/task-hub/kiro-chief-token` に書き、印が違う `watch` が終わるため)。
定義はコピーで入れているので、この動きは task-hub を更新したあと、`task update`(か `sh kiro/install.sh`)でコピーし直してから効きます。

手で試すとき(1 回目は、今の位置をカーソルにした `idle` を返します):

```
echo '{"cursor": null}' | ~/.local/lib/task-hub/kiro/task-events-watch
```

フックと `/chief` の両方が同じ出来事を拾うことがありますが、`/chief` はワークフローが届けた出来事を繰り返さない
ようにしています。

## 6. launchd で常駐させるとき(Kiro で違うところ)

IDE を閉じていても Ready のカードを始めるには、`task watch` を launchd で常駐させます。plist の作り方、登録、
再起動は [setup.md](setup.md#launchd-で常駐させるターミナルを開いておかない) のとおりです。Kiro では次の 2 点が違います。

### PATH に kiro-cli の場所を入れる

launchd から起動した `task watch` には、ログインシェルの PATH が渡りません。kiro-cli がどこにあるかを確かめ、
そのディレクトリを plist の `EnvironmentVariables` の `PATH` に足します:

```
dirname "$(command -v kiro-cli)"
```

`gh`、`git` の場所(`/opt/homebrew/bin` など)も同じ `PATH` に並べます。

### KIRO_API_KEY は plist に書かず、キーチェーンから読む

plist の `EnvironmentVariables` にキーを書くと、ファイルにキーが平文で残ります。代わりに、macOS のキーチェーンに
入れ、`task watch` を起動するときに読み出すことを勧めます。

1. キーをキーチェーン(ログインキーチェーン)に入れます。最後の `-w` のあとで、キーを聞かれるので貼り付けます
   (コマンドの履歴にキーが残りません):

   ```
   security add-generic-password -a "$USER" -s task-hub-kiro-api-key -w
   ```

2. 読み出せるか確かめます(キーが表示されるので、人のいるところでは実行しないでください):

   ```
   security find-generic-password -s task-hub-kiro-api-key -w >/dev/null && echo ok
   ```

3. plist の `ProgramArguments` を、キーを読んでから `task watch` を起動する形にします(`youruser` は自分の
   ユーザー名に置き換えます)。`EnvironmentVariables` の `PATH` と `HOME` はそのまま残し、`KIRO_API_KEY` は書きません:

   ```xml
   <key>ProgramArguments</key>
   <array>
     <string>/bin/sh</string>
     <string>-c</string>
     <string>KIRO_API_KEY=$(/usr/bin/security find-generic-password -s task-hub-kiro-api-key -w) || { echo "task-hub: no task-hub-kiro-api-key in the keychain" >&amp;2; exit 1; }; export KIRO_API_KEY; exec /Users/youruser/.local/bin/task watch</string>
   </array>
   ```

4. 登録し直します:

   ```
   launchctl bootout gui/$(id -u)/com.task-hub.watch 2>/dev/null; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.task-hub.watch.plist
   launchctl print gui/$(id -u)/com.task-hub.watch | grep -E 'state|last exit'
   ```

キーが読めないと、`task watch` は起動せず、`~/.local/state/task-hub/watch.err.log` に
`task-hub: no task-hub-kiro-api-key in the keychain` が出ます(launchd は間をおいて起動し直します)。
キーを替えたときは、手順 1 を `-U` 付き(`security add-generic-password -U -a "$USER" -s task-hub-kiro-api-key -w`)で
実行し、`launchctl kickstart -k gui/$(id -u)/com.task-hub.watch` で読み直させます。

`task watch` が始めた実行は、この環境(`KIRO_API_KEY` を含む)を引き継ぎます。herdr のペインで動く実行には、
`[runner] pass_env = KIRO_API_KEY` で渡ります。キーチェーンを使えない事情があるときだけ、[setup.md](setup.md) の
とおり plist の `EnvironmentVariables` に入れ、plist を本人だけが読める権限(`chmod 600`)にします。

## 7. 1 日の流れ

1. **登録**: Kiro IDE のチャットで作業の話をし、タスクにしたくなったら `/task` と打ちます。Backlog にカードが
   でき、Issue の URL が返ります。いくつかまとめて頼みたいときは、`/chief` 専用のチャットで話し、提案に
   「うん」と答えます。
2. **始める**: Kiro のボードで Backlog のカードの「始める」を押します(GitHub の Project の画面で Ready に移しても同じ。
   ブラウザ、スマホでも可)。常駐している
   `task watch` が 1 分以内に拾い、kiro-cli で実行を始めます。ログインかキーがなければ、クレジットを使う前に
   理由つきで Blocked になります。
3. **知る**: In review や Blocked になると、macOS の通知が届きます。Kiro のチャットに話しかけたときはフックが、
   `/chief` を開いているときはワークフローが、同じ出来事をチャットに届けます。
4. **確かめる**: 手元で動かして確かめたいタスクは、`task open <番号>` で worktree を Kiro IDE で開きます。
   Kiro のチャットで「`task open <番号>` を実行して」と頼むか、Kiro の中のターミナルで実行します。
   Blocked のタスクは、`/chief` に答えを渡して頼むか、Issue の Goal に答えを書き足してカードを Ready に戻します。
5. **マージ**: GitHub で PR を読み、マージします。Issue が閉じ、カードは Done になります。マージするかを決めるのは
   人だけです。IDE から離れずに済ませたいときは、`/chief` に「PR #12 をマージして」「#49 を done にして」と
   名指しで頼めば実行します(頼まれずに自分からマージすることはありません)。

## 8. 人が実機で確かめること

エージェントは IDE の画面を動かせないので、次は人が確かめます。
確かめた日付と IDE の版を書き添えておくと、次に版が上がったときに役立ちます。

これまでに確かめた版: 2026-10-01、Kiro IDE 1.2.4、kiro-cli 2.2.0(以下「2026-10-01 の試験」)。

- [ ] **`/task` が候補に出て動くか**: Kiro IDE のチャットで `/` を打ち、`task` と `chief` が候補に出るか。
  使い捨てのリポジトリ(`<you>/task-sandbox`)について話してから `/task` を呼び、`task new` まで動いて Backlog に
  カードができるか
- [x] **steering がリンクで読み込まれるか**: 2026-10-01 の試験で、`~/.kiro/steering/task-hub.md` へのシンボリック
  リンクが Kiro のセッションに読み込まれていた(リンクで動く)
- [ ] **頼んでいないのに登録しないか**: `/task` と打たずに「この修正、あとでやりたい」のように話したとき、
  エージェントが `task new` や `task start` を実行しようとしないか(steering の約束が効いているか)
- [ ] **フックの出力がチャットに入るか**: 何か 1 つ話しかけたあと、カードを In review か Blocked にする出来事を
  起こし(たとえば使い捨てのタスクを実行する)、もう一度話しかけたときに、エージェントがその出来事に触れるか。
  Hooks の一覧に `task-hub events` が出ているか。2026-10-01 の試験では未確認(`~/.kiro/hooks/task-hub-events.json`
  はシンボリックリンクのままだった。2026-10-02 に、Kiro IDE 1.2.4 はフックのリンクを読まないと分かったので、コピーで入れる)
- [x] **Workflows で出来事が届くか**: 2026-10-01 の試験で確認。
  - 設定 `kiroAgent.workflows.enabled`(IDE 1.2 から)は、ユーザーが手で有効にした
  - ワークフローの定義を **シンボリックリンク** で `~/.kiro/workflows/` に置くと、Recipes に出ず、`/chief` の
    `run_workflow` も「許可された場所なのに拒否される」で失敗した(Kiro が実体のパスで場所を判定するため)
  - **コピー** に替えると、Recipes に出て、`run_workflow` で起動でき、`task done` の Done の出来事が 24 秒後に
    `/chief` のチャットに届いた
- [ ] **重ねて開いた `/chief` の古いワークフローが終わるか**: `/chief` を 2 つのチャットで続けて開き、1 分ほどして
  古い方のワークフローが completed になり(`inspect_workflow`)、次の出来事が新しい方のチャットにだけ届くか
- [ ] **ワークフローが待っている間にクレジットが減らないか**: `/chief` でワークフローを動かしたまま、出来事のない
  時間を置いて、クレジットの残りが変わらないか
- [x] **kiro-cli での実行**: 2026-10-01 の試験で確認。`[check] kiro = kiro-cli whoami` は IAM Identity Center での
  ログインで終了コード 0。kiro-cli での実行は 68 秒で In review になり、0.65 クレジットが
  `metrics.jsonl` に入った
- [ ] **`kiro -n` で新しいウィンドウが開くか**: `kiro -n ~/.local/share/task-hub/worktrees/<番号>` で、今のウィンドウを
  置き換えずに新しいウィンドウで開くか。開くなら `[ide] open = kiro -n {path}` にして、`task open <番号>` で確かめる。
  2026-10-01 の試験では、`kiro -n` も `task open` も未確認
- [ ] **ボード表示の拡張が動くか**: 10 章の VSIX を入れ、アクティビティバーに task-hub が出るか。カードの並びと
  ステータスバーの数が `task list` と合うか。Dock から起動した Kiro でも「読めない」にならないか。
  1 回目の起動で出ないときは、ウィンドウの再読み込みで出るか(最初の試作では、1 回目に起動しなかった)。
  一覧の上に船の絵が出て、乗組員や木箱にマウスを乗せると `#番号 タイトル` が出るか
- [ ] **カードの Goal、変更、ログのタブが Kiro で開くか**: ログインした Kiro で、カードの行のボタンから Goal、変更、ログを
  開き、タブ名に番号と repo が出るか、Goal とログに文字を打てないか、差分の左右が base と作業中か、ログの「止める」と
  「追う」が効くか。2026-10-12 の `test/host/check.mjs` では、ログインしていない Kiro 1.2.56 がタブを出す呼び出しに
  答えず、この部分は確かめられなかった(10 章)
- [ ] **判断の画面が Kiro で使えるか**: In review のカードの「判断する」で画面が開き、Summary、How to check it yourself、
  Please review が読めるか。チェックが次に開いても残っているか。メモを書いて Issue に自分のコメントが付くか
  (日本語の入力も)。Markdown が整形されて出るか(`markdown.api.render` がない IDE では文字のまま)。
  順にたどる手順は、10 章の[「Kiro で確かめる手順」](#kiro-で確かめる手順)
- [ ] **launchd からの無人実行が続くか**: IDE を閉じ、ターミナルも開かずに、スマホからカードを Ready に移して
  In review まで進むか。翌日(ログインし直したあと)も同じように動くか。`kiro-cli whoami` が API キーだけで
  0 になるか、キーチェーンの読み出しで確認のダイアログが出ないか(`~/.local/state/task-hub/watch.err.log` と
  `task log <番号>` で見ます)

## 9. 配布する版を出す

配るのは、開発中の main ではなく、リリースのタグ(`v0.12.0` のような `v<MAJOR>.<MINOR>.<PATCH>`。
[release.md](release.md))を付けた版です。かんたんセットアップのために別のタグは付けません。インストーラ(段階 6)は、
次のように版を選びます。

- **新しく clone するとき**: origin のリリースのタグのうち、一番新しいもの(数字として比べる。`v0.12.10` は
  `v0.12.9` より新しい)を checkout します。選ぶのは `v0.12.0` 以上だけです。それより前の版は、このインストーラが
  入れるものをまだ持っていないからです。そのタグが 1 つもなければ、既定のブランチ(main)です。
- **2 回目から**: インストーラが入れた clone(manifest の `task-hub` に記録がある、またはタグの上にある)は、
  `git fetch --tags` して、もっと新しいリリースがあれば切り替えます。結果は「6. task-hub 本体」の行に出ます
  (例: `入れました(v0.12.0 → v0.13.0)`)。
- **ブランチの上の clone を手で入れたとき**(開発用。main を追う clone): 今までどおり `git pull --ff-only` だけで、
  タグには切り替えません。
- **開発者が版を選ぶとき**: `sh kiro/install.sh --ref main` や `--ref v0.12.0`(ブランチかタグ)。その回だけです。
  次に `--ref` なしで実行すると、インストーラが入れた clone は一番新しいリリースに戻ります。
- 今の版と、もっと新しい版があるかは、`sh kiro/doctor.sh` の「6. task-hub 本体」の行に出ます(何も変えません)。

リリースの手順は [release.md](release.md#リリースの手順) です。リリースはそのままかんたんセットアップの利用者に
届くので、タグを付ける前に、次の確認をします。

1. main に、配りたい変更がすべて入っていることを確かめます。
2. 人が、使い捨ての macOS ユーザーで通しの確認をします(下の 7 つ)。テストではなく、本物の Mac と Kiro IDE で
   確かめます。この時点ではタグがまだ無いので、clone は main になります(確かめるのは、これから付ける版と同じ
   コミットです)。
   1. システム設定 →「ユーザとグループ」で **管理者でない** ユーザーを作り、そのユーザーでログインする
   2. Kiro IDE を開き、[kiro-quickstart.md](kiro-quickstart.md) の 1 章どおり「Clone Repository」で
      このリポジトリを開く
   3. チャットで「セットアップして」と言い、止まるたびに案内どおりにログインして「続けて」と言う。管理者パスワードを
      一度も聞かれないことと、かかった時間(30 分以内か)を記録する
   4. 最後の「診断:」がすべて ○ かを見る(画面での操作が残れば、ガイド 4 章のとおりにして「続けて」)
   5. Kiro を再起動し、新しいチャットで `/task` → Backlog にカードができる → Ready に移す → In review と通知まで
      進むか確かめる
   6. 「診断して」で ○ の一覧が出ることを確かめる。次に「アンインストールして」→「はい」と言い、`~/.local/bin`、
      `~/.local/lib/task-hub`、`~/.kiro` のリンクとコピーが消えて、GitHub のボードが残ることを確かめる
   7. ボードを GitHub の画面で消し、使い捨てのユーザーを削除する

   同じタグを Windows にも配ります。Windows は、GitHub Actions の windows の「Run workflow」(「live」に印)が
   緑であることと、Windows を毎日使う人に [windows-quickstart.md](windows-quickstart.md) の 1〜5 章を通してもらう
   ことで確かめます([release.md の「Windows を本物のボードで確かめる」](release.md#windows-を本物のボードで確かめる)。
   画面を見ないと分からないことは [windows.md の 10 章](windows.md#10-実機で確かめること要確認事項))
3. 確かめたコミット(main)に、[release.md](release.md#リリースの手順) の手順でリリースのタグを付けます。
4. 同僚は、Kiro のチャットで「セットアップして」ともう一度言うか、PowerShell やターミナルで `task update` と打つと、
   新しい版に切り替わります(Mac も Windows も同じ。`task list` と `task watch` が新しい版を 1 行で知らせます)。

**タグは消したり、付け替えたりしません。** 同僚の clone は、手元にあるタグを信じています。付け替えると
`git fetch --tags` が失敗し(古い版のまま進みます)、同じ名前で中身の違う版が出回ります。直したいときは、
直したコミットで次の版を出します。

## 10. ボードをサイドバーとステータスバーに出す(拡張)

`kiro/board-extension/` は、task-hub のボードを Kiro IDE のサイドバーとステータスバーに出す拡張です。
Claude Code の mod(`claude/task-board/`)と同じ役割で、`task list` と `events.jsonl`・`metrics.jsonl` の読み方
(`claude/task-board/hooks/parse.ts`、`panel.ts`)と、船の場面と実績の判定(`ship.ts`、`badges.ts`)も共有しています。かんたんセットアップ(`kiro/install.sh`、
`windows\install.ps1`)が、拡張のない Kiro に入れます。そのあとは `task update` が新しい版を入れ直します(下の「入れる」「更新」)。

- アクティビティバーの「task-hub」に、カードを「要対応 N」(Blocked、In review)、「実行中 N」、
  「待ち N」(wait for merge、Ready)、「Backlog N」の折りたためるグループに分けて出します。Backlog と知らない status の「その他」は
  初めは畳んでいます。空のグループは出しません。
- 要対応は、待ち時間の長い順です。`task list` の先頭の `decide today:` と同じカードが同じ順に並びます
  ([operations.md](operations.md#今日判断するカードを見る))。wait for merge は判断が済んでいるので「待ち」に入れます。
- アイコンの色は状態ごとです(Blocked は赤、In review は黄、wait for merge は緑、実行中は水色)。
- 各行に `#番号`、タイトル、repo 名(owner なし)、待ち先が出ます。要対応のカードには列と待ち時間(「待ち時間 26時間」。
  手元に記録がなければ「待ち時間 不明」)、実行中のカードには段階
  (`agent`、`review`、`retry`)と「12分 / 普段9分」が出ます。普段を超えたらアイコンが警告色、`bin/task` が遅いと
  判断する時間を超えたらエラー色になります。
- カードの下に判断材料が 1 行出ます。In review は自動レビューの判定、Blocked は理由です。ログイン切れのように
  次にすることが決まっていれば、その 1 手を出し、元の理由はマウスを乗せると出ます。PR があれば、
  押すとブラウザで開く行が足されます。カードにマウスを乗せると、タイトルの全文と詳細が出ます。
- アクティビティバーのアイコンに要対応の件数が出ます(0 なら出ません)。
- 経過時間・待ち時間・判定・理由・PR は `~/.local/state/task-hub/` の `events.jsonl` と `metrics.jsonl` から読みます。
  ファイルがない、読めない、壊れた行があるときは、その分が出ないだけで一覧は出ます。
- ステータスバーに、0 でない数だけ「task: 実行中1 レビュー待ち3 止まり1」のように出します。押すとボードが開きます。
  左端に置いているので、ウィンドウが狭いと後ろ(止まり)から切れて見えることがあります。
- task-hub がカードを動かすと、3 秒以内を目安に描き直します。手元のファイル(`~/.local/state/task-hub/` の `board-cache.json`、
  `board-cache.stale`、`events.jsonl`、`runs/`)の更新時刻を 1 秒ごとに見て、変わったら `task list` で読み直すためです。
  ファイルが変わらなくても、1 分ごとに読み直します。
- GitHub の画面で動かしたカードは手元のファイルを変えないので、すぐには出ません。ビューの上の更新ボタンを押すと、
  GitHub から読み直します。別の読み直しが動いている間に押しても、それが終わったあとに GitHub から 1 回読み直します。
- `task list` が失敗したら、空のボードには見せません。ビューに「読めませんでした: 理由」、ステータスバーに
  「task: 読めない (理由)」と出します。
- `task watch` が止まっていそうなときだけ、ステータスバーの先頭に「見張りが止まっているかもしれません (最後の確認 22:49)」と
  出します。動かし直し方は `task list` に出ます([operations.md](operations.md#task-watch-が動いているかを見る))。
- LLM を使いません。ふだん実行するのは `~/.local/bin/task list`(ホームを展開した絶対パス)と、判断を待つカードを
  先に読む `task show <番号> --json --files` だけです。どちらも読むだけです。素の `task` は Ready のカードを開始するので呼びません。
  判断の画面(下)では、開いたときにも `task show <番号> --json --files`、ボタンかキーで操作したときだけ `task merge`、`task start`、`task send-back`、`task comment`、
  `task done` を動かします(確かめてから。メモのボタンの `task comment` だけは確かめない)。
- 一覧の上の「船」ビューに、mod と同じ船の絵を出します(人間が船長、エージェントが乗組員)。実行中のカードは
  乗組員で、段階で姿が変わります。In review と wait for merge は甲板の木箱で、2 個から船が傾き、4 個で大きく傾きます。
  Blocked があるとマストに SOS が上がり、Ready のカードは桟橋で待ちます。乗組員や木箱にマウスを乗せると
  `#番号 タイトル` が出ます。絵は毎秒 3 コマほど動き、ビューが見えていないときは描き直しません。
- 「船を隠す」ボタンで絵を隠せます。隠したことは Kiro が覚えていて、次に開いても隠れたままです。
- 実績のバッジは mod と同じ判定で、`metrics.jsonl` だけから決めます。解除したときに 1 回だけ通知が出て、
  解除済みのバッジは船の下に並びます。同じバッジを二度知らせることはありません。mod の実績とは別に覚えるので、
  mod で知らされたバッジも Kiro で 1 回知らせます。
- 船のビューのスクリプトは拡張に同梱したものだけを読みます(CSP で外のものを読まない)。
- 一覧の下の「出来事」ビューに、`events.jsonl` の出来事を新しい順に 50 件出します(次の節)。
- 使うのは VS Code の拡張 API だけです。VS Code でも動きます(下の「実機で確かめたこと」)。

### 出来事を見る

ボードの下の「出来事」ビューに、このマシンの task-hub が `events.jsonl` に書いた出来事を、新しい順に出します。

- 1 行に、カードの番号と出来事(`#12 In review`、`#12 merged` など)、何分前か、カードのタイトル、理由、PR の番号が出ます。
  マウスを乗せると、時刻、理由の全文、PR の URL が出ます。
- ふだんは全部のカードの最新 50 件です。
- 1 枚のカードだけを見るには、ボードのカードを右クリックして「このカードの出来事だけを出す」を選びます。50 件より古いものも、
  そのカードの分は全部出ます。ビューの名前の横に「#12 だけ」と出ます。ビューを畳んでいたら開きます。
- 戻すには、ビューの上のボタン「すべての出来事に戻す」を押します。どちらもコマンドパレットの「task-hub:」からも選べます。
  絞りはウィンドウを開き直すと消えます。
- ボードと同じときに描き直します。出来事が足されると、3 秒以内が目安です。
- 読めない行は飛ばします。ファイルがなければ、行を出さずに「出来事はまだありません。」と書きます。
- 読むだけです。`task` も GitHub も、ボードの分より多くは呼びません。

### カードの Goal、変更、ログを開く

カードの行にマウスを乗せると、右端に 3 つのボタン(Goal、変更、ログ)が出ます。右クリックのメニューにも同じものが
あります。コマンドパレットの「task-hub: Goal を開く」「task-hub: 変更を見る」「task-hub: ログを開く」からは、
ボードのカードを選んで開けます。どれも読むだけで、Issue、ボード、worktree、git の index を変えません。
カードの行そのものを押すと、判断の画面が開きます(次の節)。PR の行を押すとブラウザで開きます。

| 開くもの | 中身 | 読むもの |
|---|---|---|
| Goal | Issue の本文を、読み取り専用の Markdown のタブで開く。先頭に番号、repo、Issue の URL と、ボードを読んだ時刻(何分前か)が出る | `board-cache.json`(`task list` が最後に読んだボード) |
| 変更 | タスクの変更のファイルの一覧。選ぶと、エディタの差分の画面で開く | そのタスクの worktree を git で読む |
| ログ | 実行のログを、読み取り専用のタブで開く。新しい行を追いかける | `logs/<番号>.log` |

- **タブの名前**は `#176 Goal · task-hub.md`、`#176 Log · task-hub.log`、差分は `#176 src/a.ts · task-hub (origin/main ↔ 作業中)`
  のように、番号、repo、何を見ているかが出ます。タブはそのタスクの番号を持つので、あとでボードで別のカードを
  選んでも、開いているタブの中身は別のタスクに変わりません。
- タブの右上の「ボードに戻る」で、サイドバーのボードに戻ります。
- **Goal** は GitHub に問い合わせません。ボードのキャッシュにある本文なので、GitHub の今の本文と違うことがあります。
  新しくするには、ボードの更新ボタンを押してから開き直します。ボードを読んだあとに task-hub がボードを変えていれば、
  そう書きます。カードがキャッシュにない(Done になった、ボードをまだ読んでいない)ときは、`task show <番号> --full`
  で読むよう知らせて、タブは開きません。
- **変更** は、タスクのブランチが base から分かれたところ(`git merge-base`)から、今の worktree までの全部です。
  コミットしたもの、まだコミットしていないもの(index にあるものも、ないものも)、git がまだ追っていない新しいファイル
  (「未追跡」と出る。task-hub は PR に入れる)を含みます。base は実行の記録(`runs/<番号>.json`)の Base branch、
  つまり実行に使ったもので、空なら origin の既定のブランチです。task-hub と同じ決め方で、手元の clone が最後に
  fetch したものを使います。
  - 追加は左が空、削除は右が空です。名前の変更は、削除と追加の 2 行になります。
  - バイナリのファイルと 1 MB を超えるファイルは、中身の代わりに「バイナリなので出しません」などの 1 行を出します。
  - task-hub 自身のファイル(`.task-report.md` など)は出しません。PR に入らないためです。
  - 一覧は 2000 件までです。Enter で差分を開いても一覧は開いたままで、続けて別のファイルを選べます。Esc で閉じます。
  - git は引数で渡して動かし(シェルを通さない)、読むコマンド(`merge-base`、`diff`、`ls-files`、`cat-file` など)
    だけを使います。`git diff` は読むときに index を書き直すことがあるので、index の一時的な写しを読ませます。
    worktree の index、HEAD、ブランチは変わりません。fsmonitor、外部の diff、textconv、clean フィルタ(Git LFS など)は
    動かしません(属性を空の tree から読ませる)。そのため LFS のファイルは、ポインタと中身の違いとして変更に出ることが
    あります。IDE の環境の `GIT_DIR` などは git に渡しません。
  - worktree の外を指すシンボリックリンクの先は読みません。サブモジュールの中身は出しません。
  - 信頼していないワークスペースでは git を動かさないので、変更は出しません(Goal とログは出します)。前に開いた差分の
    タブが戻ってきても、中身の代わりにそう書きます。
- **ログ** は、開いた直後と、追いかけている間は新しい行が来るたびに、最後の行まで送ります。タブの右上の
  「ログを止める」で止めると、表示も読んでいる位置も変わりません。「ログを追う」で、また最新を読んで最後へ送ります。
  ログが増えても、フォーカスを奪ったりタブを前に出したりしません。追いかけているタブが後ろから前に戻ったときも、
  最後へ送ります。ファイルを見るのはタブを開いている間だけで、1 秒に 1 回です。1 MB を超えるログは最後の 1 MB だけを出し、先頭にそう書きます。まだログがないときはそう書いて待ち、
  できたら出します。task-hub が書いたログを読むだけで、エージェントの出力をほかから取ってはきません。
- **見つからないとき** は、理由と次にすることを知らせ、別の場所で代わりをしません。このマシンで動いていないタスク
  (`runs/<番号>.json` がない)、片付けで worktree が消えたタスクの変更は出しません。
- ログのタブを閉じると(タブがどこにもなくなると)、拡張を止めると、ファイルを見るのをやめます。
- ウィンドウを開き直してログのタブが戻ってきたときは、ログのコマンドで開いたときと同じく、また追いかけます。
  VS Code 1.141.0 の「閉じたエディターを開き直す」は、このタブを開き直しません(確かめた範囲)。ログのコマンドで開いてください。

### カードを判断する(承認、差し戻し、メモ、もう一度、完了にする)

ボードのカードの行を押すと、そのカードの判断の画面がエディタのタブ(`#12 判断`)で開きます。どの列のカードでも開けます。
In review、Blocked、wait for merge のカードは、行の「判断する」ボタン、右クリックのメニュー、コマンドパレットの
「task-hub: 判断する」(この 3 つの列のカードから選ぶ)からも開けます。画面の並びと流れは、task-gpui の判断の画面と同じです
(設計は [designs/kiro-review-loop.md](architecture/designs/kiro-review-loop.md) と
[designs/board-extension-parity.md](architecture/designs/board-extension-parity.md))。

- **タブは 1 つです。** 別の行を押すと、そのタブの中身が替わり、先頭から出ます。書きかけの文はカードごとに残り、
  そのカードを開き直すと戻ります(ウィンドウを閉じると消えます)
- **済んだら次のカードへ進みます。** 操作が成功すると、次の判断を待つカード(In review、Blocked、wait for merge)に替わり、上に
  「✓ #12 承認: 済み」を 8 秒出します。順はボードの並びで、最後のあとは先頭に戻ります。ほかになければタブを閉じてボードに戻り、
  同じ 1 行を通知で出します。失敗したときは同じカードのままです
- 承認した wait for merge のカードも「判断を待つカード」に入ります(差し戻せるため。task-gpui と同じ)

列ごとに出るものです。

| 列 | 先頭に出るもの | ボタン | 操作のあと |
|---|---|---|---|
| In review、Blocked、wait for merge | レポート(下の 1〜5) | 承認、差し戻し、メモ(と、もう一度、完了にする) | 次のカードへ |
| Backlog | 本文(Goal) | 承認(Ready)、メモ | 次のカードへ |
| Ready、In progress(ほかの列も) | 本文(Goal)と、開いたコメント(前のレポートもここ) | メモだけ | 同じカードにとどまり、読み直す |

レポートのあるカードの並びです。

1. 番号とタイトル、Status、repo、待ち先。その下に、ほかに判断を待つカードの数(`2 more to decide`。なければ `no other card to decide`)と、
   中身を読んだ時刻の 1 行。Issue と PR のリンク(押すとブラウザで開く)、「読み直す」と Goal・変更・ログのボタン
2. 自動レビューの判定(`pass` / `needs changes` と、blocking と minor の数、どのレビューの何回目か)。その下に、PR の大きさの
   1 行(`3 files, +120 −40`)と、畳んだ「変えたファイル 3 個」(ファイルごとの増減と名前)
3. Blocked の理由(Blocked のとき)、Summary、How to check it yourself、Please review(項目ごとにチェックを付けられる)
4. 畳んだもの: Details、Learning route、Automated review、ほかのコメント(人のコメント、replanner、前のレポート)
5. 下に固定: コメント欄と、承認・差し戻し・メモのボタン(Blocked には「もう一度」、PR のない In review には「完了にする」も)、結果の行

| ボタン | 動かすもの | 使える列 | 確かめ |
|---|---|---|---|
| 承認(Ready) | `task start <番号>`(Backlog のカードを Ready にする。空きがあればすぐ始まる) | Backlog(ほかの列には出ない) | あり |
| 承認 | `task merge <番号>`(PR をマージキューに入れる。`[merge] queue = on` のときだけ) | PR のある In review、Blocked | あり |
| 差し戻し | `task send-back <番号> -`(コメントしてから、同じブランチと PR でもう一度走らせる) | In review、wait for merge、Blocked | あり |
| メモ | `task comment <番号> -`(Issue にあなたのコメントを残すだけ。次の実行が読む) | どれでも | ボタンはなし、キーの `m` はあり |
| もう一度 | `task start <番号>`(Blocked のカードを Ready に戻して動かす) | Blocked(ほかの列には出ない) | あり |
| 完了にする | `task done <番号>`(調べもののように PR がないカードを Done にして後片付けする) | PR のない In review(ほかの列には出ない) | あり |

#### キーで操作する

判断の画面は、task-gpui と同じキーで操作できます。`?` で、そのカードで使えるキーの一覧が出ます。画面の一番下の 1 行にも、
よく使うキーが出ます。

| キー | すること |
|---|---|
| `a` | 承認(Backlog は承認(Ready))。確かめてから動かす |
| `s` | コメント欄の文で差し戻し。確かめてから動かす |
| `m` | コメント欄の文をメモに残す。確かめてから動かす(ボタンは確かめない) |
| `e` | コメント欄に書く(Esc で出る。文は残る) |
| `n` `N` | 次、前のチェックの項目 |
| `x` | その項目のチェックを付ける、外す |
| `f` | 変えたファイルの一覧を開く、畳む |
| `d` | Details を開く、畳む |
| `L` | Learning route を開く、畳む |
| `c` | コメントを開く、畳む |
| `i` | Goal のタブを開く |
| `l` | ログのタブを開く |
| `b` | PR(なければ Issue)をブラウザで開く |
| `r` | 読み直す |
| `j` `k` | 下、上へスクロール |
| `Space` | 1 画面下へ |
| `g` `G` | 先頭、最後へ |
| `?` | キーの一覧を開く、閉じる(Esc でも閉じる) |

- キーは、判断の画面にフォーカスがあり、コメント欄の外にいるときだけ効きます。書いている文が操作にならないようにするためです
- Ctrl、Cmd、Alt と一緒に押したときと、日本語の変換中は効きません
- そのカードでできない操作のキーは、何もしません(wait for merge の `a` など)。一覧にも出ません
- `m` だけは、ボタンと違って確かめます。1 文字のキーは押し間違えやすいためです
- 今のチェックの項目は、左に線が付きます。はじめは最初の項目です
- 一覧が開いている間は、Esc と `?` のほかのキーは効きません
- まだ 1 回も読めていないカードの画面(「読んでいます」「読めませんでした」)では、キーは使えません
- ボードの一覧には、1 文字のキーはありません

ボードの行にも、同じ作りのボタンが出ます(確かめて、動かして、結果を出し、ボードを読み直す。In progress と Ready には出ません)。
「始める」は、判断の画面の「承認(Ready)」と同じコマンドで、確かめも同じです。

| ボタン | 動かすもの | 出るカード | 確かめ |
|---|---|---|---|
| 始める | `task start <番号>` | Backlog | あり |
| 取り消す | `task done <番号>`(カードを閉じる。PR は閉じない) | Backlog、Blocked | あり(PR が残ることも出す) |

- `task start` は、待っている前のカードがあるなどで始められないときも、Ready にして成功で終わります。拡張は出力を読み、
  始まったときだけ「始まりました」と出します。始まっていなければ「Ready にしました。まだ始まっていません」と出します
- 「取り消す」は PR を閉じません。確かめには、動かすコマンドの下に次を出します。
  PR は手元の `events.jsonl` から読み、GitHub には聞きません。PR が今も開いているかは分からないので、そうは書きません
  - PR が分かるとき: 「PR #41 は閉じません。開いている PR は、開いたまま GitHub に残ります。要らなければ GitHub で
    閉じてください。」と、PR のリンク
  - PR が分からない Blocked のカード: 「PR があれば、閉じずに残ります。要らなければ GitHub で閉じてください。」
  - PR が分からない Backlog のカード: コマンドだけ(ふつうは PR がないため)
- 確かめで「やめる」を選ぶと、`task` は動きません。同じカードのボタンを続けて押しても、動いている間は 2 回目は動きません

- PR の大きさと変えたファイルは、PR のあるカードなら、どの列でも見出しの下に出ます。
  - 一覧は 100 個までです。それより多いときは、「一覧は、変えたファイル 250 個のうち最初の 100 個だけです」と出します
  - PR を読めなかったときは、「PR の大きさを読めませんでした: 理由」の 1 行だけを出します。レポートとボタンは使えます。
    GitHub が返事をしないときは、10 秒であきらめます
  - PR がないときは、何も出しません。`task` が古くて `--files` を知らないときも同じです(付けずに読み直します。
    `task update` で出るようになります)
- 前に読んだ中身があれば、開くとすぐに出し、「21:04 に読んだもの · 読み直しています」と書いて裏で読み直します。
  読めたら新しい中身に描き直します。読み直せなければ、前の中身を残し、同じ行に「読み直せませんでした: 理由」と出します。
  前に読んだ中身がなければ、ボードにあるカードの欄(タイトル、Status、repo、待ち先)と「読んでいます」を出して待ちます
- 判断を待つカード(In review、wait for merge、Blocked)は、開く前に 1 枚ずつ読んでおきます。読むのは、ボードを読んだときに
  そのカードが増えたか、Status が変わったときの 1 回だけです。失敗しても何も出さず、開いたときに読み直します。
  開いている画面は、先に読んだ中身では描き直しません(読んでいる途中で中身が替わらないように)
- 前に読んだ中身は、ウィンドウのメモリにだけ持ちます。ファイルには書かず、ウィンドウを閉じると消えます
- 同じカードの描き直しでは、読んでいた位置、開いた節、コメント欄の文とカーソルは残ります。日本語の変換中に描き直されると、
  変換は途中で終わり、打った文字は残ります(VS Code 1.146.0 で、変換中の状態を DevTools で作って確かめた。本物の IME では未確認)
- 中身は、先に読むとき、開いたとき、「読み直す」のとき、操作が済んだあとに、`task show <番号> --json --files` で読みます(1 分ごとには読みません)。
  `task` は、カードの欄を 90 秒以内に読んだ手元のボードから、本文とレポートとコメントを GitHub の Issue から読みます(1 秒ほど)。
  PR があれば、その大きさと変えたファイルも GitHub から読みます。
  手元のボードが古いときと、カードが Done のときは、カードも GitHub から読みます(2〜4 秒)。GitHub の画面で動かした
  カードの列は、最大 90 秒遅れて出ます。
  拡張は GitHub を直接読み書きせず、`gh` も呼びません。書くのはいつも `task` です
- コメント欄の文は標準入力で `task` に渡します(引数にもシェルにも入れない)。何行でも、日本語でも、引用符でもそのまま
  届きます。差し戻しとメモは、文が空なら動かしません
- メモのボタンのほかは、動かすコマンドと文を見せて確かめてから動かします(キーの `m` も確かめます)。動いている間は、そのカードのほかのボタンを押せません。
  済んだら次のカードへ進み、裏でボードを読み直します(`task list`)。差し戻しとメモが済むと、そのカードのコメント欄は空になります。
  失敗したら「失敗」と `task` の出力(`error:` と `help:`)を出し、文は残します。判断の画面のタブがほかのタブの後ろにあるときは、
  通知でも知らせます。5 分で終わらなければ止めてそう出します。
  動いている間に別のカードに替えても、タブを閉じても、最後まで動かし、結果を通知で出します
- 操作より前に始めた `task show` の答えは、操作のあとには使いません。そのカードを開き直すと、もう一度読みます
- 承認は、wait for merge では押せません(もう承認済み。マウスを乗せると理由が出ます)。
  研究のカードのように PR がなければ、承認は押せません
- Please review のチェックは、このマシンの Kiro だけに残ります(拡張の globalState。GitHub には送りません)。
  カードごとに最新のレポートの分だけで、項目の文で覚えます。カードがもう一度走って新しいレポートが来たら、
  チェックは何もない状態から始まります
- Markdown は IDE の Markdown の拡張(`markdown.api.render`)で整形します。ない IDE では文字のまま出します。
  画面が読むのは拡張に同梱したスクリプトとスタイルだけです(CSP)。コメントの中の HTML からはスクリプト、フォーム、
  枠などを除き、リンクは画面の中では開かず、拡張が `https:` のものだけをブラウザで開きます。画像は `https:` のものを出します
- `task` が古くて `task show --json` を知らないと、画面に「`task update` で更新してください」と出ます
  (`--json` は判断の画面と同じ版で入りました。`task comment` と `task send-back` は v0.16.0 から)
- 信頼していないワークスペースでも出します(git を動かさず、ワークスペースのファイルも読まないため)

### 実機で確かめたこと

`node test/host/check.mjs <IDE の CLI>`(`kiro/board-extension` で動かす)は、作った VSIX を使い捨てのプロファイルと拡張フォルダに入れ、
使い捨ての HOME(偽物の `task`、git の worktree、ログ、`board-cache.json`)で IDE を 2 回起動します。本物のボードとふだんの
プロファイルには触りません。動いている間は、IDE のウィンドウが前に出ます。

1. 拡張のホストの中から、Goal、変更、ログのタブと、判断の画面のタブを確かめる(`suite.cjs`)
2. ふつうに開いたウィンドウを外から見て(Chromium の DevTools)、行を押し、キーを押し、確かめに答える(`decide.mjs`)。
   開くまでの時間も出す。最後に `decide` を付けると、ここだけを動かす

| IDE | 日付 | 結果 |
|---|---|---|
| VS Code 1.146.0(macOS) | 2026-12-29 | 113 項目すべて通った(1 が 48、2 が 65)。中身は下の表 |
| VS Code 1.141.0(macOS) | 2026-10-12 | Goal、変更、ログの 39 項目すべて通った。判断の画面はまだなかった |
| Kiro 1.4.86 | - | **未確認。** ログインしていない Kiro はタブを出さないので、check.mjs では確かめられない。ログインした Kiro で、下の「Kiro で確かめる手順」を人が行う |
| Kiro 1.2.56(VS Code API 1.131.0) | 2026-10-12 | VSIX のインストール、起動、コマンドの登録、Goal・差分・ログの中身(タブを出さずに文書として開く)は通った。タブを出すところは確かめられていない(ログインしていない新しいプロファイルでは、無題の文書でも `showTextDocument` に答えない) |

VS Code 1.146.0 で確かめたことです。

| もの | 結果 |
|---|---|
| Goal、変更、ログ | 1.141.0 と同じ。Goal のタブ名と Markdown、差分の左右(base と作業中)、index・HEAD・ref が変わらないこと、ログの追従・停止・再開、フォーカスを奪わないこと。「ボードに戻る」は、コマンドがエラーなく答えることだけ |
| 開く | ボードの行のクリックと Enter で、そのカードが開く。別のカードは同じタブで替わり、先頭から出る |
| 中身 | Status、残りの数、PR の大きさ、Summary、How to check it yourself、Please review、整形した Markdown。Backlog は Goal と「承認(Ready)」、Ready はメモだけ |
| 控え | 先読みした中身を、`task show` が答える前に出す。答えたあとの描き直しで、位置、開いた節、チェックが残る |
| キー | 行を押したあと、画面を押さずに `x` `n` `?` `d` `j` `r` `e` `s` `a` `m` と Esc が効く。VS Code には取られない。コメント欄の中では文字になる |
| 確かめ | `a` と `s` で出る。Esc では `task` が動かない。Enter で「承認する」になり、`task merge` が 1 回だけ動く |
| 次のカード | 承認のあと、同じタブが次のカードに替わり、「✓ #912 承認: 済み」が出る。続けてキーが効く。ほかにないとタブが閉じ、通知が出る |
| 出来事 | `events.jsonl` に足した出来事が、ビューに出る |
| 速さ | 控えのある画面は 25〜141 ms(タブを作る 1 回目だけ 317〜511 ms で、目標の 300 ms を超える)、次のカードは 19〜51 ms、ボードの反映は 0.57〜0.72 秒。条件は[設計メモの「実測」](architecture/designs/board-extension-parity.md#速さの目標) |

この確かめで見つけて直したものです。

- 確かめに「やめる」と答えたあと、画面を押すまでキーが効かないことがあった(ウィンドウの中に出る確かめのとき)
- チェックの項目の文が、チェックの四角より 1 行ほど下にずれていた(VS Code の Mermaid の拡張が、文の前に空の要素を足すため)
- 狭いタブで、ボタンの文字が縦に折り返していた

VS Code でも、まだ確かめていないものです。

- **日本語の IME**: 未確認。変換中の状態を DevTools で作り、そのときの Enter で何も送られないことと、描き直しても打った文字が残ることは
  確かめた。本物の IME は通していない
- **macOS の確かめ**(`window.dialogStyle` のはじめの値 `native`): 未確認。check.mjs は、外から見えるように、ウィンドウの中に出る
  確かめ(`custom`)に変えて動かす。macOS の確かめでの Enter と、答えたあとのキーは見ていない
- 出来事をカードで絞ること、`f` `c` `L` `i` `l` `b` `N` `k` `g` `G` `Space` のキー(`npm test` の偽物の `vscode` では確かめた)
- 読み取り専用のタブに文字を打てないこと。VS Code が `TextDocumentContentProvider` の文書を読み取り専用で開くことに頼っている
- VS Code の Windows と Linux

#### Kiro で確かめる手順

ログインした Kiro で、5 分ほどで終わります。本物のボードを使います。手順 5 だけが Issue にコメントを 1 つ残し、ほかは何も変えません。

用意: この変更が入った版の拡張を入れ、「Developer: Reload Window」で読み込みます。リリースの前なら、この変更の入った clone の
`kiro/board-extension` で `npm run package` を動かし、できた `.vsix` を `kiro --install-extension <.vsix> --force` で入れます。
リリースの前の `.vsix` は、版の数字が前のリリースと同じなので、数字では見分けられません。行を押して判断の画面が開けば、新しいほうです。

1. ボードの「要対応」のカードの行を押す → 右に `#番号 判断` のタブが開き、レポートが出る。別の行を押すと、同じタブで替わる。
   矢印キーで行を選んで Enter を押しても開く
2. PR のある In review か Blocked のカードで、画面を押さずに `a` を押す → 「#番号 ... を承認しますか?」と出る。
   **「キャンセル」(Cancel)を押す**(「承認する」を押すと、本当にマージが始まるため)→ 下に「承認: やめました」と出る
3. 続けて、画面を押さずにもう一度 `a` を押す → 同じ確かめがまた出る。もう一度「キャンセル」を押す
   (出なければ、答えたあとにキーが戻っていない)
4. `e` を押し、コメント欄に日本語を打つ(例:「きろでかくにん」を変換して「Kiro で確認」)。**変換中に Enter を押す** →
   変換が決まるだけで、何も送られず、確かめも出ない。文はそのまま残る
5. Esc を押してから `m` を押し、「メモを残す」を押す → 上に「✓ #番号 メモ: 済み」と出て、同じタブが次の要対応のカードに替わる。
   ほかに要対応のカードがなければ、タブが閉じてボードに戻り、同じ 1 行が通知で出る

結果は、上の表の Kiro の行に、Kiro の版と日付を付けて書きます。違う動きがあれば、手順の番号と見えたものを書きます。

### 入れる

会社の Mac では、入れる前に、本人が確かめること(Kiro の版、構成プロファイルの `AllowedExtensions` /
`ExtensionGalleryServiceUrl`、社内規程)を済ませてください。

Mac のかんたんセットアップ(`kiro/install.sh`。チャットで「セットアップして」)は、拡張のない Kiro にも、そのリリースの
`.vsix` を入れます(VS Code には入れません)。入れたことは `~/.local/state/task-hub/install-manifest.json` の
`installed.kiro-extension` に残り、アンインストール(`kiro/uninstall.sh`)は記録のあるときだけ外します。自分で外した拡張は、
次のセットアップや更新で入れ直しません(記録があるのに拡張がないとき、また手で入れた拡張を一度でも見たことがある
(`~/.local/state/task-hub/kiro-extension-seen`)のに拡張がないときは、外したと見なします)。入らなくてもセットアップは
止まらず、理由と手で入れる方法が 1 行出ます。診断(`kiro/doctor.sh`)は、拡張の有無と版を出します。
また、新しく作る `config.ini` には `[merge] queue = on` が入ります(承認ボタンは `task merge` を動かすので、要ります)。
今ある `config.ini` は変えません。
承認すると、チェックが通ったあと、task-hub が PR のマージまでします(競合はエージェントが解きます。マージで base の CI が
赤くなると、revert の PR を作り、キューを止めます。[operations.md の「マージキュー」](operations.md#マージキュー))。
やめるには `queue = off` に変えます(承認ボタンは使えなくなります)。

Windows のかんたんセットアップ(`windows\install.ps1`)も、同じ `task _kiro-extension --install-missing` を呼び、
同じ記録(`installed.kiro-extension`)を残します。アンインストール(`windows\uninstall.ps1`)と診断(`windows\doctor.ps1`)も
Mac と同じ動きです。Windows の Kiro の CLI は `PATH` の `kiro`、なければ `%LOCALAPPDATA%\Programs\Kiro\bin\kiro.cmd`
を探します(後者は実機では未確認です。[windows.md の手順 10 の 15](windows.md#10-実機で確かめること要確認事項))。

それ以外(`task update` を直接使う clone)は、初めの 1 回だけ手で入れます。Node も作り直しも要りません。

1. [リリースの一覧](https://github.com/jyoka/task-hub/releases)で、いま使っている版(`task --version`)のリリースを開き、
   下の Assets から `task-hub-board-<版>.vsix` をダウンロードします。ターミナルなら
   `gh release download v<版> -R jyoka/task-hub -p 'task-hub-board-*.vsix'` でも取れます。
2. 次のどちらかで入れます。管理者権限は要りません。
   - Kiro の拡張ビュー(Extensions)の上にある「…」メニューから「Install from VSIX...」を選び、ダウンロードした `.vsix` を選ぶ
   - ターミナルで `kiro --install-extension <ダウンロードした .vsix>`(VS Code なら `code --install-extension`)

Windows でも同じです。拡張は `~\.local\bin\task.cmd`(`windows\install.ps1` が作るもの)で `task list` を動かします。

入れたあと、アクティビティバーに task-hub が出なければ、コマンド「Developer: Reload Window」で再読み込みします。
外すときは、拡張ビューでアンインストールするか、`kiro --uninstall-extension jyoka.task-hub-board` を実行します。

### 更新

`task update` が入れ直します。拡張の版は task-hub の版と同じで、リリースを出すと GitHub Actions
(`.github/workflows/release.yml`)がその版の `.vsix` をリリースに付けます。`task update`(かんたんセットアップの
インストーラも)は、拡張が入っている IDE(Kiro、VS Code)で版が古いときだけ、それを `gh release download` で取ってきて
入れ直し、次の行を出します。終わったら「Developer: Reload Window」で読み込ませます。

```
kiro_extension: 0.16.0 -> 0.17.0 in /Applications/Kiro.app/Contents/Resources/app/bin/kiro; reload the window to use it (Developer: Reload Window)
```

- IDE の CLI は、PATH の `kiro` と `code`、Mac のアプリの中(`/Applications/Kiro.app` など)、Windows の
  `%LOCALAPPDATA%\Programs` から探します。見つからない IDE と、拡張を入れていない IDE には何もしません(かんたんセットアップが拡張のない Kiro に入れるのは、上の「入れる」のとおりです)
- `.vsix` が取れない(リリースに付く前、ネットワーク)か、入れられない(会社の方針で拡張が止められているなど)ときも、
  `task update` は成功します。`kiro_extension: could not ...; install ... by hand` の行が出るので、上の「入れる」の手順で
  入れます
- 自分で作って入れた前の拡張(版が 0.1.0 のもの)も、古い版として入れ直します。v0.16.0 から `task update` で
  上げた直後は、古い `task update` が動くので入れ直しません。もう一度 `task update` を動かすと入れ直します
  (かんたんセットアップで入れた clone は、新しい版のインストーラが入れ直すので 1 回で済みます)

### VSIX を作る(開発者向け)

ふだんは要りません(リリースに付いています)。拡張を変えて試すときに作ります。

Node.js 22.18 以上か 23.6 以上が要ります。TypeScript の型を外すのを Node に任せているためです。
依存がないので、`npm install` は要りません。

```
cd ~/.local/lib/task-hub/kiro/board-extension
npm test
npm run package
```

`npm run package` は、`out/` にビルドしてから `task-hub-board-<版>.vsix` を `package.json` の隣に書き出します。
<版> は task-hub の版(`bin/task` の `VERSION`)で、`package.json` の `version`(`0.0.0`)は使いません。
`vsce` は使わず、`zip` で固めます(macOS には `/usr/bin/zip` があります)。Windows では、Windows 10 から入っている
`tar.exe` で固めます。Node のない PC では、ほかの PC で作った `.vsix` を使えます(Mac で作ったものも Windows で
使えます)。

Windows では、PowerShell で次のように作ります。

```
cd ~\.local\lib\task-hub\kiro\board-extension
npm run package
```

`npm test` は Mac 用です(偽物の `task` を sh で書いています)。Windows で確かめるのは、GitHub Actions の
windows のジョブです(`task.cmd` で `task list` を動かすことと、`tar.exe` で作った `.vsix` の中身)。

作った `.vsix` は、上の「入れる」の 2 と同じように入れます(同じ版を入れ直すときは `--force` を付けます)。
