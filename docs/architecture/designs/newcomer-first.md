# はじめての人が覚えずに使える task-hub(Kiro のチャットとボタンだけ)

設計メモです(2026-11-30)。GitHub もターミナルも使ったことのない人(PM や、エンジニアでない同僚)が、
かんたんセットアップ(Kiro のチャットで「セットアップして」)のあと、コマンドも GitHub の言葉も覚えずに
「頼む → 進む → 決める → 終わる」を回せるようにします。今あるコマンドと設定は 1 つも消しません。
実装の PR で、hld.md、lld.md、kiro-ide.md、両方の quickstart、README も直します。

## 何を、なぜ

- 困っていること(持ち主の言葉): コマンドが多く、覚えることが多すぎる。GitHub もプログラミングも知らない
  はじめての人には重い
- 対象の人: Kiro IDE は使える。GitHub、ターミナル、Issue、PR、ブランチ、マージ、CI を知らない。
  かんたんセットアップ(Mac は `kiro/install.sh`、Windows は `windows/install.ps1`)で入れた
- コードで確かめた、今いちばん重い穴(下の棚卸しの表の詳細)
  1. **ボードの拡張が入らない。** かんたんセットアップは `kiro/board-extension/` を入れない(kiro-ide.md 10 章)。
     入れるには Node 22.18 以上で `npm run package` をして、「Install from VSIX」をする。はじめての人には無理で、
     判断の画面(kiro-review-loop.md)も届かない
  2. **始めるのに GitHub の画面が要る。** `/task` のあと「ブラウザでボード(Project)を開き、カードを Ready に移します」
     (kiro-quickstart.md 5 章)。拡張に「始める」ボタンはない
  3. **承認ボタンが、かんたんセットアップの設定では必ず失敗する。** 承認は `task merge` で、`[merge] queue = on` の
     ときだけ動く。`kiro/install-board` の `config` が書くのは `[board]`、`[runner] agent`、`[check] kiro`、`[ide] open`
     だけ。押すと `error: the merge queue is off` が英語で出る。キューを進めるのは `task watch`(常駐)だが、常駐は任意
  4. **調べもののカードを終える手段が画面にない。** PR のない In review は承認できない(`applies`)。終えるのは
     `task done` だけ
  5. **言葉が GitHub のまま。** 拡張の行と判断の画面に `In review`、`Blocked`、`wait for merge`、`Backlog`、`pass`、
     `needs changes`、`PR #1`、`Summary`、`How to check it yourself`、`Please review` がそのまま出る。OS の通知は
     `#12 In review: <タイトル>` と `verdict: pass` と PR の URL(`notification()`、英語)
  6. **`/task` が task-hub 自身を作業先にしうる。** セットアップのあと Kiro で開いているのは task-hub の clone なので、
     スキルの「`git remote get-url origin` から repo を決める」で `jyoka/task-hub` になる(推測ではなくスキルの手順どおり)
- やること
  - はじめての人はコマンドを打たない。Kiro のチャット(steering と `/task`)と、拡張のボタンと通知で全部できるようにする
  - はじめての人が見るところ(拡張、Kiro の中の通知、Kiro のチャット)の言葉を平易にする。GitHub の言葉は
    マウスを乗せたときの説明に残す
  - かんたんセットアップが拡張を入れる。承認が動く設定にし、常駐を平易な言葉で勧める
  - `task help` を短くし(4 つのコマンドと「Kiro ならチャットで言う」)、全部は `task help --all`
  - セットアップのあと 1 回だけ、見本のカードで一周するツアーを拡張で出す
- やらないこと
  - コマンド、フラグ、設定、出力の形を消す、変える(`task help` の既定の表示だけが短くなる)
  - `bin/task` の出力を日本語にする(AGENTS.md: コマンドの出力は英語)。平易な日本語は拡張、Kiro の中の通知、
    チャットに置く
  - Claude Code の mod(`claude/task-board`)、task-gpui、`/chief` のスキルの言葉を変える(拡張が共有の部品の上で言い換える)
  - 実行中のタスクを画面から止める(今も Ctrl-C だけ。決定事項 19)
  - GitHub の Project の「Item closed」を自動で有効にする(GraphQL に有効にするミューテーションがない。
    2026-11-30 にスキーマを読んで `deleteProjectV2Workflow` しかないことを確かめた)

## 今あるものの棚卸し(セットアップから最初の承認まで)

記号: **要る** = はじめての人も出会う(言葉は平易にする)、**隠す** = 出さない(経験者はそのまま使える)、
**代わりに** = チャット、ボタン、インストーラが代わりにする。出典は README、kiro-quickstart.md、
windows-quickstart.md、kiro-ide.md、setup.md、`skills/task`、`skills/chief`、`kiro/steering`、`COMMANDS`、拡張。

### A. セットアップ

| 今出会うもの | どこで | 変えたあと |
|---|---|---|
| GitHub のアカウント | quickstart の前提 | 要る |
| Kiro の「Clone Repository」と「Clone from GitHub」、`jyoka/task-hub` を選ぶ | quickstart 1 章 | 要る(リポジトリを開くのはこの 1 回だけ) |
| 「Do you trust the authors」 | quickstart 1 章 | 要る |
| チャットで「セットアップして」、Run の許可 | quickstart 2 章 | 要る |
| GitHub のログイン(8 文字のコード、Authorize) | quickstart 3 章 | 要る |
| kiro-cli のログイン(矢印キーで方法を選ぶ) | quickstart 3 章 | 要る |
| 「続けて」 | quickstart 4 章 | 要る |
| Project の「Item closed」を GitHub の画面で有効にする | quickstart 4 章 | 要る(API がない)。言い方だけ直す |
| 「Enable Workflows」をコマンドパレットで | quickstart 4 章 | 要る(settings.json が素の JSON でないときだけ) |
| Kiro の再起動 | quickstart 5 章 | 要る |
| ボードの拡張を作って入れる(Node、`npm run package`、Install from VSIX) | kiro-ide.md 10 章 | **代わりに**: インストーラ |
| 常駐(「常駐も入れて」、launchd か Task Scheduler) | quickstart 5 章 | 要る。セットアップの最後に平易な言葉で勧める(はいと言ったときだけ) |
| `config.ini` の `[board]`、`[runner]`、`[check]`、`[ide]` | kiro-ide.md 2 章 | 隠す(インストーラが書く) |
| `[merge] queue = on` | operations.md | **代わりに**: 新しいセットアップが書く(決めてほしいこと 4) |
| Slack トリアージ(⌃⌥S) | quickstart 5 章 | 隠す(入るが、最初の道には出さない) |
| 「診断して」「アンインストールして」 | quickstart | 要る(困ったときだけ) |

### B. 最初のタスクを頼む

| 今出会うもの | どこで | 変えたあと |
|---|---|---|
| `/` を打って `task` と `chief` が出るか確かめる | quickstart 5 章 | 隠す(ツアーが「チャットで〜をタスクにして、と言う」を教える) |
| `/task`(スラッシュのコマンド) | quickstart 5 章 | **代わりに**: 「〜をタスクにして」と言えばよい(今の steering でも明示の依頼として通る) |
| `/chief` と、その費用の注意 | README、kiro-ide.md 7 章 | 隠す(慣れた人の道具) |
| 作業するリポジトリ `owner/name` | `skills/task` の repo | **代わりに**: チャットが平易に聞く。task-hub の clone を作業先にしない(決めてほしいこと 6) |
| base ブランチ、`--agent`、`--research`、`--blocked-by` | `skills/task` | 隠す(チャットが決める。調べものは「調べもの」と言い換える) |
| Goal、受け入れ条件、`### Ready conditions` | `skills/task` | 隠す(チャットが書く。画面では「頼んだこと」) |
| `task check`(GO / NO-GO、Readiness) | `skills/chief`、README | 隠す |
| 返事の「Move the card to Ready (or run `task start`)」 | `skills/task` 3 | **代わりに**: Kiro では「ボードの『始める』を押すと始まります」と返す(steering) |

### C. 始める、進む、知る

| 今出会うもの | どこで | 変えたあと |
|---|---|---|
| ブラウザで Project を開き、カードを Ready に移す | quickstart 5 章 | **代わりに**: 拡張の「始める」(`task start <番号>`) |
| 列の名前 Backlog、Ready、In progress、In review、wait for merge、Blocked、Done | README、拡張、通知 | 要る。平易な言葉にする(下の言葉の表) |
| 段階 `agent`、`review`、`retry` | 拡張の行 | 要る。「作業中」「自動チェック中」「直している」 |
| 「12分 / 普段9分」 | 拡張の行 | 要る(そのまま) |
| OS の通知 `#12 In review: …`、`verdict:`、`review:`、PR の URL | `notification()` | 要る(英語のまま。決めてほしいこと 5)。Kiro の中に日本語の通知を足す |
| フックが文脈に足す `task-hub: new events since your last message` | `kiro/task-events-since` | 隠す(チャットが平易に言い換える) |
| 長引く実行の「Ctrl-C in its tab」 | `notification()`、`/chief` | 隠す(Kiro では herdr のタブがない人が多い。止めるのは今のまま) |

### D. 決める

| 今出会うもの | どこで | 変えたあと |
|---|---|---|
| GitHub で PR を読んでマージする | README、quickstart、kiro-ide.md 7 章 | **代わりに**: 判断の画面の「承認」(`task merge`)。キューと常駐が取り込む |
| `/chief` に「PR #12 をマージして」 | kiro-ide.md 7 章 | 隠す |
| 判断の画面の見出し Summary、How to check it yourself、Please review、Details、Learning route、Automated review | 拡張 | 要る。平易な言葉にする |
| 判定 `pass` / `needs changes`、`blocking` と `minor` | 拡張 | 要る。「問題なし」「直すところあり」「直すべき N、小さな指摘 N」 |
| Blocked の答えを Goal に書き足して Ready に戻す | README、kiro-ide.md 7 章 | **代わりに**: 判断の画面の差し戻し(答えを書いて押す。もう `task send-back` がある) |
| ログインが切れて止まったカードをもう一度 | quickstart | **代わりに**: 判断の画面の「もう一度」(`task start <番号>`) |
| 「変更を見る」(差分)、`task open <番号>` | 拡張、kiro-ide.md 7 章 | 「変わったファイル」は残す。`task open` は隠す |
| 承認したときの英語の出力(`merge:`、`help[1]:`) | 判断の画面の結果の行 | 平易な 1 行を先に出し、`task` の出力は「詳しく」に畳む |

### E. 終わる

| 今出会うもの | どこで | 変えたあと |
|---|---|---|
| マージで Issue が閉じ、Done | README | 要る(「完了」)。常駐のキューが取り込み、完了にする |
| 調べもののカードを `task done <番号>` で閉じる | `skills/chief` | **代わりに**: 「完了にする」ボタン |
| 要らなくなったカードを閉じる(`task done`) | README | **代わりに**: 「取り消す」ボタン(始める前と止まっているカード) |
| `task update`、新しい版 | quickstart | 要る(今どおり「セットアップして」と言う) |

### F. コマンド(`task help` に今出る 21 行)

| コマンド | 変えたあと |
|---|---|
| `task`(引数なし) | 隠す(拡張は呼ばない。Ready を始めるため) |
| `task list` | 代わりに: 拡張が 1 分ごと。短い help に残す |
| `task show` | 代わりに: 判断の画面(`--json`)。短い help に残す |
| `task start` | 代わりに: 「始める」「もう一度」。短い help に残す |
| `task merge` | 代わりに: 「承認」。短い help に残す |
| `task send-back` | 代わりに: 「差し戻し」 |
| `task comment` | 代わりに: 「メモ」 |
| `task done` | 代わりに: 「完了にする」「取り消す」 |
| `task new` | 代わりに: チャット(「〜をタスクにして」) |
| `task update` | 代わりに: チャット(「セットアップして」) |
| `task log` | 代わりに: 拡張の「作業の記録」のタブ |
| `task watch` | 代わりに: 常駐(インストーラ) |
| `task events` | 代わりに: フック、ワークフロー、拡張の通知 |
| `task open`、`intake`、`share`、`check`、`review`、`stats`、`digest`、`feedback` | 隠す(`task help --all` に残る) |

まとめ: 今は、コマンド 21 行、GitHub の画面での操作 3 つ(Item closed、Ready に移す、PR をマージ)、手で入れる拡張 1 つ、
英語の列の名前 7 つと見出し 6 つに出会います。変えたあとは、打つコマンド 0、GitHub の画面での操作 1 つ
(Item closed。セットアップで要るときだけ)、チャットで言うこと 4 つ(「セットアップして」「続けて」「〜をタスクにして」
「診断して」)、ボタン 7 つ(始める、判断する、承認、差し戻し、メモ、完了にする、取り消す。「もう一度」は止まったときだけ)です。

## はじめての人の道(変えたあと)

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant Chat as Kiro のチャット
    participant Ext as 拡張(ボード、判断の画面)
    participant T as task(bin/task)
    participant GH as GitHub
    You->>Chat: 「セットアップして」→ ログイン → 「続けて」
    Chat->>T: kiro/install.sh(変更: 拡張を入れる、承認の設定、常駐を勧める)
    You->>Chat: 「常駐も入れて」(勧められて、はいと言ったとき)
    Note over You,Ext: Kiro を再起動すると、ツアー(新規)が 1 回開く。見本のカードで一周する
    You->>Chat: 「〜をタスクにして」
    Chat->>T: task new(作業先はチャットが平易に聞く)
    T->>GH: Issue とカード(始める前)
    You->>Ext: カードの「始める」(新規)
    Ext->>T: task start 番号
    Note over T,GH: 作業中。自動チェックと直しもこの間。あなたは何もしない
    T-->>Ext: events.jsonl に In review
    Ext-->>You: 通知「#12 の結果が届きました」[判断する](新規。OS の通知も今どおり)
    You->>Ext: 判断の画面で「自分で確かめる手順」を読み、「承認」
    Ext->>T: task merge 番号
    T->>GH: 常駐の task watch が取り込み、完了にする
    Ext-->>You: 通知「#12 が完了しました」(新規)
```

止まったとき(Blocked)は、通知「#12 が止まりました: <理由>」から判断の画面を開き、答えを書いて「差し戻し」、
ログインが切れただけなら「もう一度」を押します。調べもの(PR のないカード)は「完了にする」で終わります。

## 変わる部品(HLD)

- Kiro の拡張(`kiro/board-extension/`)
  - `src/words.ts`(新規。`vscode` なし): 言葉の表。列、段階、判定、レポートの見出し、`task` の結果の平易な 1 行と、
    よく出るエラー(`the merge queue is off`、古い `task`、`gh` のログイン、利用の上限)の言い換え
  - `src/board.ts`(変更): 行の説明、グループの名前、ステータスバーを言葉の表で出す。共有の `panel.ts`、`parse.ts` は変えない
  - `src/report.ts`、`src/page.ts`、`src/decide.ts`(変更): 見出しと結果の言い換え。操作に「もう一度」(`start`)、
    「完了にする」「取り消す」(`done`)を足す
  - `src/actions.ts`(新規): ボードの行のボタン「始める」「取り消す」と、ビューの上の「新しいタスク」
  - `src/notify.ts`(新規): `events.jsonl`(もう 1 分ごとに読んでいる)の新しい行から、日本語の通知と「判断する」ボタン
  - `src/tour.ts`、`media/tour.js`、`media/tour.css`、`media/tour-sample.json`(新規): ツアーと見本のカード。
    見本の判断の画面は練習のモードで、`task` を動かさない
  - 設定 `taskHub.words`(新規。`plain` が既定、`github` で今の言葉)
- かんたんセットアップ
  - `kiro/install.sh`、`windows/install.ps1`(変更): PR #149 の `task _kiro-extension`(入っている古い拡張だけを入れ直す)に、
    拡張がまだない Kiro にも入れるモードを足し、9 の段階から呼ぶ。VSIX の取り方(`gh release download`)と
    `--install-extension` は PR #149 のまま。新しい `config.ini` に `[merge] queue = on`。最後に常駐を勧める 1 行
  - `kiro/doctor.sh`、`windows/doctor.ps1`、`kiro/uninstall.sh`、`windows/uninstall.ps1`(変更): 拡張の確かめと、記録したときだけ外す
  - `.github/workflows/release.yml`: PR #149 で入る(リリースを出したとき VSIX を作ってリリースに付ける)。この設計では変えない
- Kiro のチャット
  - `kiro/steering/task-hub.md`(変更): 言葉の表、はじめての人が言うこと(「〜をタスクにして」「#12 を始めて」
    「今どうなってる?」)、作業先を聞く決まり、返事の言い方
  - `kiro/workflows/task-hub-events.workflow.json`(変更): `tell-chief` のプロンプトに言葉の表を足す
- `bin/task_hub.py`(変更): `main` の `help` だけ。短い表示と `--all`。`COMMANDS` は変えない

```mermaid
flowchart LR
    subgraph setup["かんたんセットアップ(変更)"]
        inst["install.sh / install.ps1(変更)<br/>拡張の段階、queue = on、常駐を勧める"]
        rel["release.yml(PR #149)<br/>VSIX をリリースに付ける"]
    end
    subgraph kext["Kiro の拡張(変更)"]
        words["words.ts(新規)<br/>言葉の表"]
        board["board.ts(変更)<br/>行、グループ、ステータスバー"]
        decide["判断の画面(変更)<br/>もう一度、完了にする、取り消す"]
        acts["actions.ts(新規)<br/>始める、新しいタスク"]
        notify["notify.ts(新規)<br/>日本語の通知"]
        tour["tour.ts(新規)<br/>見本のカードで一周"]
    end
    steer["kiro/steering/task-hub.md(変更)<br/>言葉、言うこと、作業先"]
    help["task help(変更)<br/>短い表示と --all"]
    cli["task start / done / merge /<br/>send-back / comment(既存)"]
    ev[("events.jsonl(既存)")]
    rel -- "gh release download" --> inst
    inst -- "--install-extension" --> kext
    words --> board
    words --> decide
    words --> notify
    acts --> cli
    decide --> cli
    ev --> notify
    notify -- "判断する" --> decide
    tour -. "練習のモード。task を動かさない" .-> decide
```

hld.md の 3 章の表の「mod、Kiro の拡張」の行: 書かないことは変わらない(書くのは `task`、拡張は globalState だけ)。
人が押したときに動かすコマンドに `task start` と `task done` が増える。

## 流れ(LLD)

### 始める、完了にする、取り消す

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant B as ボードの行(src/actions.ts)
    participant T as task(子プロセス)
    You->>B: 「始める」(始める前のカード)
    B->>You: 確かめ(モーダル)「#12 を始めますか? AI が作業を始めます」
    B->>T: task start 12
    T-->>B: 終了コード、出力
    B->>You: 済み: 「#12 を始めました」/ 失敗: 言い換えた 1 行と task の出力
    B->>B: ボードの更新(--max-age 0)
```

| ボタン | 動かすもの | 出る列 | 確かめ |
|---|---|---|---|
| 始める | `task start <id>` | Backlog | あり |
| もう一度(判断の画面) | `task start <id>` | Blocked | あり |
| 完了にする(判断の画面) | `task done <id>` | PR のない In review(調べもの) | あり |
| 取り消す | `task done <id>` | Backlog、Blocked | あり(「カードを閉じます。元に戻すには GitHub で開き直します」) |
| 新しいタスク(ビューの上) | `task` を動かさない。Kiro のチャットを開き「〜をタスクにして」を案内する | いつも | なし |

- 「新しいタスク」でチャットを開く方法(コマンドの名前と、文を入れられるか)は Kiro では分からない(推測。実機で確かめる)。
  開けなければ、チャットで言うことを書いた案内を出す
- In progress と Ready には何も足さない(止めるのは今のまま人の Ctrl-C)
- Status の遷移は増えない(`task start` と `task done` がもとから持つもの)

### 拡張の通知

```mermaid
sequenceDiagram
    autonumber
    participant R as 1 分ごとの読み(extension.ts、既存)
    participant N as src/notify.ts(新規)
    participant GS as globalState(taskHub.eventsSeen)
    actor You as あなた
    R->>N: events.jsonl の中身(readFiles、既存)
    N->>GS: 前に見た行の数
    alt 初めて(数がない)
        N->>GS: 今の行の数(過去は知らせない)
    else 新しい行がある
        N->>GS: 新しい行の数を先に書く
        N-->>You: In review、Blocked、Done ごとに 1 つ(まとめて 3 つまで、残りは「ほか N 件」)
        You->>N: 「判断する」
        N->>N: taskHub.task.decide(番号)
    end
```

- 文は `events.jsonl` の欄と要点(`verdict`、`reason`)から言葉の表で作る。LLM を使わない
- 行が減った(ファイルが作り直された)ら、今の数に合わせて何も出さない

### ツアー

- 初めて拡張が動いたとき(globalState の `taskHub.toured` がない)に 1 回開く。コマンド「task-hub: はじめてのツアー」で何度でも開ける
- 5 枚: 1. task-hub がすること(頼む、始める、承認だけを決める) 2. ボードの見方(グループと言葉) 3. 見本のカード
  「#0 見本: 議事録のテンプレートを作る」の判断の画面(`media/tour-sample.json` の `task show --json` と同じ形) 4. チャットで言うこと
  5. 通知と、止まったとき
- 見本の判断の画面は `decide.ts` に練習のモードで開かせる。`taskCli` の代わりに決まった結果を返すものを渡し、
  ボタンは「練習なので何もしていません。本物なら、AI が取り込みます」と出す。見本のカードはボードの一覧に出さない

### `task help`

```
task-hub: AI agents work the cards on your board; you decide what starts and what goes in.
In Kiro, say it in the chat instead: "make this a task", "start #12", "what needs me?"
commands:
  task list        # the board: what runs and what needs you (starts nothing)
  task show <id>   # a task and its latest report
  task start <id>  # start a task, or run a stopped one again
  task merge <id>  # approve a task's result ([merge] queue = on)
help: every command: task help --all; one command's flags: task <command> --help
```

`task help --all`、`task --help --all` は今の全部の一覧。`-h`、`--help`、`help` は短い表示。知らないコマンドのエラーの
`commands:` の行は今のまま。4 つのコマンドの選び方は決めてほしいこと 3。

## データ

- 手元のファイル(lld.md の 5 章)
  - `state/install-manifest.json`(変更): 鍵 `kiro_extension` を足す。書く者は今と同じ(Mac は `kiro/install.sh`、Windows は
    `windows/install.ps1`)。読む者はアンインストーラと診断。値は入れた拡張の ID と、入れたときのリリースのタグ
    (`{"id": "jyoka.task-hub-board", "tag": "v0.17.0"}`)。タグが変わったときだけ `--force` で入れ直す
  - `~/.config/task-hub/config.ini`(変更): ファイルを新しく作るときだけ `[merge] queue = on` を足す。あるファイルには足さない
    (`task update` はかんたんセットアップの clone ではインストーラを動かすので、足すと今の人のキューが黙って入る)
  - `events.jsonl`、`metrics.jsonl` などの形は変わらない。task-rs(`rust/`)が読むファイルの形も変わらない
- Kiro の globalState(task-hub のファイルではない): `taskHub.eventsSeen`(数)、`taskHub.toured`(真偽)
- Kiro の設定: `taskHub.words`(`plain` / `github`)
- GitHub: リリースに `task-hub-board-<版>.vsix` が 1 つ付く。Issue、Project の欄や設定は増えない
- 1 つのファイルに書くのは 1 者、は変わらない(拡張は手元のファイルを書かない。インストーラの記録はインストーラだけ)

## 外部の呼び出しと費用

| 呼び出し | いつ | 費用 |
|---|---|---|
| 言葉、通知、ツアー、`task help` | いつも | GitHub 0(`events.jsonl` は今も 1 分ごとに読んでいる) |
| 「始める」「もう一度」 | 人が押して確かめたとき | `task start` と同じ: ボードの読み、Status の `item-edit` と `MOVE_TO_TOP`、`sync`。あとのボードの更新(`--max-age 0`)1 回 |
| 「完了にする」「取り消す」 | 人が押して確かめたとき | `task done` と同じ(テストでは `field-list` 1、`issue view` 1、`issue close` 1、`item-edit` 1、`item-list` 2、`move-to-top` 1)。あとのボードの更新 1 回 |
| VSIX の取得(`gh release download`) | セットアップのとき、`task update` で版が変わったとき | REST 2 前後(リリースの読みと、添付の取得) |
| CI の `gh release upload` | リリースを出したとき | 持ち主の Actions の分。利用者には 0 |
| `[merge] queue = on`(新しいセットアップ) | キューに PR があるときだけ | キューのあるリポジトリごとに 1 分に GraphQL 2 前後、マージ 1 回につき 1。キューが空なら 0 |

`task watch` の 1 時間あたりの費用(約 60 ポイント)は、この設計では変わりません。ただし、勧めに「はい」と言って常駐を
入れた人は、その分を自分のアカウント(1 時間 5000 ポイント)で使いはじめます。

## 失敗したとき

- 拡張の段階(取れない、チェックサムがない古いリリース、Kiro の CLI が見つからない、入れるのが失敗): セットアップを止めない。
  ○ に「ボードの拡張は入れられませんでした: <理由>」を添え、次にすることを 1 行出す。診断も × ではなく注記にする
  (task-hub は拡張なしで動くため)
- 通知(ファイルが読めない、壊れた行、通知が出せない): 何も出さず、ボードは今どおり。globalState に数を書けなければ通知を出さない
  (同じものを二度出さないほうを選ぶ)
- ツアー(見本が読めない、Webview が開けない): 開かずに `taskHub.toured` を書かない。ボードは今どおり
- 「始める」の失敗: 言い換えた 1 行と `task` の出力。`task start` は Status を Ready にしてから `sync` するので、`sync` が
  失敗してもカードは順番待ちに残り、次の `task watch` か「始める」で始まる。その旨を出す
- 「承認」したが常駐がない: キューに入ったまま進まない。結果の行に「常駐が動いていないと、取り込みは次に task-hub が動くまで
  待ちます」と出す(拡張から常駐が動いているかは分からない)
- `task` が古くて `start` や `done` の出力が違う: 終了コードだけで済み / 失敗を決め、出力はそのまま畳んで出す
- Kiro のウィンドウが 2 つ: 通知が 2 回出ることがある(globalState の読みと書きは 1 回ではない)。数を先に書いて狭くするが、
  なくはならない

## 互換性

- 何も消さない。経験者のコマンド、フラグ、出力は今どおり。`task help` の既定の表示だけが短くなり、全部は `--all`
- 古い `bin/task` の `task help --all`: `--all` を見ずに全部を出すので、docs に `task help --all` と書いてよい
- 古い `bin/task` と新しい拡張: `task start`、`task done` は昔からある。`task show --json` がなければ今の案内のまま
- 新しい `bin/task` と古い拡張: 変わらない
- Claude Code の mod と task-gpui: 共有の `panel.ts`、`parse.ts` を変えないので、言葉は今のまま
- 今のかんたんセットアップの人: 次の「セットアップして」か `task update` で拡張が入る。`config.ini` は変えない(キューはオフのまま。
  承認を押すと、言い換えた案内「承認には設定が要ります。チャットで『承認を使えるようにして』と言ってください」を出す)
- VS Code で使う人: 拡張は今どおり動く。ツアーと案内の「Kiro のチャット」は、VS Code ではそのまま読み替える
- Windows: 拡張は `task.cmd` を `cmd.exe` で動かす(今と同じ)。引数は決まった語と数字の番号だけ。Kiro の CLI の場所は
  Mac と違う(推測: `%LOCALAPPDATA%\Programs\Kiro\bin\kiro.cmd`。実機で確かめる)
- Mac の Kiro の CLI(推測: `/Applications/Kiro.app/Contents/Resources/app/bin/kiro`、または PATH の `kiro`)。実機で確かめる
- `kiro/steering/task-hub.md` は `~/.kiro/steering` に入るので、タスクを動かす kiro-cli も読むと考える(推測)。足す節には
  「task-hub のタスクを worker、reviewer、replanner として動かしているときは使わない」と書く

## 確かめ方

- `tests/test_task.py`
  - `test_help_is_short_and_points_to_every_command`: `task help`、`-h`、`--help` は短い表示(4 つのコマンド、`help --all` の行)。
    `task help --all` は `_` で始まらない全部のコマンド
  - `test_readme_lists_every_command` と `test_help_lists_feedback`: `task help --all` を読むように変える
- `kiro/board-extension/test/`
  - `words.test.ts`(新規): `StatusLifecycle` の全部の列と段階に言葉がある。知らない列はそのまま出す。`github` の設定で今の言葉。
    docs の言葉の表と同じ
  - `board.test.ts`: 行の説明、グループ名、ステータスバーが平易な言葉。マウスを乗せた説明に GitHub の言葉
  - `extension.test.ts`: 「始める」は Backlog だけ、「もう一度」は Blocked だけ、「完了にする」は PR のない In review だけ、
    「取り消す」は Backlog と Blocked だけ。確かめで「やめる」なら動かない。動かす引数は `start <id>`、`done <id>` だけ。
    通知は初めては出さず、新しい In review、Blocked、Done ごとに 1 つ、「判断する」で判断の画面が開く。壊れた行で止まらない。
    ツアーは 1 回だけ開き、練習のモードでは `task` を 1 回も動かさない(偽物の `exec` の呼び出しが 0)
- `tests/test_install.py`、`tests/test_windows.py`: 偽物の `gh` と Kiro の CLI で、VSIX を取り、入れ、記録する。添付がない、
  CLI がない、入れるのが失敗しても最後まで進み、注記が出る。タグが同じなら入れ直さない。アンインストールは記録したときだけ外す。
  新しい `config.ini` に `[merge] queue = on`、ある `config.ini` には足さない
- `tests/test_ci.py`: release.yml のテストは PR #149 にある
- 守る約束(lld.md の 9 章): 27 を変える(拡張が動かす `task` に `start <id>`、`done <id>`)。28 を足す(ツアーの練習のモードは
  `task` を動かさない)。29 を足す(`task help --all` は全部の公開コマンドを出す)
- 実際に: かんたんセットアップを新しい Mac と Windows のアカウントで通し、拡張が入ること、ツアーが開くこと、調べもののカードを
  「始める」から「完了にする」まで、試験用のリポジトリのカードを「始める」から「承認」で完了まで(常駐あり)

## タスクの分け方

1 タスク = 1 PR。各 PR は、自分が変える使い方の docs(kiro-ide.md、quickstart、README の両方)を同じ PR で直す。

| # | タスク | --blocked-by | 受け入れ条件 |
|---|---|---|---|
| 1 | 拡張の言葉(`words.ts`、行、グループ、ステータスバー、判断の画面の見出しと結果の 1 行、`taskHub.words`) | なし | 言葉の表のとおりに出る。`github` で今の言葉。共有の mod の部品は変わらない。kiro-ide.md 10 章に言葉の表 |
| 2 | `task help` を短く、`--all` で全部 | なし | 上の短い表示。README の両方の「`task help`」を「`task help --all`」に。テスト 2 本の読み替え |
| 3 | 拡張のボタン: 始める、もう一度、完了にする、取り消す、新しいタスク | 1 | 上の表の列でだけ出て、確かめてから動く。約束 27。quickstart の 5 章の「ブラウザで Ready に移す」を「始める」に |
| 4 | 拡張の通知(`events.jsonl` から日本語、「判断する」) | 1 | 初めては出さない、1 件ずつ、3 件まで。失敗で何も止まらない |
| 5 | (PR #149 で済み)リリースに VSIX を付け、`task update` が入っている古い拡張を入れ直す | なし | - |
| 6 | Mac のかんたんセットアップが拡張のない Kiro にも入れる(`task _kiro-extension` のモード、install.sh、doctor.sh、uninstall.sh、記録) | 5 | 失敗しても止まらない。タグが同じなら入れ直さない。kiro-quickstart.md と kiro-ide.md 10 章の「入れる」 |
| 7 | Windows のかんたんセットアップが拡張を入れる(install.ps1、doctor.ps1、uninstall.ps1) | 5 | 6 と同じ。windows-quickstart.md、windows.md |
| 8 | かんたんセットアップの既定: 新しい `config.ini` に `[merge] queue = on`、最後に常駐を勧める | 決めてほしいこと 4 | 新しいファイルだけに足す。常駐は「はい」のときだけ。`.kiro/steering/setup.md` と両方の quickstart |
| 9 | Kiro のチャットを平易に(steering の言葉、言うこと、作業先の決まり、workflow のプロンプト) | 1 | 言葉の表は 1 の docs の表と同じ(テストで突き合わせる)。task-hub の clone を作業先にしない。worker のときは使わない |
| 10 | はじめてのツアー(見本のカードと練習のモード) | 1、3 | 1 回だけ開く、コマンドで開き直せる、`task` を動かさない。両方の quickstart の 5 章の始めにツアー |

一番小さく効くのは 1(Kiro の拡張を使う人が最初に見るところで、拡張の中だけで済む)。2 と 5 は 1 と並べて進められる。
はじめての人に届くかは 5 → 6、7 で決まるので、5 を早めに始める。

## HLD・LLD に入れる変更

- hld.md
  - 3 章の図と表「mod、Kiro の拡張」: 「始める」「もう一度」「完了にする」「取り消す」で `task start`、`task done` を動かす。
    `events.jsonl` から日本語の通知。ツアー(`task` を動かさない)
  - 4.2 の図: `events` から「Kiro の拡張の通知」への線
  - 7 章: かんたんセットアップが VSIX をリリースから入れる。新しい設定は `[merge] queue = on`
- lld.md
  - 3 章のコマンドの表: `help` の行(短い表示と `--all`)
  - 5 章の表: `install-manifest.json` の `kiro_extension`。`config.ini` の書く者「インストーラ(新しいときだけ `[merge] queue`)」
  - 「Kiro の拡張の判断の画面」の操作の表に「もう一度」「完了にする」。新しい節「Kiro の拡張のボタンと通知とツアー」
  - 7 章の外部の呼び出し: 拡張の `task start <id>`、`task done <id>`。インストーラの `gh release download`
  - 9 章: 27 の変更、28、29
- design.md の決定事項(43): はじめての人が見るところ(拡張、Kiro の中の通知、Kiro のチャット)は平易な日本語にし、
  `bin/task` の出力は英語のまま。言葉の表は 1 か所(kiro-ide.md)に置き、拡張と steering はそれに合わせる(決定事項 39 と同じ考え)。
  拡張が動かすコマンドを `start` と `done` に広げる(決定事項 42 の「`task` を呼ぶだけ」は変わらない)

## ドキュメントとのずれ

- kiro-quickstart.md 5 章「カードを Ready に移したときに自動で始めるには、Kiro を開いておくか、次の『常駐』を入れます」:
  Kiro を開いておくだけでは始まらない。フック(`task-events-since`)とワークフロー(`task-events-watch`)は `task events` を
  読むだけで、拡張は `task list` と判断の画面のコマンドだけを動かす。Ready を始めるのは常駐の `task watch`、`task`、
  `task start` だけ(windows-quickstart.md は常駐だけを書いていて合っている)
- kiro-review-loop.md と kiro-ide.md 10 章は承認を `task merge` にしたが、かんたんセットアップの `config.ini` には `[merge]` がない。
  かんたんセットアップの人には、承認はいつも `the merge queue is off` で終わる
- kiro-ide.md 7 章の 4、5(「`task open` を実行して」と頼む、GitHub で PR を読んでマージ)は、判断の画面ができた今は
  Kiro の人の主な道ではない(誤りではない)

## 決めてほしいこと

1. **言葉の表。** 案は下。拡張で平易な言葉を全員の既定にするか(`taskHub.words` で今の言葉に戻せる)、はじめての人だけにするか。
   案は全員の既定(拡張はもう日本語で、GitHub の言葉はマウスを乗せると出るため)

   | 今 | 案 | | 今 | 案 |
   |---|---|---|---|---|
   | Backlog | 始める前 | | Summary | まとめ |
   | Ready | 順番待ち | | How to check it yourself | 自分で確かめる手順 |
   | In progress | 作業中 | | Please review | 見てほしいところ |
   | In review | 確認待ち | | Details | 詳しく |
   | wait for merge | 取り込み待ち | | Learning route | 読む順番 |
   | Blocked | 止まっている | | Automated review | 自動チェックの中身 |
   | Done | 完了 | | pass / needs changes | 問題なし / 直すところあり |
   | PR | 変更の提案 | | merge | 取り込む(ボタンは「承認」) |
   | Issue | タスクのページ | | repo | プロジェクト |
   | Goal | 頼んだこと | | CI、checks | 自動テスト |

2. **ツアーは見本のカードか、本物のカードか。** 案は見本(クレジットを使わず、ボードに Issue が残らず、GitHub の呼び出しが 0)。
   本物にするなら、`<you>/tasks` での小さな調べものを 1 枚作って始めることになる
3. **`task help` を全員で短くするか。** 案は全員(全部は `--all`、各コマンドの `--help` は今どおり)。短い表示の 4 つは
   `list`、`show`、`start`、`merge` でよいか(`merge` はキューがオンのときだけ動く。代わりに `send-back` もありうる)
4. **承認を動かすための既定。** 新しいかんたんセットアップで `[merge] queue = on` を書くか。今の人の `config.ini` にも足すか
   (案は足さない)。常駐はセットアップの最後に勧めるが、入れるのは今どおり「はい」のときだけでよいか
5. **通知の言葉。** 案は、OS の通知は `bin/task` が英語のまま出し、Kiro の中に日本語の通知を足す(AGENTS.md の「出力は英語」を守る)。
   Kiro を開いているときは英語と日本語の 2 つが出る。はじめての人には OS の通知を減らす(`[notify] events`)か、
   `bin/task` の通知の文だけ日本語を許す(AGENTS.md の決まりを変える)か
6. **はじめての人のタスクの作業先。** チャットが「どのプロジェクトの作業ですか」と平易に聞き、task-hub の clone は作業先にしない、
   でよいか。自分のプロジェクトがない人は `<you>/tasks` で調べものだけにするか
7. **Kiro のチャットで「#12 を始めて」を `/chief` の外でも受けるか。** 今の steering は `/chief` の中の名指しの依頼だけを書いている。
   案は、始めると読むだけの質問は受け、承認と完了はボタン(と `/chief`)だけ
8. **VSIX の配り方。** 決まった(PR #149): リリースに CI が付け、`gh` のログインで取る。残るのは、セットアップで拡張の
   ない Kiro にも入れてよいか(PR #149 は、入っているものを新しくするだけ)
