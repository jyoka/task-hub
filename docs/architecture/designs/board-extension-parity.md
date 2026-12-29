# Kiro の拡張を task-gpui の水準に上げる

設計メモです(2026-12-28)。Kiro / VS Code の拡張(`kiro/board-extension/`)を、機能と速さで task-gpui(`gpui/`)に
そろえます。操作は今と同じく `task` を呼ぶだけで、拡張は GitHub に直接書きません(決定事項 42)。
実装の PR で、hld.md、lld.md、kiro-ide.md、design.md も直します。

## 何を、なぜ

### 困っていること

持ち主の言葉(2026-12-28)です。

- 拡張は task-gpui より機能が少ない
- GitHub まわりなど、全体に反応がやけに遅い印象がある
- 使い心地も良くない。まず調べて、task-gpui の水準まで上げたい

調べた結果、判断の画面そのものは拡張にもあります(2026-11-30、[kiro-review-loop.md](kiro-review-loop.md))。
差が大きいのは、速さ、判断の流れ(次のカードへ進む、Backlog とメモ)、キー操作、PR の大きさです。

### やること

1. ボードを、手元のファイルが変わったら 3 秒以内に描き直す(今は 60 秒ごと)
2. 判断の画面は、前に読んだ中身を先に描き、裏で読み直す。判断を待つカードは先に読んでおく
3. `task show` を手元のボードから読むようにして、1 回を約 4 秒から 1.5 秒以内にする(`bin/task_hub.py`)
4. 判断の画面を task-gpui と同じ流れにする: 1 つのタブ、済んだら次のカードへ、`N more to decide`、Backlog の承認、
   どのカードにもメモ、ボードの行を押す(Enter)と開く
5. 判断の画面をキーで操作できるようにする(task-gpui と同じキー、`?` で一覧)
6. PR の大きさと変えたファイルを出す(`task show --json --files`。`bin/task_hub.py` が `gh pr view` を読む)
7. 出来事のビューを足す(task-gpui の EVENTS。カードで絞れる)
8. 本物の VS Code と Kiro で、判断の画面と速さを確かめる

### やらないこと

- 拡張が `gh` を呼ぶこと、GitHub に直接書くこと。読むのも書くのも `task` だけ(決定事項 42 のまま)
- ボードを 1 枚の Webview に作り直すこと(下の「作りの案」の B。選ばない理由もそこ)
- 拡張が `board-cache.json` を自分で解いてカードを作ること(案 C)。Goal のタブが本文を読むのは今のまま
- 船、実績、ステータスバー、もう一度、完了にする、取り消す、変更のタブ、ログのタブを変えること。task-gpui にない
  拡張だけの機能は残す
- `gpui/`、`rust/`、`rex/` の変更
- `task watch` の動きと費用の変更
- VS Code に拡張を入れる仕組み(今はかんたんセットアップが Kiro にだけ入れる)

## 調べたこと

### 測ったこと(2026-12-28、この Mac、本物のボードを読むだけ)

`~/.local/bin/task`(0.17.0、`~/.local/lib/task-hub`)を `/usr/bin/time -p` で測りました。ボードの開いているカードは 8 枚です。
引数なしの `task`、`task watch`、`task start` は動かしていません。

| 測ったもの | 時間(real) | 確かめ方 |
|---|---|---|
| `task list`(`board-cache.json` が 90 秒以内) | 0.12、0.13 秒 | 2 回 |
| `task list --max-age 1`(GitHub から開いているカードを読む) | 1.12、1.19 秒 | 2 回。キャッシュを使わせないために 1 秒にした |
| `task show 492 --json`(判断の画面が開くたびに呼ぶもの) | 4.00、3.74、3.65 秒 | 3 回。出力は 24 KB |
| 上の内訳: `get` → `tasks(include_done=True)` → `fetch_items` | 2.73 秒(GraphQL 3 回) | `python3 -m cProfile -s cumtime` で 1 回 |
| 上の内訳: `issue`(`gh issue view`) | 0.86 秒 | 同じ。`gh issue view` だけを測っても 0.94 秒 |
| 拡張がボードを作る処理(`toBoard`、`detailsOf`、`tree`。本物の `events.jsonl` 2.4 MB と `metrics.jsonl` 584 KB) | 8〜11 ms | `board.ts` を Node で読み込んで 3 回。スクリプトは scratchpad に置いた(リポジトリに入れていない) |
| `(cd kiro/board-extension && npm test)` | 88 件、86 通過、2 skip(Windows だけのもの)、22 秒 | 1 回。`npm ci` は要らなかった |

`task show` の GraphQL 3 回は、Project の読み(`PROJECT_QUERY`)と、Done を含むカードの読みです。開いているカードは 8 枚なのに、
Done のカードまで読んでいます。

### コードで確かめたこと

| こと | 場所 |
|---|---|
| 拡張はボードを 60 秒ごと(`EVERY_MS`)に `task list` で読む。手元のファイルの変化は見ない | `kiro/board-extension/src/extension.ts` の `activate`、`refresh` |
| 更新ボタンは `task list --max-age 0`。`--max-age 0` は `forget_board` で `board-meta.json` を消すので、次のコマンドは Project を読み直す | `extension.ts` の `runTaskList`、`bin/task_hub.py` の `cmd_list`、`forget_board` |
| 判断の画面は開くたびと「読み直す」で `task show <id> --json` を待つ。前に読んだものは持たない。待つ間は「読んでいます...」の 1 行 | `src/decide.ts` の `load`、`src/page.ts` の `notice` |
| `task show` は `get` で `tasks(include_done=True)` を呼び、Done を含む全部のカードを GitHub から読む。`fetch_items` は `board()` を `saved_ok` なしで呼ぶので、Project も読む | `bin/task_hub.py` の `cmd_show`、`get`、`tasks`、`fetch_items`、`board` |
| 操作が済むと、`refresh()`(`task list --max-age 0`)と `load()`(`task show --json`)を順に待ってから描き直す | `decide.ts` の `actNow` |
| 描き直しは `webview.html` を丸ごと入れ替える | `decide.ts` の `draw` |
| Markdown は 1 つずつ `markdown.api.render` を await する(レポートの項目とコメントの数だけ) | `decide.ts` の `render`、`draw`、`page.ts` の `markdownOf` |
| 判断の画面を開けるのは In review、wait for merge、Blocked だけ(`decidable`)。Backlog は行の「始める」(Goal を見ずに確かめ)、Ready、In progress にはメモの入口がない | `src/report.ts` の `DECIDE`、`decidable`、`package.json` の `menus` |
| カードの行を押しても何も開かない。`item.command` は PR の行(`link`)にだけ付く | `src/board.ts` の `cardNode`、`extension.ts` の `getTreeItem` |
| 判断の画面は 1 枚に 1 つのタブ。済んだあとも同じカードのまま。次のカードへは進まない | `decide.ts` の `openDecide`、`actNow` |
| キー操作がない。`package.json` に `keybindings` がなく、`media/decide.js` はクリックと入力だけを受ける | `package.json`、`media/decide.js` |
| 確かめは VS Code のモーダル(`showWarningMessage` の `modal: true`)。メモは確かめない | `decide.ts` の `actNow`、`report.ts` の `confirms` |
| PR の大きさと変えたファイルは出さない。「変更」のボタンは、このマシンの worktree を git で読むタブを開く | `page.ts`、`src/tabs.ts`、`src/inspect.ts` |
| 拡張は `events.jsonl` を毎分読むが、判定、理由、PR、経過時間に使うだけで、出来事の一覧は出さない | `extension.ts` の `readFiles`、`board.ts` の `detailsOf` |
| task-gpui の watcher は 1 秒ごとに `board-cache.json`、`board-cache.stale`、`events.jsonl`、`runs/*.json` の更新時刻を見て、変わったときだけ別スレッドで読み直す。GitHub は読まない | `gpui/src/data.rs` の `signature`、`load`、`gpui/src/main.rs` の `watch` |
| task-gpui の判断の画面は、カードの欄を手元のボードからすぐ出し、コメントの控え(`state/task-gpui/comments-*.json`)を描いてから、別スレッドで GitHub を読む。PR の大きさ(`gh pr view`)も同時に別スレッドで読む | `gpui/src/main.rs` の `open_decision`、`read_diff` |
| task-gpui は操作が済むと次の判断するカードへ進み、上に 8 秒の緑の行を出す。判断しないカードへのメモはとどまる | `gpui/src/data.rs` の `next_to_decide`、`after_action`、`main.rs` の `decide_next`、`show_flash` |
| task-rs も手元のボードだけを読み、ファイルが変わると描き直す。コメントは別スレッドで読み、`state/task-rs/` に控える | `rust/README.md` の「The local board」「The Issue's comments」 |
| `write_atomic` は同じフォルダの一時ファイルから置き換える。`runs/<id>.json` を書くと `runs/` の更新時刻も変わる | `bin/task_hub.py` の `write_atomic` |
| task-hub がボードを変えると `board-cache.stale` に時刻を書く。それより前に読んだキャッシュは `task list` が使わない | `bin/task_hub.py` の `cached_items`、`BOARD_STALE` |
| この Mac の Kiro には拡張 0.17.0 が入っている。VS Code には入っていない | `kiro --list-extensions --show-versions`、`code --list-extensions --show-versions` |

### 推測(実装の最初か、手で確かめる)

- 操作のあとの待ちは約 6 秒(`task list --max-age 0` 約 1.9 秒と `task show` 約 3.8 秒)。測ったのは `task show` と、
  GraphQL 1 回あたりの約 0.9 秒(2.73 秒 ÷ 3)だけで、`--max-age 0` は測っていない(`board-meta.json` を消すため)。
  `task merge`、`task send-back` そのものの時間も測っていない(本物のボードを変えるため)
- `webview.html` を入れ替えると、Webview の文書が読み直され、読んでいた位置とフォーカスが先頭に戻る
  - 分かったこと(カード 4、2026-12-29): 文書は読み直される(新しい iframe に書き、古いものを外す)。**位置は IDE が戻す**。
    新しいページの位置が 0 なら、前のページの位置まで動かす。開いた節、コメント欄の文とカーソル、欄のフォーカスは戻らない。
    ページの中で戻す必要がある。別のカードの中身に入れ替えても位置は引き継がれるので、1 つのタブにするカード 5 では、
    カードが替わったときに先頭へ動かす必要がある
- `acquireVsCodeApi().getState()` は、同じパネルで `html` を入れ替えたあとも前の `setState` の値を返す
  - 分かったこと(カード 4、2026-12-29): 正しい。`setState` は IDE の側に値を渡し、`html` を入れ替えるときに、その値が新しいページの
    初めの値になる。別のカードの中身に入れ替えても残るので、カードの番号を一緒に残して見分ける
  - 2 つとも、この Mac の VS Code 1.146.0 と Kiro 1.4.86 に入っているコード(`webview/browser/pre/index.html` と
    `workbench.desktop.main.js`)を読んで確かめた。`media/decide.js` は、同じ入れ替え方をまねたページを本物の Chrome で動かし、
    文、カーソル、位置、開いた節、フォーカスが戻ることを確かめた。本物の VS Code 1.146.0 の中でも、位置、開いた節、コメント欄の文とフォーカスが戻った(カード 9)
- TreeView の行に `command` を付けると、クリックと Enter でそのコマンドが動く。子のある行でも動く
  - 分かったこと(カード 9、2026-12-29): 正しい。VS Code 1.146.0 で、行のクリックと Enter のどちらでも判断の画面が開く
    (DevTools から送ったクリックとキー)。子のある行に `command` は付けていないので、そこは確かめていない
- Webview の中の 1 文字のキー(`a`、`s` など)は、VS Code にも Kiro にも先に取られず、ページの `keydown` に届く
  - 分かったこと(カード 9、2026-12-29): VS Code 1.146.0 では正しい(`a` `s` `m` `e` `n` `x` `d` `r` `j` `?`)。行を押したあと、ページを押さずに届く。
    Kiro では未確認
  - ただし、VS Code の中に出る確かめ(`window.dialogStyle` が `custom`)を 0.4〜0.5 秒出してから「やめる」と、24 回のうち 18 回、
    フォーカスが Webview の外側の枠で止まり、ページに届かなくなった。VS Code は 50 ms 後に「Webview にフォーカスがあるか」を見てから中へ渡すが、
    Webview がそれを知らせるのは 250 ms ごとのため。答えたあとの知らせで、ページが `window.focus()` を呼ぶようにして直した(`status` の `focus`)
- Webview の `textarea` は Chromium のものなので、日本語の IME がそのまま使える。変換中の Enter は `isComposing` で分かる
  - 分かったこと(カード 9、2026-12-29): 変換中の状態を DevTools(`Input.imeSetComposition`)で作ると、Enter の `isComposing` は true で、
    何も送られない。変換中に描き直されても、打った文字とフォーカスは残る。本物の IME では未確認
- `gh issue view` と `gh pr view` は GraphQL で、1 回 1 ポイントくらい
- `markdown.api.render` の 1 回は数 ms。初めの 1 回だけ Markdown の拡張の起動を待つ

### 不明

- 判断の画面(Webview)が、本物の Kiro で正しく動くか。未確認(持ち主が kiro-ide.md の「Kiro で確かめる手順」で確かめる)。
  VS Code 1.146.0 では、中身、キー、確かめ、次のカードまで動いた(カード 9、2026-12-29。kiro-ide.md の「実機で確かめたこと」)
- macOS が出す確かめ(`window.dialogStyle` のはじめの値 `native`)で、Enter が「はい」になるか、答えたあとにキーが効くか。未確認。
  外から見えないので、`check.mjs` はウィンドウの中に出る確かめ(`custom`)で動かしている
- 持ち主が「遅い」と感じた場面がどれか。上の測定からは、判断の画面を開くとき(約 4 秒)、操作のあと(約 6 秒、推測)、
  ボードの反映(最大 60 秒)の 3 つが候補

## 機能の差

「案のあと」は、このメモのカードを全部入れたあとです。

| 機能 | task-gpui | 拡張(今) | 案のあと |
|---|---|---|---|
| ボードの反映 | 1 秒ごとにファイルの更新時刻を見て描き直す | 60 秒ごとに `task list` | ファイルが変わってから 3 秒以内(カード 3) |
| 判断の画面を開く速さ | カードの欄はすぐ。コメントは控えを先に、GitHub は裏で | 毎回 `task show` を約 4 秒待つ | 控えを先に描く、先読み(カード 4)。`task show` は 1.5 秒以内(カード 1) |
| 判断の画面を開けるカード | In review、Blocked、wait for merge、Backlog(承認)、ほか(メモ) | In review、Blocked、wait for merge | task-gpui と同じ(カード 5) |
| 開き方 | Enter、クリック | 行の小さなアイコン、右クリック、コマンドパレット | 行を押す、Enter も(カード 5) |
| 見出し | Status、`N more to decide`、判定、PR のリンク | Status、repo、待ち先、読んだ時刻、判定、Issue と PR のリンク | `N more to decide` を足す(カード 5) |
| PR の大きさと変えたファイル | `3 files, +120 −40`、畳んだファイルの一覧 | なし | あり(カード 2、7) |
| Blocked、Summary、How to check、Please review のチェック | あり | あり | 同じ |
| 畳んだ Details、Learning route、コメント | あり | あり(Automated review も) | 同じ |
| チェックの保存 | `state/task-gpui/checks.json` | Kiro の globalState | 今のまま |
| 承認、差し戻し、メモ | あり | あり | 同じ |
| Backlog の承認(Ready) | 判断の画面で Goal を読んでから | 行の「始める」だけ | 判断の画面でも(カード 5) |
| どのカードにもメモ | あり | なし | あり(カード 5) |
| もう一度、完了にする、取り消す | なし | あり | 今のまま(拡張だけ) |
| 済んだら次のカードへ | あり(8 秒の緑の行) | なし(同じカードを読み直す) | あり(カード 5) |
| キー操作 | 全部の操作、`?` で一覧 | なし(マウスと Tab だけ) | 判断の画面に task-gpui のキー(カード 6) |
| 確かめ | 画面の中で y / Enter、Esc | VS Code のモーダル | 今のまま(決まったこと 2) |
| 出来事(EVENTS) | 最新 50、`f` でカードだけ | なし | 出来事のビュー(カード 8) |
| Issue を読む | `i`(どの列でも) | Goal のタブ(`board-cache.json`) | 今のまま。判断の画面の `i` で開く |
| ログ | `l`(全部を読む) | ログのタブ(新しい行を追う、止める) | 今のまま(拡張が上) |
| 手元の変更(git) | なし | 変更のタブ | 今のまま(拡張だけ) |
| 選んだカードの詳細 | 右の欄(agent、base、worktree、PR、開始、待ち先) | 行のツールチップ | 今のまま(差は残す) |
| 船、実績、ステータスバー、件数のバッジ、見張りの停止の警告 | なし | あり | 今のまま(拡張だけ) |

大きい差は 5 つです。

1. ボードの反映が最大 60 秒遅れる(task-gpui は 1 秒)
2. 判断の画面を開くたびに約 4 秒待つ(task-gpui は控えをすぐ出す)
3. キーで操作できない
4. 済んでも次のカードへ進まない。残りの数も出ない
5. PR の大きさと変えたファイルがない。Backlog の承認とどのカードへのメモも、判断の画面からはできない

## 遅さの原因

### 今の流れ(判断の画面を開いて承認する)

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant E as 拡張(decide.ts)
    participant T as task(子プロセス)
    participant G as GitHub
    You->>E: 行のアイコン「判断する」
    E->>T: task show 492 --json
    T->>G: PROJECT_QUERY
    T->>G: カードの読み(Done も含む)
    T->>G: gh issue view
    T-->>E: JSON(測って 3.65〜4.00 秒)
    E->>E: markdown.api.render を 1 つずつ
    E-->>You: 画面(それまでは「読んでいます...」)
    You->>E: 承認、モーダルで「承認する」
    E->>T: task merge 492
    E->>T: task list --max-age 0(推測 約 1.9 秒)
    E->>T: task show 492 --json(約 3.8 秒)
    E-->>You: 同じカードを描き直す(html を入れ替える)
```

### 原因(確かめたもの)

| 原因 | 効き方 | 確かめ方 |
|---|---|---|
| `task show` が Done を含む全部のカードと Project を GitHub から読む | 1 回 3.65〜4.00 秒のうち 2.73 秒 | cProfile、コード |
| 判断の画面が前の中身を持たず、毎回 `task show` を待つ | 開くたびに約 4 秒の空の画面 | `decide.ts` の `load` |
| ボードは 60 秒ごとにしか読まない | task-hub がカードを動かしても、最大 60 秒出ない | `EVERY_MS` |
| 操作のあと、`--max-age 0` と `task show` を順に待つ | 約 6 秒(推測。上の内訳) | `actNow` |
| `--max-age 0` が `board-meta.json` を消す | その次の `task` も Project を読み直す(GraphQL 1 回、約 0.9 秒) | `cmd_list`、`forget_board` |

`task list` そのもの(キャッシュがあれば 0.13 秒)と、拡張の中の処理(8〜11 ms)は原因ではありません。

### task-gpui と task-rs の速さの出し方

- ボードは手元の `board-cache.json` だけを読み、GitHub を待たない。`task watch` が 1 分ごとにキャッシュを新しくする
- ファイルの更新時刻を 1 秒ごとに見て、変わったときだけ読む(`signature`)。読むのは別スレッド
- 判断の画面は、手元にあるものを先に描き、GitHub は裏で読む(コメントの控え、PR の大きさ)
- 操作のあとは、次のカードを手元のボードからすぐ出す

拡張でも同じ考えを使えます。ただし、カードの解き方を拡張に写さず、`task` を呼ぶままにします(下の案 A)。

## 使い心地の問題

上から重い順です。

1. **行を押しても何も開かない。** 判断するには、行にマウスを乗せて、右端の小さなアイコンを押す。キーでは開けない
2. **開くたびに約 4 秒、「読んでいます...」の 1 行だけになる。** 前に読んだカードでも同じ
3. **操作のあと、約 6 秒(推測)待ってから同じカードが描き直される。** html の入れ替えで、読んでいた位置が戻る(推測)。
   次のカードへは、サイドバーに戻って自分で探す。残りの数も出ない
4. **キーで操作できない。** チェック、畳む、承認、差し戻しはどれもマウス
5. **Backlog を承認するとき、Goal を読む画面がない。** 行の「始める」はモーダルで確かめるだけ。Ready と In progress の
   カードにはメモを書く入口がない
6. **本物の IDE で判断の画面を動かした記録がない。** kiro-ide.md の「実機で確かめたこと」のとおり
7. **行のアイコンが多い。** Blocked の行には、判断する、Goal、変更、ログ、取り消すの 5 つが並ぶ。取り消すは判断するの近くにある
   (モーダルが守るので、押し間違えても動かない)

Kiro と VS Code の違いで分かっていることです。

- Kiro 1.2.56(VS Code API 1.131.0)は、ログインしていない新しいプロファイルでタブを出さない。拡張の確かめ(`check.mjs`)は、
  Kiro ではタブを出すところを確かめられていない
- かんたんセットアップと `task update` が拡張を入れるのは Kiro(と、すでに入っている VS Code)だけ。この Mac の VS Code には入っていない
- キーの取り合い(Kiro が 1 文字のキーを使うか)は未確認。VS Code 1.146.0 では取られなかった(カード 9)。Kiro は、持ち主が
  kiro-ide.md の「Kiro で確かめる手順」で確かめる

## 作りの案

| | A: 今の作りに足す(TreeView と判断の Webview) | B: 1 枚の Webview に作り直す | C: 拡張が手元のファイルと gh を直接読む |
|---|---|---|---|
| 中身 | ファイルを見て `task list` を呼ぶ。判断の画面に控えと先読み、キー、次のカード。`task show` を速くする | task-gpui の画面(ボード、詳細、出来事、判断)を 1 枚の Webview に写す | task-gpui と同じく `board-cache.json` を自分で解き、コメントと PR は `gh` で読む |
| 速さ | ボード 3 秒以内、判断の画面は控えなら 0.3 秒以内、新しい中身は 1.5 秒以内 | A と同じ(読み方は A と同じにする必要がある) | いちばん速い(`task` の起動 0.1 秒もない) |
| 決定事項 42 | 守る | 守る | 破る(拡張に `gh` を持たせない、を変える) |
| 写すロジック | なし(列の決まり、カードの解き方は `bin/task` に残る) | なし | カードの解き方、Issue のリポジトリの決め方、コメントの印を拡張にも写す |
| 作る量 | 中。今のテスト 88 件を活かせる | 大。TreeView、ステータスバーとの連携、テストを作り直す | 中。ただし `bin/task` と 2 か所で直し続ける |
| IDE とのなじみ | 行、テーマ、コマンドパレット、右クリックは IDE のもの | サイドバーの Webview はフォーカスとキーの扱いが弱い(推測) | A と同じ |

### おすすめ: A

- 遅さの原因は、`task` を呼ぶことではなく、何を待つか(`task show` の Done の読み、60 秒の間隔、操作のあとの 2 回の待ち)です。
  A で全部取れます
- 決定事項 42 を変えずに済みます。列の決まりやコメントの印を拡張に写すと、`bin/task` と食い違ったときに直す所が 2 つになります
- 今の TreeView と 88 件のテストを活かせます。B は作り直す量のわりに、速さは A と変わりません

## 変わる部品(HLD)

| 部品 | 役割 | 書いてよいもの |
|---|---|---|
| `bin/task_hub.py`(変更) | `task show` は、開いているカードを `board-cache.json` から読む(90 秒以内で、ボードの変更より後のとき)。なければ今と同じく GitHub から。`--files` で PR の大きさと変えたファイルも出す | 今と同じ(`task show` は読むだけ。`board-cache.json` を書くのは今と同じ `fetch_items`) |
| Kiro の拡張(変更) | ボードを手元のファイルの変化で読み直す。判断の画面は控えを先に描き、1 つのタブで次のカードへ進む。キー操作。出来事のビュー | 今と同じ(何も書かない。チェックは globalState。控えはメモリだけ) |

```mermaid
flowchart LR
    subgraph ide["Kiro / VS Code"]
        tree["ボード(変更)<br/>行を押すと判断の画面"]
        watcher["ファイルの見張り(新規)<br/>extension.ts、1 秒ごとの stat"]
        decide["判断の画面(変更)<br/>1 つのタブ、控え、先読み、次のカード"]
        keys["キー(新規)<br/>media/decide.js、page.ts の表"]
        events["出来事のビュー(新規)<br/>src/events.ts"]
    end
    state[("board-cache.json、board-cache.stale、<br/>events.jsonl、runs/")]
    list["task list(既存)"]
    show["task show --json --files(変更)"]
    acts["task merge / start / send-back /<br/>comment / done(既存)"]
    gh[("GitHub")]

    watcher -- "更新時刻" --> state
    watcher -- "変わったら" --> list
    list --> tree
    tree --> decide
    decide --> keys
    decide -- "開く、先読み" --> show
    decide -- "人が確かめたとき" --> acts
    show -- "開いているカードはキャッシュ" --> state
    show -- "gh issue view、gh pr view" --> gh
    events -- "読む" --> state
```

## 流れ(LLD)

### ボードの読み直し

```mermaid
sequenceDiagram
    autonumber
    participant W as task watch / task _run
    participant F as 手元のファイル
    participant E as 拡張(extension.ts)
    participant T as task list
    W->>F: board-cache.json、board-cache.stale、events.jsonl、runs/ を書く
    loop 1 秒ごと(WATCH_MS)
        E->>F: 4 つの更新時刻(stat だけ)
    end
    E->>T: 変わったら task list(実行中なら終わってからもう 1 回だけ)
    T->>F: キャッシュが新しければ読むだけ
    T-->>E: 出力
    E->>E: toBoard、detailsOf、tree
    Note over E: 60 秒ごとの task list も残す(見張りの停止の行は時間で変わるため)
```

- 見るのは `board-cache.json`、`board-cache.stale`、`events.jsonl`、`runs/`(フォルダの更新時刻)の 4 つ。`fs.watchFile` か
  `fs.stat` を 1 秒ごと。task-gpui の `signature` と同じ考え
- `board-cache.stale` が変わったとき、`task list` は GitHub から読む(`cached_items` がキャッシュを使わない)。これが
  「task-hub がカードを動かしてから 3 秒以内」のもとになる
- 操作のあとの `refresh(true)`(`--max-age 0`)はやめる。`task merge` などが `board-cache.stale` に印を付けるので、
  見張りが拾って `task list` を呼ぶ。更新ボタンは今のまま `--max-age 0`
- 同時に動かす `task list` は 1 つ(今の `running`)。動いている間に変わったら、終わったあと 1 回だけ読み直す

### 判断の画面を開く

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant E as 拡張(decide.ts)
    participant C as 控え(メモリ)
    participant T as task show --json --files
    You->>E: 行を押す / Enter
    E->>C: 前に読んだ中身
    alt 控えがある
        E-->>You: すぐ描く(「21:04 に読んだもの · 読み直しています」)
    else ない
        E-->>You: ボードのカードの欄と「読んでいます」
    end
    E->>T: task show 492 --json --files
    T-->>E: JSON(目標 1.5 秒以内)
    E->>C: 置き換える
    E-->>You: 描き直す(読んでいた位置とコメント欄を保つ)
```

- 控えはカードごとの `task show --json` の出力。メモリだけに持つ(手元のファイルを増やさない。窓ごとの拡張のホストが
  同じファイルを書かないため)
- 先読み: ボードを読んだとき、判断を待つカード(`decidable`)が増えた、または Status が変わったら、そのカードを 1 枚ずつ読む。
  同時に 1 つ。操作は動かさない
- 読み直しが失敗したら、控えを消さずに、上に理由の 1 行を出す
- 描き直しは、`media/decide.js` が `setState` に残したスクロールの位置、開いた節、コメント欄の文とカーソルを戻す
  (同じカードのときだけ)

### 判断の画面の状態

```mermaid
stateDiagram-v2
    [*] --> 控え: 控えがある
    [*] --> 読み中: 控えがない
    控え --> 最新: task show が答えた
    読み中 --> 最新: task show が答えた
    控え --> 控え: 失敗(理由の 1 行)
    最新 --> 確かめ: a、s(モーダル)
    最新 --> 動いている: m(メモ)
    確かめ --> 最新: やめる
    確かめ --> 動いている: はい
    動いている --> 次のカード: 成功(判断を待つカードがほかにある)
    動いている --> ボード: 成功(ほかにない)
    動いている --> 最新: 失敗(出力を出し、文を残す)
    動いている --> 最新: 判断しないカードへのメモ(とどまる)
    次のカード --> 控え
```

- 判断の画面は 1 つのタブ(決まったこと 1)。行を押すと、そのタブの中身がそのカードに替わる。書きかけの文はカードごとに
  メモリに残す
- 次のカード: ボードの並び(要対応は待ち時間の長い順)で、今のカードの次の判断を待つカード。最後のあとは先頭へ。
  task-gpui の `next_to_decide` と同じ決め方。上に「✓ #492 承認: 済み」を 8 秒出す
- ほかにないときは、タブを閉じてボードを出し、同じ 1 行を通知で出す
- Backlog: 本文(Goal)を先頭に、ボタンは「承認(Ready)」(`task start <id>`、モーダルで確かめる)とメモ
- Ready、In progress: 本文とコメントを開いて出し、ボタンはメモだけ。メモのあとはとどまり、読み直す

### キー

task-gpui のキーに合わせます。コメント欄の外でだけ効き、修飾キーつきと IME の変換中(`isComposing`)は無視します。

| キー | すること |
|---|---|
| `a` | 承認(Backlog は承認(Ready))。モーダルで確かめる |
| `s` | 差し戻し。モーダルで確かめる |
| `m` | メモ(決まったこと 3) |
| `e` | コメント欄へ。Esc で出る(文は残る) |
| `n`、`N` | 次、前のチェックの項目 |
| `x` | その項目のチェック |
| `d`、`L`、`c`、`f` | Details、Learning route、コメント、変えたファイルを開く、畳む |
| `i`、`l` | Goal のタブ、ログのタブ |
| `b` | PR(なければ Issue)をブラウザで |
| `r` | 読み直す |
| `j`、`k`、space、`g`、`G` | スクロール |
| `?` | キーの一覧(Esc で閉じる。開いている間はほかのキーが効かない) |

- キーの表は `page.ts` に 1 つだけ置き、ページに JSON で埋める。`decide.js` はその表を引くだけ。一覧(`?`)と下の 1 行も同じ表から作る
  (task-gpui の `keys.rs` の `rows` と同じ考え)
- ボードの行は、TreeView の Enter で行の `command` が動く(VS Code 1.146.0 で確かめた。Kiro では未確認)。ボードに 1 文字のキーは足さない

## データ

手元のファイルは増えも変わりもしません。拡張は今も何も書きません。

| もの | 書く者 | 読む者 | 形式 |
|---|---|---|---|
| `task show <id> --json` の出力(変更) | `bin/task_hub.py` の `show_json` | 拡張 | 今の `{task, body, report, reported, comments}`。`--files` のときだけ `pr_files` を足す |
| `pr_files`(新規の欄) | 同上 | 拡張 | `{"pr": "<URL>", "additions": 120, "deletions": 40, "changed": 3, "files": [{"path", "additions", "deletions"}], "truncated": false, "error": ""}`。PR がなければ欄がない。読めなければ `error` に理由(終了コードは 0) |
| 判断の画面の控え(新規) | 拡張(メモリ) | 拡張 | カードごとの `task show --json` の出力と、読んだ時刻。窓を閉じると消える |
| チェック(`taskHub.ticks`) | 拡張(globalState) | 拡張 | 今のまま |
| `board-cache.json`、`board-cache.stale`、`events.jsonl`、`runs/` | 今と同じ(`task`) | 拡張は更新時刻を見る。`events.jsonl` は出来事のビューも読む | 今のまま |

GitHub に増える欄や設定はありません。

## 外部の呼び出しと費用

| 呼び出し | いつ | 今 | 案のあと |
|---|---|---|---|
| `task show <id> --json` | 判断の画面を開く、読み直す、先読み | GraphQL 3 回(Project、Done を含むカード)と `gh issue view` で約 4 ポイント(推測) | 開いているカードで、キャッシュが新しければ `gh issue view` 1 回(約 1 ポイント)。`--files` で `gh pr view` 1 回を足す(約 1 ポイント)。2 つは同時に読む |
| 操作のあとの読み直し | 承認、差し戻しなどが済んだあと | `task list --max-age 0`(Project と開いているカード、約 2 ポイント)と `task show`(約 4 ポイント) | 次のカードは控えから。`board-cache.stale` で見張りが呼ぶ `task list` が開いているカードを 1 回(約 1 ポイント) |
| `task list` | 60 秒ごと | `task watch` が動いていれば、ほとんどキャッシュ(0) | 60 秒ごとに加えて、ファイルが変わったとき。キャッシュが新しければ 0。ボードの変更(`board-cache.stale`)のあとは 1 回(約 1 ポイント) |
| 先読み | 判断を待つカードが増えた、Status が変わった | なし | 1 枚につき約 2 ポイント |

- 拡張の 1 時間の費用の見積もり(推測): ボードの変更が 1 時間に 20 回、判断の画面と先読みが 10 枚なら、約 20 + 20 = 40 ポイント。
  今(判断の画面を 10 回開いて 5 回操作)は約 40 + 30 = 70 ポイント
- `task watch` の 1 時間の費用は変わりません(約 60 ポイント)。GraphQL の上限は 1 時間 5000 ポイントです
- REST の呼び出しは増えません

## 失敗したとき

| 失敗 | どうなる |
|---|---|
| ファイルの更新時刻を読めない(フォルダがまだない) | 変化なしとして扱う。60 秒ごとの `task list` は続く |
| `task list` が失敗する | 今と同じく「読めませんでした」。見張りは止めない |
| `task show` の読み直しが失敗する | 控えを残し、理由の 1 行を出す。控えがなければ今と同じ「読めませんでした」と「読み直す」 |
| 先読みが失敗する | 何も出さない。開いたときにもう一度読む |
| `gh pr view` が失敗する(`--files`) | `task show` は成功のまま。`pr_files.error` を画面の 1 行に出し、ほかは描く |
| 古い `bin/task` が `--files` を知らない(終了コード 2、`unknown flag --files`) | `--files` なしで読み直し、PR の大きさの行を出さない(`--max-age` と同じやり方) |
| 次のカードの控えがない | 「読んでいます」のあと描く。操作の結果の 1 行は先に出す |
| 操作の途中でタブの中身が替わる、タブを閉じる | 操作は最後まで動き、結果を通知で出す(今と同じ) |
| `globalState` に書けない | チェックが残らないだけ(今と同じ) |

同じファイルを 2 者が書くことはありません。拡張は何も書かず、控えはメモリだけです。

## 互換性

- 新しい拡張と古い `bin/task`: `task show` は遅いまま(約 4 秒)だが、控えと先読みで見た目は速い。`--files` は上のとおり読み直す
- 古い拡張と新しい `bin/task`: `task show --json` の形は同じ(`--files` を付けなければ `pr_files` は出ない)。速くなるだけ
- `task show` の Status は、最大 90 秒前のボードのことがある(人が GitHub の画面でカードを動かしたとき)。task-hub が動かしたあとは
  `board-cache.stale` でキャッシュを使わない。操作そのものは `task merge` などが列を確かめるので、古い Status で間違った操作は動かない
- task-rs と task-gpui: 手元のファイルの形式を変えないので、影響しない
- Windows: `fs.stat` と `fs.watchFile` は Windows でも動く。`task.cmd` を `cmd.exe` で動かすのは今と同じ。引数に `--files` が増えるだけ
- Kiro 1.2.56(VS Code API 1.131.0): 使う API(`TreeItem.command`、`WebviewPanel`、`setState`)は 1.90 からある。`engines` は変えない
- 信頼していないワークスペース: 今と同じ(判断の画面は出す、git は動かさない)

## 確かめ方

### 再現テスト(先に書いて、今のコードで落ちることを確かめる)

`kiro/board-extension/test/extension.test.ts`(偽物の `vscode` と偽物の `task`):

- ボード: 一時的な HOME の `board-cache.json` の更新時刻を変えると、見張りの間隔(テストでは 20 ms)の 3 回以内に `task list` が
  呼ばれる。何も変えなければ呼ばれない。動いている間の変化は、あと 1 回にまとまる
- 操作のあと: `task list --max-age 0` を呼ばない。更新ボタンは今のまま `--max-age 0`
- 判断の画面: 2 回目に開くと、偽物の `task show` が答える前に、ページにレポートの Summary と「読み直しています」がある
- 判断の画面: 読み直しが失敗しても、控えの中身が残り、理由の 1 行が出る
- 先読み: 判断を待つカードが 1 枚増えると、そのカードの `task show` が 1 回だけ呼ばれる。同時に 2 つ動かない
- 次のカード: A を承認して成功すると、同じタブの題が B の `#B 判断` になり、`✓ #A 承認: 済み` が出る。ほかにないとタブが閉じる。
  失敗すると A のまま
- Backlog の行を押すと、Goal と「承認(Ready)」が出て、確かめのあと `task start <id>` が動く。Ready の行はメモだけ
- キー: ページに埋めたキーの表の全部の操作が `decide.js` の知らせ(`act`、`tick`、`fold`、`command`)に対応する。`?` の一覧と
  下の 1 行が同じ表から作られる
- PR の大きさ: `pr_files` があると `3 files, +120 −40` と畳んだ一覧が出る。古い `task`(`unknown flag --files`)では `--files` なしで
  読み直し、行を出さない。`error` は 1 行
- 出来事のビュー: 最新 50 が新しい順。カードで絞ると、そのカードのものだけ(50 より古くても)

`tests/test_task.py`(偽物の `gh`):

- `board-cache.json` が新しく、カードが開いているとき、`task show <id> --json` の `gh` の呼び出しは `issue view` 1 回だけ
  (Project とカードの GraphQL がない)。出力は今の作り(全部を読む)と同じ
- カードがキャッシュにない(Done)、またはキャッシュが `board-cache.stale` より古いときは、今と同じく GitHub から読む
- `--files`: `gh pr view` の結果が `pr_files` に入る。PR がなければ欄がない。`gh pr view` が失敗しても終了コードは 0 で、`error` が入る。
  `issue view` と `pr view` は同時に動く(偽物の `gh` が始まりと終わりの時刻を書き、2 つ目の始まりが 1 つ目の終わりより前)

### 速さの目標

| もの | 今 | 目標 | 確かめ方 |
|---|---|---|---|
| ボードの反映(手元のファイルが変わってから) | 最大 60 秒 | 3 秒以内 | 上のテスト(間隔を短くして回数で)。本物はカード 9 で手で |
| 判断の画面の中身(控えのあるカード) | 3.65〜4.00 秒 | 0.3 秒以内 | 上のテスト(偽物が答える前)。本物はカード 9 |
| `task show <開いているカード> --json`(本物のボード) | 3.65〜4.00 秒 | 1.5 秒以内 | カード 1 の PR で `time` を 3 回 |
| 操作が済んでから次のカードが出るまで | 約 6 秒(推測)、次へ進まない | 0.3 秒以内(控えがあるとき) | 上のテスト。本物はカード 9 |
| 拡張の中の処理(ボード) | 8〜11 ms | 50 ms 以内のまま | カード 9 で本物のファイルで |

#### 実測: `task show`(カード 1、2026-12-29)

この Mac の本物のボードで、カード 1 のブランチの `bin/task show <番号> --json` を `/usr/bin/time -p` で測りました。
どの回もキャッシュは 40〜46 秒前のもので、最後のボードの変更より後でした。

| 測ったもの | 時間(real) | 目標(1.5 秒以内) |
|---|---|---|
| #494(In progress、出力 4.6 KB) | 0.87、0.98、0.96 秒 | 3 回とも以内 |
| #320(Blocked、出力 22 KB) | 1.13、1.60、0.95 秒 | 1 回が 0.10 秒超えた |
| 比較: 直す前の `~/.local/bin/task show 494 --json` | 3.27、2.98、3.11 秒 | - |

内訳は、`gh` を時間を書くだけのスクリプトで包み、あとから 10 回(#320 を 8 回、#494 を 2 回)測りました。

- `gh issue view` が 0.76〜1.39 秒で、ほとんどを占めます。残り(Python の起動と手元の読み)は、2 回目からは 0.07〜0.10 秒です
- 10 回のうち 9 回は 0.85〜1.48 秒でした。最初の 1 回は 2.51 秒で、`gh issue view` が 1.39 秒、残りが 1.12 秒です。残りが長い
  理由は確かめていません(作ったばかりの包みのスクリプトの初回の起動と推測)
- 1.60 秒の回の内訳は取れていません。GitHub の返事の遅れと推測します。GitHub に聞くのは Issue の 1 回だけなので、
  `gh issue view` が 1.4 秒を超えると目標も超えます
- キャッシュが古いとき(同じ処理を、使える秒数をほぼ 0 にして 3 回)は 1.74、1.98、1.91 秒です。開いているカードの読み
  (0.81〜1.10 秒)が足されます

#### 実測: 本物の VS Code(カード 9、2026-12-29)

この Mac の VS Code 1.146.0 で、`node test/host/check.mjs <VS Code の CLI>` の 2 つ目の部分(`decide.mjs`)が測りました。使い捨ての
プロファイルと、偽物の `task` です(`task show` は答えるまで 1.2 秒かけ、`task list` はすぐ答える)。
時間は、画面の HTML に中身が入ったのを外から見つけるまでです。画面に描かれるまでの時間ではありません。

| もの | 目標 | 実測 | 結果 |
|---|---|---|---|
| ボードの反映(`board-cache.json` が変わってから行が替わるまで) | 3 秒以内 | 0.57〜0.72 秒 | 以内。`task list` がすぐ答えるときの数字(下) |
| 控えのある判断の画面、2 枚目から(同じタブ) | 0.3 秒以内 | 25〜51 ms | 以内 |
| 控えのある判断の画面、1 枚目(タブを作る) | 0.3 秒以内 | 10 回のうち 8 回が 317〜352 ms、2 回が 500 ms と 511 ms | **超える。** `task show` の答えは待っていない。内訳は測っていない(Webview を初めて作る時間が主と推測) |
| 操作のあと次のカードが出るまで(`task merge` が終わってから) | 0.3 秒以内 | 37〜43 ms | 以内 |
| `task show <開いているカード> --json --files`(本物のボード) | 1.5 秒以内 | #320 が 1.16、0.97、0.88 秒、#502 が 0.94、1.08、0.86 秒 | 以内 |
| `task show 320 --json`(本物のボード) | 1.5 秒以内 | 1.04、1.12、1.02 秒 | 以内 |
| 拡張の中の処理(ボード) | 50 ms 以内 | 1 回目 11.1〜11.8 ms、2 回目から 7.6〜8.9 ms | 以内 |

- 同じ日に、docs のテストと同時にもう 1 度動かした回は、1 枚目が 430 ms、2 枚目からが 28〜141 ms、次のカードが 19 と 51 ms、
  ボードの反映が 0.68〜0.71 秒でした。表の範囲から外れた数字はありますが、目標との関係は表と同じです
- `task show` は、このカードのブランチの `bin/task` を `/usr/bin/time -p` で測りました。キャッシュは 53〜62 秒前のものです
- 本物の `task list` は、キャッシュが使えるとき 0.10、0.11 秒、GitHub から読むとき 0.82、1.00 秒でした。ボードの反映に足すと、
  本物では約 0.7〜1.7 秒の見込みです(計算。本物のボードを動かして通しでは測っていない)
- 拡張の中の処理は、`toBoard`、`detailsOf`、`tree` を Node で読み込み、本物の `events.jsonl`(1.7 MB)、`metrics.jsonl`(568 KB)、
  `task list` の出力(カード 6 枚)を渡して、5 回ずつ 3 度測りました。スクリプトはリポジトリに入れていません
- 本物の `task merge`、`task send-back` そのものの時間は未確認です(本物のボードを変えるため)
- Kiro での速さは未確認です(ログインしていない Kiro はタブを出さないため)

CI の macOS の runner は遅れることがあるので、テストは時間ではなく、呼ばれた回数と順で確かめます。

### 守る約束(lld.md の 9 章に足す。今の最後は 42 なので 43 から)

(実装での番号: 43 は 46、44 は 47、45 は 45。1 つのタブと次のカードは、カード 5 で 48 として、キーはカード 6 で 49、PR の大きさはカード 7 で 50、出来事のビューはカード 8 で 51 として足した)

43. Kiro の拡張は、`board-cache.json`、`board-cache.stale`、`events.jsonl`、`runs/` の更新時刻が変わると `task list` で読み直す。
    GitHub を読むかは `task` が決め、拡張が `--max-age 0` を付けるのは更新ボタンだけ
44. 判断の画面は、前に読んだ中身を先に出し、読み直しが失敗しても消さない。控えはメモリだけで、手元のファイルを書かない
45. 読むだけの `task show` は、開いているカードを 90 秒以内でボードの変更より後の `board-cache.json` から読み、そのとき GitHub に
    聞くのは Issue(と `--files` の PR)だけ。カードがなければ今と同じく全部を読む

27 の「Kiro の拡張が動かす `task`」に `show <id> --json --files` を足します。

### 手で確かめること(カード 9 と、各カードの PR)

- 本物の VS Code(この Mac)で `check.mjs`: 判断の画面が開く、行を押すと開く、キーで承認のモーダルが出る、次のカードへ進む
- ログインした Kiro で同じこと(Kiro はログインしていないとタブを出さないので、人が 5 分)
- 判断の画面のコメント欄で日本語を入力する(IME の変換中の Enter で送られない)
- 本物のボードで `time task show <開いているカード> --json` を 3 回

## タスクの分け方

拡張のカードは、ほとんどが `decide.ts`、`page.ts`、`test/extension.test.ts`、`docs/kiro-ide.md` を触るので 1 列に並べます。
`bin/task_hub.py` のカード(1、2)は拡張と別のファイルなので、拡張の列と同時に進められます。拡張のカードは docs だけの PR に
ならず、全部のテストが動きます。

```mermaid
flowchart LR
    t1["1 task show を手元のボードから"] --> t2["2 task show --files"]
    t3["3 ファイルを見てボードを描き直す"] --> t4["4 判断の画面を先に描く"]
    t4 --> t5["5 1 つのタブ、次のカード、Backlog、メモ"]
    t5 --> t6["6 キー操作"]
    t6 --> t7["7 PR の大きさと変えたファイル"]
    t2 --> t7
    t7 --> t8["8 出来事のビュー"]
    t8 --> t9["9 本物の IDE で確かめる"]
```

1. **`task show` を手元のボードから読む**(`--blocked-by` なし。`bin/task_hub.py` の `cmd_show`、`get`、`issue`、`tests/test_task.py`、lld.md、kiro-ide.md、design.md)
   - 読むだけの `task show` は、まず `tasks(max_age=LIST_MAX_AGE)`(開いているカード、`shared_items`)から探し、なければ今の
     `tasks(include_done=True)`。`issue()` は Issue のリポジトリを `board_config()` から取り、Project を読まない
   - 受け入れ条件: `tests/test_task.py` の `task show` の 2 項目(上)が通る。本物のボードで `time task show <開いているカード> --json`
     が 3 回とも 1.5 秒以内(PR の本文に数字)。lld.md 7 章の `task show` の行、9 章の 45。kiro-ide.md と design.md 42 の
     「Issue を 1 回読む」を実物に合わせる
2. **`task show --json --files`**(`--blocked-by 1`。`bin/task_hub.py` の `show_json`、`COMMANDS`、`tests/test_task.py`、lld.md)
   - `gh pr view <PR> --json files,additions,deletions,changedFiles` を `gh issue view` と同時に読み、`pr_files` に入れる。
     PR はカードの `pr`、なければレポートの最後の `PR:` の行。`gh` は 100 ファイルまでなので、そのときは `truncated`
   - 受け入れ条件: `tests/test_task.py` の `--files` の項目が通る。`--files` なしの出力は変わらない。`task help --all` に出る。
     lld.md 3 章と 7 章の行
3. **ファイルを見てボードを描き直す**(`--blocked-by` なし。`src/extension.ts`、`src/decide.ts` の `actNow` の読み直し、テスト、kiro-ide.md、lld.md)
   - 上の「ボードの読み直し」。60 秒ごとの `task list` は残す。操作のあとは `--max-age 0` を付けない
   - 受け入れ条件: 再現テストの「ボード」と「操作のあと」が通る。今のテストが通る。lld.md 7 章の `task list`(Kiro の拡張)の行と 9 章の 43
4. **判断の画面を先に描く**(`--blocked-by 3`。`decide.ts`、`page.ts`、`media/decide.js`、テスト、kiro-ide.md、lld.md)
   - 控え、先読み、「読み直しています」の 1 行、失敗のとき控えを残す、`setState` で位置とコメント欄を保つ
   - 受け入れ条件: 再現テストの「判断の画面」2 つと「先読み」が通る。lld.md 5 章の判断の画面の表と 9 章の 44
5. **1 つのタブ、次のカード、Backlog の承認、どのカードにもメモ**(`--blocked-by 4`。`decide.ts`、`report.ts`、`page.ts`、`board.ts`、
   `extension.ts`、`package.json`、テスト、kiro-ide.md、lld.md、README の拡張の行があれば 2 つとも)
   - 行を押すと開く(`TreeItem.command`)。`N more to decide`。上の状態の図。次のカードの決め方は task-gpui の `next_to_decide` を写す
     (純粋な関数にして単体のテスト)
   - 受け入れ条件: 再現テストの「次のカード」と「Backlog」が通る。lld.md 9 章の 27 を直す(判断の画面を開ける列)
6. **キー操作**(`--blocked-by 5`。`page.ts`、`media/decide.js`、`media/decide.css`、テスト、kiro-ide.md)
   - 上の「キー」の表。キーの表を `page.ts` に 1 つだけ置く
   - 受け入れ条件: 再現テストの「キー」が通る。`decide.js` は今と同じく HTML を文字列から作らない(今のテスト)
7. **PR の大きさと変えたファイル**(`--blocked-by 2,6`。`decide.ts`、`report.ts` の `parseShow`、`page.ts`、テスト、kiro-ide.md)
   - 見出しの下に `3 files, +120 −40`、畳んだ一覧(`f`)。古い `task` では `--files` なしで読み直す
   - 受け入れ条件: 再現テストの「PR の大きさ」が通る
8. **出来事のビュー**(`--blocked-by 7`。`src/events.ts` 新規、`extension.ts`、`package.json`、テスト、kiro-ide.md、hld.md)
   - ボードの下の TreeView。今も毎分読む `events.jsonl` から最新 50。カードの右クリックと、ビューの上のボタンで絞る、戻す
   - 受け入れ条件: 再現テストの「出来事のビュー」が通る。新しい子プロセスを起動しない(今の「プロセスを起動するのは 2 か所だけ」のテスト)
9. **本物の IDE で確かめる**(`--blocked-by 8`。`test/host/suite.cjs`、`test/host/check.mjs`、kiro-ide.md の「実機で確かめたこと」)
   - `check.mjs` に、判断の画面の中身、行を押すと開く、次のカード、控えから描く時間を足す。VS Code で動かす。Kiro はログインした
     ものを持ち主が手で確かめ、結果を表に入れる
   - 受け入れ条件: VS Code の結果が表に入る。速さの目標の「本物」の数字が PR の本文にある。確かめていないものは「未確認」と書く

## HLD・LLD に入れる変更

- hld.md 3 章: 「mod、Kiro の拡張」の行に、拡張は手元のファイルの変化で `task list` を呼ぶこと、判断の画面は控えを先に描いて
  次のカードへ進むこと、Backlog の承認とどのカードへのメモ
- hld.md 4.4: 図の「mod、Kiro の拡張 1 分ごとに task list」を「Kiro の拡張: ファイルが変わったとき(と 1 分ごと)に task list」に。
  mod は今のまま
- hld.md 9 章「表示」の行: 1 枚のカードは `task show <番号> --json [--files]`
- lld.md 3 章: `task show` の行に、開いているカードはキャッシュから読むことと `--files`
- lld.md 5 章「Kiro の拡張の判断の画面」: 控え、先読み、1 つのタブ、次のカード、キーの表、開ける列。「済んだあと」の行を直す
  (`--max-age 0` をやめる)
- lld.md 7 章: `task list`(Kiro の拡張)の「いつ」にファイルの変化。`task show` の行の GitHub の呼び出し(キャッシュのとき
  `gh issue view` だけ、`--files` で `gh pr view`)。「済んだあと」の読み直し
- lld.md 9 章: 43、44、45。27 に `show <id> --json --files`
- design.md の決定事項 42: 「1 回の Issue の読みから」を実物に合わせ、「判断の画面は控えを先に出し、済んだら次のカードへ進む
  (task-gpui と同じ)。速さは `task` を呼ぶまま、待つものを減らして出す」と理由を足す
- kiro-ide.md 10 章: 「1 分ごとに読み直します」「カードの行を押しても何も開かず」「中身は開いたときと…Issue を 1 回読む」を直す。
  キーの表、次のカード、PR の大きさ、出来事のビューを足す

## ドキュメントとのずれ

- kiro-ide.md は、判断の画面の中身を「`task show <番号> --json` で読みます(Issue を 1 回読む)」と書く。design.md 42 も
  「1 回の Issue の読みから」と書く。コードの `task show` は、`get` で Done を含む全部のカードと Project も GitHub から読む
  (GraphQL 3 回と `gh issue view`。cProfile で確かめた)。lld.md 7 章の「`issue()` の `gh issue view` 1 回とボードの読み」は
  合っているが、Done も読むことは書いていない
- kiro-ide.md の「実機で確かめたこと」は、判断の画面を本物の VS Code と Kiro で動かしていないと書く。この Mac の Kiro には
  拡張 0.17.0 が入っているが、動かした記録は見つからなかった

## 決まったこと(2026-12-28)

持ち主が、下の 8 つをおすすめどおりに決めました。

1. **判断の画面を 1 つのタブにして、済んだら次のカードへ進めるか。** おすすめ: はい(task-gpui と同じ)。今はカードごとにタブが
   開き、済んでも同じカードのまま。複数のカードを並べて読みたいときは困る
2. **確かめを今の VS Code のモーダルのままにするか、画面の中の y / Esc にするか。** おすすめ: モーダルのまま。IDE が出すので
   貼り付けや連打で決まらず、テストもある。Enter で「はい」になる(カード 9: VS Code の
   ウィンドウの中に出る確かめでは正しい。macOS が出す確かめと Kiro では未確認)
3. **キーの `m`(メモ)を確かめるか。** task-gpui は確かめず、task-rs は確かめる(決まったこと 2)。今の拡張のボタンは確かめない。
   おすすめ: ボタンは今のまま確かめず、キーの `m` だけ確かめる。1 文字のキーは押し間違えやすいため
4. **`task show` を手元のボードから読むようにするか(カード 1。`bin/task_hub.py` の変更)。** おすすめ: はい。読むだけのコマンドで、
   `task list` と同じ 90 秒の決まり。`/chief` やターミナルの `task show` も速くなる。Status が最大 90 秒前のことがある
5. **PR の大きさを `task show --json --files` で足すか(カード 2、7)。** おすすめ: はい。拡張に `gh` を持たせない決まり(42)を守れる。
   代わりは拡張が `gh pr view` を呼ぶこと(42 を変える)
6. **判断を待つカードを先読みするか。** おすすめ: はい。1 枚につき約 2 ポイント。判断を待つカードはふつう数枚
7. **出来事のビューを足すか(カード 8)。** おすすめ: 足す。ただし最後に回す。判断には要らないが、task-gpui との差として持ち主が
   挙げた「機能が少ない」の一部
8. **本物の Kiro での確かめを持ち主がするか(カード 9)。** おすすめ: はい(5 分)。ログインしていない Kiro はタブを出さないので、
   カードのエージェントは VS Code でしか確かめられない
