# task-rs の判断の画面(task-gpui から移す)

設計メモです(2026-12-28)。task-gpui(`gpui/`)の判断の画面と操作を、task-rs のターミナル画面(`task-rs tui`、`rust/`)に
移します。見た目も、ターミナルでできる範囲で task-gpui に近づけます。task-gpui は今のまま残します。
実装の PR で、hld.md、lld.md、design.md、rust/README.md も直します。

## 何を、なぜ

### 困っていること

- 判断するたびに、作業しているターミナルとは別のアプリ(task-gpui)を開いている。持ち主はターミナルの中にまとめたい
- 持ち主は Rex(サーバー型のターミナル。複数のマシンや iPad からつなげる)への移行を考えている。今は Ghostty と herdr
- Rex の block(Lua のプラグイン、`rex/`)は入力欄が 1 行だけ(Rex 1.1.0-preview.4)。マウスを受け取れるかは不明。
  API は文書のないプレビュー版
- task-rs はターミナルの中で動く。Rex ではターミナルの block として動き、キーを全部自分で受け取れる。Ghostty と herdr でも、
  iPad からの SSH(Blink と mosh)でも同じものが使える

### やること

- task-rs の reader に 4 つ目の表示「判断の画面」(`Decide`)を足す。In review、Blocked、wait for merge、Backlog のカードで
  Enter を押すと開く
- 判断の画面は task-gpui と同じ並び: 見出しの行(Status、残りの判断の数、自動レビューの判定、PR の大きさ)、`## Blocked`、
  Summary、How to check it yourself、Please review のチェックリスト、畳んだ Details、Learning route、変えたファイル、コメント
- 見た目も task-gpui に近づける: 色のバッジ、枠、チェックの箱、▸ ▾、+ と − の色、Markdown の表示(下の「見た目」)
- 下に複数行のコメント欄。操作は承認(`task merge <id>`)、承認して Ready(`task start <id>`、Backlog)、差し戻し
  (`task send-back <id> -`)、メモ(`task comment <id> -`)。どれも `task` を子プロセスで呼ぶ。文は標準入力で渡す
- どの操作も、カードの番号とタイトルを出して `y` で確かめてから動かす。貼り付けた文は操作にならない
- 済んだら次に判断するカードへ進む
- Ready、In progress、Done のカードは今の Issue の表示のまま。そこでもメモ(`m`)を書ける
- マウスのクリックで、チェックを付ける、節を畳む、開く(最後のカード)
- Rex では、task-rs を横に開く方法を README に書く(コードは足さない)

### やらないこと

- task-rs が GitHub に書くこと。書くのはいつも `task`
- `bin/task` と `bin/task_hub.py` の変更。手元のファイルの形式も変えない
- task-gpui を止めること。`gpui/` もリリースの `gpui-mac` もそのまま
- クリックで操作を動かすこと(承認、差し戻し、メモはキーと `y` だけ)。ボードのカードのクリック
- Blocked の選択肢のボタン(`task send-back --choice`)。task-gpui にも Rex の block にもない。コメント欄に番号を書けば答えになる
  (blocked-choices.md)
- `task done`、取り消し(Kiro の拡張にはある)
- task-gpui のキーの一覧(`?`)、EVENTS の絞り込み(`f`)。判断には要らない
- Rex の block を作り直すこと

## 決まったこと(2026-12-28)

持ち主が、前の版のおすすめどおりに決めました(7 と 10 だけ、おすすめと違う)。

1. In review、Blocked、wait for merge、Backlog のカードの Enter で判断の画面を開く。Issue の表示は `i`。今の reader の
   テストは Enter を `i` に替える
2. メモも、ほかの操作と同じく `y` で確かめてから送る(task-gpui は確かめない)
3. 判断を待つカードにメモしたあとは、同じカードにとどまる(task-gpui は次のカードへ進む)
4. コメント欄は自前の小さな部品(`text_box.rs`)。`$EDITOR` で書く作りは、手で確かめて IME が使えないターミナルがあったときだけ作る
5. 書きかけの文はメモリだけに残す。書きかけがあるときの `q` は 2 回で終わる
6. チェックは task-rs 自身の `state/task-rs/checks.json` に置く。task-gpui のものは分け合わず、移さない
7. task-gpui は止めない(前の版の決めてほしいこと 7 を変えた)。`gpui/` とリリースの `gpui-mac` を残す
8. task-rs は今と同じ手作りの pre-release(`task-rs-v0.4.0`)で配る。リリースの workflow に入れるのは別のカードにする
9. `b` は task-rs が動いているマシン(Mac)で開くまま。PR の URL をステータスの行にも出す
10. rex/ の block は止めない。機能は足さず、カード 8 で rex/README.md に「判断の画面は task-rs にもある」と案内を足すだけにする。
    持ち主は最終的に Rex に移るつもりで、block の仕組みは残しておく
11. コード(`` `code` ``)は task-gpui に合わせ、マゼンタの字にする(背景は塗らない)。rust/README.md の「薄くする」の決めはカード 2 で直す
12. クリックのカード(6)を作る

## コードで確かめたことと推測

### コードで確かめたこと

| こと | 場所 |
|---|---|
| task-rs の依存は ratatui 0.30.2、unicode-width、serde_json の 3 つ。unicode-segmentation、bitflags、memchr は ratatui を通して入っている | `rust/Cargo.toml`、`rust/Cargo.lock` |
| task-rs の reader は、Issue の Markdown を自前で描いている: 見出し(色の `■`、太字、レベル 1 は下線)、全部が太字の行を見出しに、箇条書き(`•`)、番号、`☐` `☑`、`**太字**`、`` `code` ``(薄く)、code block の枠(`┌─` `│` `└─`)、表の列そろえ(`─┼─`、見出しは太字)。日本語の禁則つきの折り返しも自前 | `rust/src/tui.rs` の `markdown_lines`、`inline_spans`、`table_lines`、`heading_line`、`list_item`、`wrap_line` |
| task-rs の reader が描かないもの: 引用(`>`)、リンク(`[文](URL)` が生のまま)、斜体、取り消し線、区切り線、HTML のコメント(`<!-- task-hub review: ... -->` の行が出る)。ボードの Details の欄の digest のレポートは生の行のまま | 同上、`App::draw_details` |
| task-gpui の Markdown は pulldown-cmark 0.13.6(既定の機能なし)で読み、見出し、段落、箇条書き(深さで `•` `◦`)、番号、タスクリスト(`☑` は緑)、引用(左の線、灰色)、code block(枠と背景)、表、区切り線、太字、斜体、取り消し線、コード(桃色の字と背景)、リンク(青、下線、クリック)を描く。HTML のコメントは出さない | `gpui/src/markdown.rs` の `parse`、`render`、`style` |
| pulldown-cmark 0.13.6 の依存は bitflags、memchr、unicase。task-rs に足すと、増える crate は pulldown-cmark と unicase の 2 つ | `gpui/Cargo.lock`、`rust/Cargo.lock` |
| task-gpui の判断の画面の色: Status のバッジ、`N more to decide` は黄、判定は pass が緑、needs changes が橙、blocked が赤、`## Blocked` は赤い枠と薄い赤の背景、How to check は青い枠、チェックの箱は緑の `✓`、変えたファイルは `+` が緑で `−` が赤、コメントは枠と種類のバッジ(report が紫、replan が橙、comment が青緑)。色は Catppuccin の RGB | `gpui/src/main.rs` の `decision_view` |
| Rex の block の描画は、セルの上の文字と、`rex.tui.style` の太字、薄く、字の色、反転だけを使う。Markdown は `#` で始まる行を太字にするだけ | `rex/init.lua` の `add_wrapped`、`style` |
| Rex 1.1.0-preview.4 の Lua の画面の部品は `rex.tui.field`、`frame`、`hints`、`list`、`style`、`text_view`。Markdown の部品は見つからない | バイナリの中の名前 |
| reader だけがマウスの報告を受ける(`EnableMouseCapture`)。今はホイールだけを使う。ボードはマウスをターミナルに任せる | `rust/src/tui.rs` の `main_loop`、`App::mouse` |
| reader の Issue は、コメントと節の見出しの行の位置を持っている(`heads`)。クリックの位置を見出しに対応づけられる | `rust/src/tui.rs` の `struct Reader`、`struct Head` |
| reader の表示は `View` の Issue、Diff、Log の 3 つ。位置は `pos: [Pos; 3]` | `rust/src/tui.rs` の `enum View`、`struct Reader` |
| Issue のコメントは task-rs 自身が `gh api graphql`(query、`comments(last: 100)`)で読み、`state/task-rs/comments-<owner>_<repo>-<n>.json` に残す | `rust/src/main.rs` の `COMMENTS_QUERY`、`fetch_comments`、`comments_path` |
| task-gpui のコメントの控えは `state/task-gpui/comments-*.json`。形は task-rs と同じ(`key`、`fetched_at`、`total`、`comments`) | `gpui/src/report.rs` の `comments_path`、`comments_from` |
| task-gpui のチェックは `state/task-gpui/checks.json`。形は `{"<id>": {"report": "<レポートの時刻>", "checked": [項目の文]}}`。ボードの区別はない | `gpui/src/report.rs` の `checks_path`、`load_checks`、`save_checks` |
| task-gpui の操作は `task` を子プロセスで呼び、文は標準入力。5 分(`DEADLINE`)で止める。止めるのは子だけ(`child.kill()`) | `gpui/src/actions.rs` の `run` |
| task-rs は今も `o` で `task open <id>` を子プロセスで呼ぶ(PATH の `task`) | `rust/src/tui.rs` の `App::key` |
| task-rs は貼り付け(bracketed paste)を有効にしていない。貼り付けた文はキーとして届く。Lazygit から戻るときに `DisableBracketedPaste` を送るだけ | `rust/src/tui.rs` の `main_loop`、`lazygit` |
| 本体のキーの処理は、Ctrl と Alt の付いたキーを捨てる | `rust/src/tui.rs` の `main_loop` |
| `task send-back` は先にコメントを書き、そのあと Ready にする。`task start` と `task send-back` は最後に `sync` する。`task merge` はキューがオフなら `error:` で止まる | `bin/task_hub.py` の `cmd_send_back`、`cmd_start`、`cmd_merge` |
| CI の `macos` は `rust/` の `cargo test` を動かす。`gpui/` の `cargo test` は動かさない | `.github/workflows/macos.yml` |
| task-rs のリリースは手で作る pre-release(`task-rs-v0.3.0`)。workflow はない | `gh release list`、`.github/workflows/` |
| Rex 1.1.0-preview.4 の CLI には `rex split [-- COMMAND...]` がある(右に分けて、コマンドを動かす)。init.lua には `rex.bind` と `rex.action` がある | `rex split --help`、バイナリの中の文書 |
| docs だけの PR に数えるのは、一番上の Markdown と `docs/`、`site/`、`assets/` だけ。`rust/README.md`、`rex/README.md`、`gpui/README.md` は数えない | CONTRIBUTING.md の「docs だけの PR」 |

### 推測(実装の最初か、手で確かめる)

- ターミナル(Ghostty、Rex のアプリ、Blink)は、IME の変換中の文字をターミナルのカーソルの位置に出す。ratatui で
  `Frame::set_cursor_position` をコメント欄の入力位置に置けば、変換中の文字と候補の窓がそこに出る
- 変換を確定する Enter はターミナルの IME が受け取り、task-rs には届かない(改行が 2 回入らない)
- `gh pr view --json files,additions,deletions,changedFiles` は GraphQL で、1 回 1 ポイント程度
- Rex のターミナルは OSC 8 のハイパーリンクを扱う(バイナリに `hyperlink_uri`、`hyperlink in effect at the cursor` の文字列がある)。
  使えるかは手で確かめるまで不明
- 斜体(SGR 3)と取り消し線(SGR 9)は Ghostty で出る。Rex、Blink、mosh を通したときは不明。出ないターミナルではふつうの字になる
- Rex のターミナルの block と mosh が bracketed paste を通すか。不明
- mosh と Rex が 24 ビットの色を通すか。不明
- iPad の Blink がマウスの報告(クリック)を送るか。不明
- Rex で init.lua のキーから `rex split` 相当を動かす正しい書き方。不明(`rex.bind(key, function ... end)` の形はある)

## 変わる部品(HLD)

| 部品 | 役割 | 書いてよいもの |
|---|---|---|
| task-rs(変更、実験、`rust/`) | ボード、実行、出来事を表示する。判断の画面で、人が `y` で確かめたときだけ `task merge`、`task start`、`task send-back`、`task comment` を動かす | `board-cache.json`(`f` のときだけ。今と同じ)、自分のフォルダ `state/task-rs/`(コメントの控え、チェック)。GitHub には何も書かない(書くのは `task`) |
| task-gpui(変えない、`gpui/`) | 今のまま動く。このメモでは変えない | 今と同じ(`state/task-gpui/`) |
| Rex の block(変えない、`rex/`) | 今のまま動く。止めない(決まったこと 10) | 今と同じ(何も書かない) |

hld.md 3 章の「入口と表示」は「読むだけ、または task を呼ぶだけ」です。判断の画面はこの決まりに入ります。

```mermaid
flowchart LR
    subgraph term["ターミナル: Ghostty と herdr、Rex のターミナルの block、iPad の Blink と mosh"]
        board["ボード(変更)<br/>Enter で判断の画面"]
        decide["判断の画面(新規)<br/>tui.rs の View::Decide"]
        box["コメント欄(新規)<br/>text_box.rs"]
        issue["Issue の表示(変更)<br/>m でメモ、Markdown の描き方"]
    end
    md["Markdown の部品(新規)<br/>markdown.rs、pulldown-cmark"]
    report["report.rs(新規)<br/>レポートを分ける、PR の大きさ、チェック"]
    acts["actions.rs(新規)<br/>task の子プロセス、5 分で止める"]
    task["task merge / start /<br/>send-back / comment(既存)"]
    gh[("GitHub")]
    checks[("state/task-rs/checks.json(新規)")]
    cache[("state/task-rs/comments-*.json(既存)")]

    board --> decide
    decide --> box
    issue --> box
    decide --> report
    decide --> md
    issue --> md
    decide -- "チェック" --> checks
    decide -- "コメント(query)、gh pr view(新規)" --> gh
    decide -. "控え" .-> cache
    box -- "y で確かめたとき" --> acts
    decide -- "y で確かめたとき" --> acts
    acts -- "文は標準入力" --> task
    task -- "書く" --> gh
```

## 見た目

### 方針

- 色はターミナルの 16 色の名前(赤、緑、黄、青、マゼンタ、シアン、灰)にする。task-gpui の Catppuccin の RGB は使わない。
  ターミナルのテーマに合い、mosh や Rex で 24 ビットの色が通るか分からなくても同じに見えるため。task-rs の今の色も名前
- 字の大きさ、角丸の背景、影は、ターミナルでは出せない。太字、下線、色、枠の線、印の文字で代わりにする
- 枠は ratatui の `Block`(`BorderType::Rounded` で角を丸い線に)。背景の色は塗らない(薄い色が 16 色にないため)
- 読む幅は今の Issue と同じ 100 桁まで(task-gpui は 820px の列)
- 判断の画面と Issue の表示は、同じ Markdown の部品で描く。見た目をそろえるため

### Markdown の要素

| task-gpui | task-rs でどう近づけるか | 近づけられないもの |
|---|---|---|
| 見出し(大きな太字、レベル 1 と 2 は下線の罫) | 今の作り: 色の `■`、太字、レベル 1 は下線。上に空きの行 | 字の大きさ |
| 太字 | 太字(今ある) | - |
| 斜体 | 斜体(SGR 3) | 出ないターミナルではふつうの字 |
| 取り消し線(灰色) | 取り消し線(SGR 9)と薄く | 同上 |
| 箇条書き(深さで `•` `◦`) | 今の `•` に、深いものは `◦` を足す | - |
| 番号つき | 今ある | - |
| タスクリスト(`☑` は緑、済んだ文は灰色) | `☐`、緑の `☑`、済んだ文は薄く | - |
| コード(桃色の字、背景) | マゼンタの字(決まったこと 11。今は薄く) | 背景の色 |
| code block(枠、背景、等幅、言語名、横スクロール) | 今の `┌─ 言語名`、`│`、`└─`。長い行は折り返す | 背景の色。ターミナルはもともと等幅 |
| 引用(左の線、灰色) | 行の頭に灰色の `▎`、文は薄く | - |
| 表(枠、見出しの背景) | 今の列そろえ(`│`、`─┼─`)、見出しは太字。広すぎる列は `…` で切る | 見出しの背景 |
| リンク(青、下線、クリック) | 文を青と下線で出し、うしろに薄く URL を出す(文と URL が同じなら 1 回だけ)。ターミナルが URL を見つけて開ける | クリックで開くこと(下の「リンク」) |
| 区切り線 | 薄い `─` の行 | - |
| 画像(`[image: URL]`) | 同じ文字 | 絵 |
| HTML のコメント(出さない) | 出さない。レポートの `<!-- task-hub review: ... -->` の行も出さない | - |

### 判断の画面の要素

| task-gpui | task-rs でどう近づけるか | 近づけられないもの |
|---|---|---|
| 見出しの行: `#12 タイトル`(アクセントの色、1 行で `…`) | シアンの太字、1 行で `…`(今の `clip`) | - |
| Status のバッジ(色の角丸) | Status の色を背景にした反転の文字(` In review `) | 角丸 |
| `3 more to decide`(黄) | 黄の字。ないときは薄く `no other card to decide` | - |
| 判定のバッジ(pass 緑、needs changes 橙、blocked 赤)と `2 blocking · 1 minor` | 同じ色のバッジ(橙は黄で代わり)と、薄い字の数 | 橙 |
| PR の URL(下線、クリック) | シアンの下線。クリックは下の「マウス」 | - |
| PR の大きさ `3 files, +120 −40` | `+120` を緑、`−40` を赤 | - |
| 読んだ元の注記(右上、灰色) | 見出しの行の右に薄く(今の Issue の表示の `Comments` の行と同じ情報) | - |
| `## Blocked` の赤い枠と薄い赤の背景 | 赤い枠。題は `Blocked: what it needs from you` | 背景の色 |
| How to check の青い枠 | シアンの枠 | 背景の色 |
| 節の題(小さな大文字、灰色) | 薄い太字の大文字(`SUMMARY`)、`PLEASE REVIEW · 2/5 checked (this machine only)` | 字の大きさ |
| チェックの箱(緑の `✓`)と、カーソルの青い枠 | `☐` と緑の `☑`。済んだ項目の文は薄く。カーソルの項目は行の頭にシアンの `▌` | 箱の形 |
| 畳んだ節の `▸` `▾`、右のキーの案内、下の罫 | シアンの `▸` `▾`、太字の題、右に薄くキー、下に薄い `─` の行 | - |
| 変えたファイル(等幅のパス、`+` 緑、`−` 赤) | パスは左(長ければ前を `…` で切る)、右に緑の `+n` と赤の `−n` をそろえて | - |
| コメント(枠、種類のバッジ、作者、時刻) | 薄い区切りの線、色のバッジ(report はマゼンタ、replan は黄、comment はシアン)、作者、時刻(今の見出しの行に色を足す) | 枠の背景 |
| 下の操作の欄: コメント欄、ボタン、確かめ | 角の丸い枠の欄(空のときは薄い案内の文)。ボタンは `a Approve`、`s Send back`、`m Note` の反転の文字で、使えないものは薄く。確かめは黄の枠 | ボタンの形 |

### リンク(OSC 8)

- このメモのカードでは、OSC 8 のハイパーリンクを入れない。理由: ratatui 0.30 にハイパーリンクのセルがあるかは不明で、
  印の文字列をセルに入れるやり方は幅の計算を壊しうる。mosh、herdr、Blink が通すかも不明
- 代わりに、リンクの文のうしろに URL を薄く出す。Ghostty はターミナルの機能で URL を開ける(reader はマウスを受けるので、
  Shift か Option を押しながら)
- Ghostty は OSC 8 を扱う。Rex は扱うかもしれない(推測、上の節)。手で確かめて、使えるなら別のカードにする

### マウス

- reader はもうマウスの報告を受けている(ホイール)。クリックも同じ報告で届く
- 判断の画面で、左クリックを次に使う: チェックの箱の行で付ける、外す。畳んだ節の題で開く、閉じる。PR の大きさの行で
  変えたファイルを開く、閉じる。PR の URL でブラウザ(`b` と同じ)。Issue の表示のコメントと節の見出しでも開く、閉じる
- 承認、差し戻し、メモのボタンはクリックで動かさない。キーと `y` だけ
- ボードは今のまま、マウスをターミナルに任せる(文を選べるように)
- 文を選ぶには、今と同じく Shift か Option を押す。iPad の Blink がクリックを送るかは不明。送らなくてもキーで全部できる

### Markdown を読む部品: pulldown-cmark を使う

| | 自前のまま広げる | pulldown-cmark(既定の機能なし) |
|---|---|---|
| 依存 | 増えない(3 つのまま) | 2 つ増える(pulldown-cmark と unicase。bitflags と memchr はもうある) |
| 足りないもの | 引用、リンク、斜体、取り消し線、区切り線、HTML のコメントを足す。入れ子の強調、`(` を含むリンク、ゆるい箇条書きの続きなどは自前で直し続ける | GitHub の書き方(表、タスクリスト、取り消し線)を含めて正しく読む |
| task-gpui との同じさ | 似せるだけ | 同じ `parse` を写せる(同じ入力から同じ Block の並び) |
| 今の reader | 変わらない | 描き方を入れ替える。今のテストで同じ見た目を確かめる |

決めた: pulldown-cmark を使い、task-gpui の `markdown.rs` の `parse`(Block の並び)を写します。描くところ(Block から
ratatui の `Line` へ)と、task-rs だけの決まりは自前のまま残します。理由は次のとおりです。

- 判断の画面は、エージェントが書いた Markdown を出す。書き方はそろっておらず、自前の読み方はすぐに足りなくなる。今の
  自前の部品は、引用もリンクも読まない
- task-gpui と同じ読み方になり、「まねる」の土台がそろう
- 増える依存は小さい 2 つ(pulldown-cmark と unicase)だけ。task-rs の速さと軽さへの影響は `rust/bench.py` で確かめる
- 残す自前の決まり: 全部が太字の行を見出しにする、日本語の禁則つきの折り返し(`wrap_line`)、コメントと節の畳み(`sections`、
  `heads`)。畳みは今の行の分け方のまま、節の中身だけを新しい部品で描く

Rex の block の Markdown は `#` の行を太字にするだけで、Lua で読み方を書かないと task-rs の今の作りにも届きません。

### Rex の block なら見た目はよくなるか

よくなりません。理由:

- Rex の block も、ターミナルと同じセルの格子に、太字、薄く、色、反転で描く(`rex/init.lua`)。字の大きさや背景の塗りは
  task-rs と同じく出せない
- Rex の Lua の部品に Markdown を描くものは見つからなかった。Markdown は Lua で自前に読むことになる
- 入力欄は 1 行だけ。複数行のコメントが書けない
- task-rs なら、Rust の部品(pulldown-cmark、ratatui の枠)が使え、Rex の中でも外でも同じに見える

## 流れ(LLD)

### 判断の画面の状態

```mermaid
stateDiagram-v2
    state "ボード" as Board
    state "判断の画面(新規)" as Decide
    state "Issue の表示" as Issue
    state "コメント欄(新規)" as Box
    state "確かめ(新規)" as Ask
    state "動いている(新規)" as Running
    state "次のカード(新規)" as Next
    [*] --> Board
    Board --> Decide: Enter(In review、Blocked、wait for merge、Backlog)
    Board --> Issue: Enter(ほかの列)、i
    Decide --> Issue: i
    Issue --> Decide: Esc(判断の画面から来たとき)
    Decide --> Board: Esc
    Decide --> Box: e
    Issue --> Box: e、m
    Box --> Decide: Esc(文は残る)
    Box --> Issue: Esc(Issue から来たとき)
    Decide --> Ask: a、s、m
    Ask --> Decide: n、Esc
    Ask --> Running: 静かな時間のあとの y
    Running --> Next: 成功(承認、差し戻し)
    Running --> Decide: 失敗、またはメモ
    Next --> Decide: 判断を待つカードがある
    Next --> Board: もうない
```

- 「静かな時間」は Rex の block の学び(`QUIET_SECONDS`)と同じ 0.3 秒です。下の「確かめと貼り付け」
- d、l は今と同じく差分とログ。判断の画面から開いたときは、Esc で判断の画面に戻る

### 操作 1 回(差し戻し)

```mermaid
sequenceDiagram
    autonumber
    actor You as あなた
    participant UI as task-rs tui(画面)
    participant TH as 子のスレッド(actions.rs)
    participant T as task(子プロセス、自分のプロセスグループ)
    participant GH as GitHub
    You->>UI: Enter(In review のカード)
    UI->>UI: 控えのコメント、チェックを読む
    UI->>GH: コメントを読む(query)、gh pr view(どちらも別スレッド)
    GH-->>UI: コメント、変えたファイル
    You->>UI: e、文を書く(IME、貼り付け)、Esc
    You->>UI: s
    UI->>UI: 番号、タイトル、文、y の案内を出す。たまったキーを捨てる
    You->>UI: y(0.3 秒より後)
    UI->>TH: task send-back の番号と - 、文
    TH->>T: 起動して、標準入力に文
    T->>GH: コメント、Ready、sync
    T-->>TH: 終了コード、出力(5 分を過ぎたらグループごと止める)
    TH-->>UI: 結果
    alt 成功
        UI->>GH: ボードを読む(f と同じ。読むだけ)
        UI->>UI: 文を消し、次の判断を待つカードを開き、緑の 1 行
    else 失敗
        UI->>UI: error と help を赤で出す。文は残す。コメントを読み直す
    end
```

### 判断の画面のキー

| キー | すること |
|---|---|
| ↑ ↓、j k、PgUp、PgDn、Space、Home、End、ホイール | スクロール(今の reader と同じ) |
| n、p | 次、前の項目へ(チェックリストの項目と、畳んだ見出し) |
| x | カーソルのチェックを付ける、外す |
| Enter、o | カーソルの畳んだ見出し(Details、Learning route、変えたファイル、コメント)を開く、閉じる |
| e | コメント欄に入る |
| a | 承認(PR のある In review と Blocked は `task merge`、Backlog は `task start`) |
| s | 差し戻し(In review、wait for merge、Blocked。文が要る) |
| m | メモ(どのカードも。文が要る。空ならコメント欄に入る) |
| i、d、l | Issue、差分、ログ。Esc で判断の画面に戻る |
| f | ボード、コメント、PR の大きさを読み直す(どれも読むだけ) |
| b、g、o | 今と同じ(ブラウザ、Lazygit、`task open`) |
| 左クリック | チェック、畳んだ見出し、PR の大きさの行、PR の URL(上の「マウス」) |
| Esc | ボードへ |
| q | 終わる(操作が動いている間は断る。書きかけがあれば 2 回) |

- 使えない操作のキーは、ステータスの行に理由を出すだけ(例: `#12 is wait for merge: approved already`)
- Issue の表示の `a`(節をすべて開く)は今のまま。判断の画面の `a` は承認。どちらも画面の下にキーを出す。承認は `y` が
  要るので、取り違えても動かない

### コメント欄のキー

| キー | すること |
|---|---|
| 文字(IME の確定を含む) | 入力位置に入れる |
| Enter | 改行 |
| Backspace、Delete | 1 文字(書記素)を消す |
| ← →、↑ ↓、Home、End | 動く(↑ ↓ は折り返した行ごと) |
| 貼り付け(bracketed paste) | 入力位置にそのまま入れる。改行も残す |
| Ctrl-S | 差し戻し。欄を出て `s` を押したときと同じ確かめに進む。`n` か Esc なら欄に戻り、文と入力位置は残る。使えないとき(文が空、カードの状態、Issue の表示、別の操作が動いている)は理由を出し、欄にとどまる |
| Ctrl-N | メモ。進み方は Ctrl-S と同じで、どのカードでも使える。Ctrl-M は Enter と同じバイトなので使えない |
| Esc(Ctrl-[ も同じバイト) | 欄から出る。文は残る。そのあと `s` で差し戻し、`m` でメモ。書いている間は、Ctrl-S、Ctrl-N とこの手順を画面の下の行の先頭に出す(差し戻しが使えないカードと Issue の表示では、メモの Ctrl-N と `m` だけ) |

- 欄にいる間は、どのキーも文字になる。j、k、q、a、s、y も操作にならない
- 欄は画面の下にあり、文に合わせて 3 行から画面の 3 分の 1 まで伸びる。長い行は欄の幅で折り返す
- 入力位置にターミナルのカーソルを置く(`set_cursor_position`)。IME の変換中の文字と候補の窓をそこに出すため(推測、上の節)
- 書きかけの文はカードごとにメモリに残す。task-rs を終えると消える。書きかけがあるときの `q` は 1 回目で断り、もう 1 回で終わる

### 確かめと貼り付け

Rex の block(`rex/init.lua`)の学びを入れます。

- 確かめには、カードの番号、タイトル、する操作(`task send-back 12`)、文の初めの数行を出す。`y` だけが動かす。
  Enter は「はい」にしない(貼り付けの改行で動くため)。`n` と Esc はやめる。ほかのキーは何もしない
- 確かめを出したとき、すでに届いているキーを捨てる(Lazygit から戻るときと同じ)
- 確かめを出してから 0.3 秒の間と、そのあとキーが 0.3 秒より短い間で続く間は、`y` を受けない。貼り付けの残りが答えに
  ならないため
- 番号とタイトルが出せないほど画面が小さいときは、`y` で動かさず「make the terminal larger」と出す
- `y` で動かす中身(カード、操作、文)は確かめを出したときに決める。そのあとの読み直しで選んだカードが動いても変わらない
- bracketed paste を有効にする(`EnableBracketedPaste`)。貼り付けはコメント欄の中でだけ文になる。欄の外では捨てて
  「paste ignored: press e to write」と出す。今のボードで貼り付けた `g` と改行が Lazygit を開く道も、これでふさがる
- bracketed paste を通さないターミナルでは、貼り付けはキーとして届く。そのときは静かな時間だけが守る。Rex の block と同じく
  「1 行だけ貼り付ける」ことを README に書く

### 操作を動かす

- 動かす `task` は `TASK_RS_TASK`(テストの偽物、clone の `bin/task`)、なければ PATH の `task`。`o` の `task open` も同じ探し方にする
- 引数は決まった語と、数字だけの番号。文は標準入力(`-`)。シェルを通さない
- 子プロセスは自分のプロセスグループで動かす(`CommandExt::process_group(0)`)。Rex の block を閉じた、SSH が切れた、
  というときの SIGHUP で、差し戻しが途中(コメントは書いたが Ready にしていない)で止まらないため
- 5 分で終わらなければ、グループごと止める(`kill -TERM -<pgid>`、2 秒後に `-KILL`)。「It may have taken effect: check the card」と出す
- 操作は一度に 1 つ。動いている間も画面はキーを受ける。ほかの操作のキーと `q` は「wait: task send-back 12 is still running」で断る
- 成功したら、ボードを 1 回読む(今の `fetch()`、読むだけ)。`task merge` は `sync` しないので、写しが古いまま残るため
- 次のカードは、ボードの並びで今のカードの下にある In review、Blocked、wait for merge のカード(最後のあとは上に戻る)。
  task-gpui の `data::next_to_decide` と同じ。この起動で判断したカードは、写しの Status が判断したときのままの間は飛ばす。
  写しが古くても、同じカードに戻らないため
- メモのあとは同じカードにとどまり、コメントを読み直す

## データ

| ファイル | 書く者 | 読む者 | 形式 |
|---|---|---|---|
| `state/task-rs/checks.json`(新規) | `task-rs tui` だけ(チェックを変えたとき。読んで、1 枚を変えて、一時ファイルから置き換える) | `task-rs tui` | `{"key": "<owner>/<issues repo>", "cards": {"<id>": {"report": "<レポートのコメントの createdAt>", "checked": ["<項目の文>"]}}}`。`key` が今の `[board] issues` と違えば空として読む。`report` が今のレポートと違うカードは、チェックなしとして読む |
| `state/task-rs/comments-<owner>_<repo>-<n>.json`(既存) | `task-rs tui`(`fetch_comments`) | `task-rs tui` | 変えない |
| `state/board-cache.json` ほか、`bin/task` と分け合うファイル | 今と同じ | 今と同じ | 変えない。`rust/` と `bin/task` のどちらも直さない |
| `state/task-gpui/`(既存) | task-gpui | task-gpui | task-rs は読まない、書かない |

- チェックは task-gpui のファイルを分け合わず、移しもしない(決まったこと 6)。task-gpui のファイルにはボードの区別がなく、
  2 つのアプリが同じファイルを書くと「1 つのファイルに書くのは 1 者だけ」から外れるため。task-gpui を残すので、なおさら分ける
- 形は `readiness.json`(`{key, cards}`)にそろえる。ボードを替えたときに、別のボードの同じ番号に付かないため
- 書きかけのコメントはファイルに書かない
- GitHub に増える欄、設定はない。人が画面ですることもない

## 外部の呼び出しと費用

| 呼び出し | いつ | 費用 |
|---|---|---|
| コメント(`COMMENTS_QUERY`、既存) | 判断の画面を開いたとき(今の Issue の表示と同じ)、`f` | 1 回 1 ポイント程度。開くたびに 1 回 |
| `gh pr view <PR> --json files,additions,deletions,changedFiles`(新規) | PR のあるカードの判断の画面を開いたとき、レポートが別の PR を指したとき、`f` | 1 回 1 ポイント程度(推測)。100 ファイルまで |
| ボード(`ITEMS_QUERY`、既存の `fetch()`) | 操作が成功したあと(新規)、`f` | 100 枚ごとに 1 ポイント |
| `task merge`、`task start`、`task send-back`、`task comment` | 人が `y` で確かめたとき | それぞれのコマンドと同じ。CLI で打つのと変わらない |

- 1 枚の判断で 3 から 4 ポイント程度です。1 日 30 枚なら 100 ポイント程度で、上限(1 時間 5000)から見て小さい
- 1 分ごとの読みは増えません。task-rs が自分から GitHub を読むのは、人が開いたとき、`f`、操作のあとだけです
- 見た目とマウスの作業は、GitHub の呼び出しを増やしません
- `task watch` の費用は変わりません(1 時間に約 60 ポイント)

## 失敗したとき

| 失敗 | どうなるか |
|---|---|
| `task` が見つからない、動かない | 赤で「cannot run task: ...」と、`TASK_RS_TASK` と PATH の案内。画面はそのまま |
| `task` が 0 以外で終わった | 出力の `error:` と `help:` の行を赤で出す(なければ出力の最後)。文は残す。コメントを読み直す |
| 古い `task`(`comment`、`send-back` は v0.16.0 から) | `task` の出したものに「`task update`」の案内を足す |
| マージキューがオフ | `task merge` の `error:` と設定の案内をそのまま出す(Kiro の拡張と同じ) |
| 5 分を過ぎた | グループごと止め、「may have taken effect: check the card」と出す |
| 動いている間に task-rs が終わった、ターミナルが閉じた | 子は自分のグループで最後まで動く。結果は見えない。出力の書き込みに失敗しても、`task` は仕事を終えたあと |
| コメント、PR の大きさが読めない | 控えがあれば控えと理由と時刻、なければ理由の 1 行。判断の画面と操作は使える |
| チェックを保存できない | 画面のチェックは付いたまま。ステータスの行に 1 回だけ出す。止めない |
| 操作のあとのボードの読みが失敗した | 「fetch failed」をステータスの行に出す。次のカードは今の写しで決める |
| Markdown が読み切れない形 | pulldown-cmark は読めない文で止まらない(段落の文として出す)。描く部品で落ちないことを単体のテストで確かめる |
| 斜体、取り消し線、色が出ないターミナル | ふつうの字で出る。中身は失われない |

- 2 つの task-rs(Rex と Ghostty で同時に、など)が `checks.json` を同時に書くと、片方のチェックが消えることがあります。
  見た目だけのことなので、ロックは足しません。コメントの控えは同じ中身なので、どちらが勝っても同じです
- task-rs が書くのは自分のフォルダと、`f` のときの `board-cache.json` だけで、今と変わりません

## 互換性

- `bin/task`、`bin/task_hub.py` は変えません。手元のファイルの形式も変えないので、`rust/` と `bin/task` を合わせ直す必要はありません
- 古い `bin/task` は上の表のとおり。新しいコマンドは要りません(使うのは v0.16.0 からあるものだけ)
- task-gpui は変えません。自分のファイル(`state/task-gpui/`)を使い続けます。task-rs と同時に使っても、ファイルは重なりません
- Kiro の拡張、Rex の block、Claude Code の mod には影響しません
- 今の task-rs の使い方で変わるのは、In review、Blocked、wait for merge、Backlog のカードの Enter です。Issue の表示は `i` になります
  (決まったこと 1)。Issue の表示の Markdown は、引用、リンク、斜体などが描かれるようになり、HTML のコメントが消えます
- Windows: task-rs は Apple Silicon の Mac 向けだけです。PTY のテストは Windows で skip のまま。プロセスグループと `kill` は Unix だけの作りにします

### ターミナルごとの見込み

| ターミナル | 複数行の入力 | IME | 貼り付け | 見た目 | 気をつけること |
|---|---|---|---|---|---|
| Ghostty(herdr の中も) | 使える | 使える見込み(推測。手で確かめる) | bracketed paste を通す(herdr が通すかは不明) | 16 色、斜体、取り消し線、下線が出る見込み | herdr のキーと重ならないか |
| Rex のターミナルの block | 使える | 不明(Rex のアプリの IME の作りによる) | 不明 | 16 色は出る見込み。斜体などは不明 | `rex split` で開く。PATH はログインシェルの環境(`rex split --help`) |
| iPad の Blink と mosh | 使える | iOS のキーボードが確定した文が届く見込み(推測) | mosh が通すかは不明 | 16 色は出る見込み。斜体などは不明 | Esc はソフトキーボードの上の列か Ctrl-[。`b` は Mac のブラウザで開く。クリックは不明 |

- IME をオンにしたまま判断の画面のキー(`j`、`a` など)を押すと、変換中になって task-rs に届かないことがあります(推測)。
  欄の外では英数にしてください、と README に書く
- `b` で開くブラウザは、task-rs が動いているマシン(Mac)のものです。PR の URL をステータスの行にも出すので、ターミナルの
  リンクの機能で開けます(決まったこと 9)

## Rex で開く

コードは足さず、README に書くだけで足ります。task-rs はふつうのターミナルのプログラムで、Rex 用の作りが要らないためです。

- `rex split --ratio 40 -- task-rs tui`: 今の block の右に開く(1.1.0-preview.4 の `rex split --help` で確かめた形)
- シェルの関数かエイリアスにしておく例を書く(`alias tb='rex split --ratio 40 -- task-rs tui'`)
- `~/.config/rex/init.lua` のキーで開く例は、手で確かめてから書く。`rex.bind("ctrl+a>t", function(ctx, ev) ... end)` の形は
  あるが、中で block を作る正しい呼び方は不明。確かめられなければ書かない
- 置き場所は rust/README.md の新しい節「Open it beside your work」(Ghostty と herdr、Rex、iPad の SSH)。rex/README.md の
  「Compared with task-gpui」に、判断の画面は task-rs にもある、と 1 段落とリンクを足す

## 確かめ方

### 単体のテスト(`cargo test`、CI の macos で動く)

- `report.rs`: task-gpui の `report.rs` のテストを写す(新しい形、古い形、Blocked だけ、知らない見出し、コードの囲み、判定の行、
  Please review の入れ子と Learning route、PR の行、`parse_pr_diff` の壊れた JSON)。チェックの `key` が違えば空、`report` が違えば空
- `markdown.rs`: task-gpui の `markdown.rs` の `ticket_shapes` と同じ入力から、同じ Block の並び。日本語の中の入れ子の強調が
  文字の境目で切れない。描いた `Line` を `TestBackend` に描き、セルの字と形を確かめる: 引用の `▎`、リンクの下線と薄い URL、
  斜体、取り消し線、`◦`、緑の `☑`、HTML のコメントが出ない
- 今の Markdown のテスト(`tui.rs` の `japanese_fills_each_row_before_it_wraps`、`list_items_wrap_under_their_text`、
  `headings_stand_apart_with_a_blank_row_above`、`code_and_paths_are_quieter_than_headings` など)が、描き方を入れ替えたあとも通る
  (決まったこと 11 でコードの色を変えるので、そのテストだけを直す)
- 判断の画面の描画(`TestBackend`、セルの色まで): Blocked の枠が赤で Summary より上、How to check の枠がシアン、Status のバッジの
  背景、判定のバッジの色、`+120` が緑で `−40` が赤、`☑` が緑で済んだ文が薄い、カーソルの `▌`、`▸` と `▾`、コメントの種類の色
- `actions.rs`: 操作ごとの引数、使える列(task-gpui の `Action::applies` と同じ表)、空の文で動かない、偽物の `task` に文が
  標準入力でそのまま届く(複数行、日本語、引用符、`--` で始まる文)、失敗の出力、5 分の代わりに短い時間で止まり、孫も残らない
- コメント欄: 日本語と英字の混じった文で、入力位置の桁(全角は 2 桁)、折り返し、↑ ↓、Backspace が書記素で消す、貼り付けの CRLF
- 確かめ: 時計を渡せる作りにして、静かな時間の間の `y` を受けない、続くキーで延びる、小さな画面で `y` が動かない
- 次のカード: 下へ進み、最後のあとは上へ戻る。この起動で判断したカードは、写しが古くても飛ばす
- クリック: 画面の行と桁から、チェックの項目、畳んだ見出し、PR の行を引く(描いたときの位置の表から)

### PTY のテスト(`tests/test_task_rs.py`)

偽物の `task`(引数、標準入力、プロセスグループを記録し、決めた出力と終了コードで終わるスクリプト。`TASK_RS_TASK`)と、
今の偽物の gh(コメントと `pr view` に答える)を使います。テストの `Screen` は色を見ないので、色は単体のテストで確かめます。

- In review のカードで Enter: Summary、チェックリスト、`3 files, +120 −40` が出る。`x` のチェックが task-rs を起動し直しても残り、
  新しいレポートでは消える
- `e` で日本語の 2 行を書き(UTF-8 のバイトを送る)、bracketed paste で `y` を含む複数行を貼る: 欄に入り、何も動かない。
  Esc、`s`、静かな時間のあと `y`: 偽物の `task` が `send-back 12 -` と、書いたとおりの文を受け取る。次のカードが開き、緑の 1 行
- 欄の外で、bracketed paste の印なしに `s` と改行と `y` を一度に送る: 何も動かない
- 失敗: 偽物が `error:` と `help:` を出して 1 で終わる。赤で出て、文が残り、カードにとどまる
- Backlog のカードで `a`、`y`: `start 8`。wait for merge のカードで `a`: 動かず、理由が出る
- 動いている間の `q` は断る。偽物が眠っている間に PTY を閉じる: 偽物は最後まで動く(記録のファイルができる)
- クリック(SGR のマウスの報告 `\x1b[<0;桁;行M` と `m` を送る): チェックの行で `☑` になり `checks.json` に入る。畳んだ見出しで開く。
  ボタンの文字をクリックしても `task` は動かない
- gh の呼び出しは `api graphql` の query と `pr view` だけで、`mutation` を含まない
- 今の reader のテストは、Enter を `i` に替える以外は変えない

1 本だけ、本物の `bin/task` と `tests/test_task.py` の偽物の GitHub を使う E2E を足します(`tests/test_rex.py` と同じやり方)。
task-rs から差し戻すと、偽物の GitHub に印のないコメントが付き、カードが Ready になること。

PTY のテストは一度、最初の画面が空のまま落ちたことがあります。原因は不明です。新しいテストは決まった時間を待たず、画面の状態を
待ちます(今の `wait_screen`)。落ちたときは生の出力を残します。

### 手で確かめること(PR の本文に結果と画面の写しを付ける)

- Ghostty(herdr の中)、Rex のアプリのターミナルの block(1.1 のプレビュー)、iPad の Blink と mosh のそれぞれで:
  日本語の IME で 2 行書き、変換中の文字と候補の窓が欄の入力位置に出る。複数行を貼り付けて何も動かない。色、枠、`☑`、斜体、
  取り消し線の見え方。クリックで畳めるか。本物のボードで、メモを 1 つ書いて Issue に付く(差し戻しと承認は偽物のテストに任せる)
- task-gpui と task-rs で同じカードを開き、並びと色を見比べる
- `rex split --ratio 40 -- task-rs tui` で横に開く

### 守る約束(lld.md の 9 章の 38)

task-rs が動かす `task` は `merge <id>`、`start <id>`、`send-back <id> -`、`comment <id> -`、`open <id>` だけ(`<id>` は数字だけ)。
文はいつも標準入力。`open` 以外は、番号とタイトルを出した確かめに、静かな時間のあとの `y` で答えたときだけ動く。貼り付けた文と
クリックは操作にならない。task-rs 自身が gh で呼ぶのは query と `pr view` だけで、GitHub に書かない。

## タスクの分け方

ほとんどのカードが `rust/src/tui.rs`、`tests/test_task_rs.py`、`rust/README.md` を触るので、1 列に並べます。各カードの Goal に
「`rust/` を触ってよい」と書きます(AGENTS.md は頼まれない限り触らない、としているため)。`rust/` のカードはどれも docs だけの
PR になりません。`rust/`、`tests/test_task_rs.py`、docs だけを変えた PR では、task-rs と docs のテストだけが動きます
(CONTRIBUTING.md の「rust だけの PR」。2026-12-29 から)。

見た目は 2 つに分けます。Markdown の描き方は Issue の表示にも効くので、判断の画面より先に 1 枚にします。判断の画面の色や枠は、
その画面を作るカードに入れます。画面を作ってから色を付け直すと、同じ描く関数を 2 回直すことになるためです。

```mermaid
flowchart LR
    t1["1 report.rs"] --> t2["2 Markdown の部品"]
    t2 --> t3["3 判断の画面(読むだけ、見た目込み)"]
    t3 --> t4["4 承認と確かめ"]
    t4 --> t5["5 コメント欄、差し戻し、メモ"]
    t5 --> t6["6 クリック"]
    t6 --> t7["7 EDITOR で書く(要るときだけ)"]
    t6 --> t8["8 ターミナルと Rex の README"]
    t7 -.-> t8
```

1. **レポートを分ける部品**(`rust/src/report.rs` 新規、`rust/src/main.rs` の `mod` の 1 行)
   - task-gpui の `report.rs` の `parse`、`Verdict`、コメントの種類、`parse_pr_diff`、`PrDiff` を写す。チェックの読み書きは上の新しい形
   - 受け入れ条件: 単体のテストの節の `report.rs` の項目が通る。task-gpui の同じ入力のテストと同じ部分に分かれる。画面は変わらない
2. **Markdown の部品**(`--blocked-by 1`。`rust/src/markdown.rs` 新規、`rust/Cargo.toml`、`rust/Cargo.lock`、`tui.rs`、`rust/README.md`)
   - pulldown-cmark(既定の機能なし)を足し、task-gpui の `parse` を写す。Block から `Line` を作る描き方を書き、Issue の表示の
     `markdown_lines` の中身を入れ替える。全部が太字の行の見出し、禁則つきの折り返し、畳みは今のまま
   - 受け入れ条件: 単体のテストの節の `markdown.rs` の項目が通る。今の Markdown の単体のテストと、PTY の
     `test_markdown_is_drawn_for_reading_within_about_100_columns` が変えずに通る。依存は pulldown-cmark と unicase の 2 つだけ増える
     (`Cargo.lock` の差分で確かめる)。`python3 rust/bench.py` が最後まで動く
3. **判断の画面(読むだけ、見た目込み)**(`--blocked-by 2`。`tui.rs`、`main.rs`、`tests/test_task_rs.py`、`rust/README.md`、lld.md)
   - `View::Decide`、Enter の振り分け、`i`、見出しの行とバッジ、Blocked と How to check の枠、チェックリスト(`n`、`p`、`x`、保存)、
     畳んだ節、変えたファイル、コメントの種類の色、`gh pr view` の別スレッドの読み、Esc で戻る先。下の操作の欄はまだ出さない
   - 受け入れ条件: 単体のテストの節の「判断の画面の描画」の項目(セルの色まで)、PTY のテストの 1 つ目の項目、gh の呼び出しの項目。
     今の reader のテストは Enter を `i` に替えるだけで通る。lld.md の 5 章に `checks.json`、7 章に `gh pr view` の行
4. **承認と確かめ**(`--blocked-by 3`。`rust/src/actions.rs` 新規、`tui.rs`、テスト、README、hld.md、lld.md)
   - 下の操作の欄(ボタンの文字、使えないものは薄く)、`a`(merge、Backlog は start)、黄の枠の確かめ、静かな時間、bracketed paste
     (欄はまだないので、貼り付けはいつも捨てる)、プロセスグループ、5 分、操作のあとの `fetch()`、次のカード、動いている間の `q`
   - 受け入れ条件: Backlog と wait for merge の項目、印なしの貼り付けの項目、PTY を閉じる項目、失敗の項目、確かめの単体のテスト。
     hld.md 3 章に task-rs の行、lld.md 7 章に `task` の子プロセスの行、9 章に 38(この時点の操作の分)
5. **コメント欄、差し戻し、メモ**(`--blocked-by 4`。`rust/src/text_box.rs` 新規、`tui.rs`、テスト、README、lld.md)
   - 角の丸い枠の欄と薄い案内の文、IME のためのカーソル、欄の中の貼り付け、書きかけと `q` の 2 回、`s`、`m`、Issue の表示の `m`、
     メモのあとはとどまる
   - 受け入れ条件: 日本語の 2 行と貼り付けの項目、コメント欄の単体のテスト、E2E の 1 本。lld.md 9 章の 38 を全部の操作に広げる
6. **クリック**(`--blocked-by 5`。`tui.rs`、テスト、README)
   - 判断の画面のチェック、畳んだ見出し、PR の大きさの行、PR の URL。Issue の表示のコメントと節の見出し。描いたときに、
     画面の行と項目の対応を残す
   - 受け入れ条件: クリックの単体のテストと PTY の項目。ボタンのクリックで `task` が動かない。ボードはマウスの報告を受けないまま
7. **`$EDITOR` で書く(要るときだけ)**(`--blocked-by 6`。`tui.rs`、テスト、README)
   - 欄の外で `E` を押すと `$EDITOR` を開く。欄の文を一時ファイルで渡し、閉じたら欄に戻す(Lazygit を開くときと同じ受け渡し)
   - 受け入れ条件: 偽物のエディタが書いた文が欄に入り、ターミナルの状態が戻る。`$EDITOR` がないときは理由を出して何もしない
   - カード 5 の手の確かめで、どこかのターミナルで欄の IME が使えなかったときだけ作る(決まったこと 4)
8. **ターミナルと Rex の README**(`--blocked-by 6`。7 を作るなら `--blocked-by 6,7`。`rust/README.md`、`rex/README.md`、`gpui/README.md`、`CONTRIBUTING.md`)
   - 上の「Rex で開く」と「ターミナルごとの見込み」。手で確かめた結果を表に入れ、確かめていないものは「not tried」と書く。
     gpui/README.md と rex/README.md に「判断の画面は task-rs にもある」と 1 段落とリンク。CONTRIBUTING.md の表の `rust/` の説明を直し、
     `gpui/` の行を足す
   - 受け入れ条件: `rex split` の例が手で動いた記録が PR の本文にある。README のテスト(`test_brand` など、関係するもの)が通る

カード 5 のあとに、持ち主が task-rs の pre-release(`task-rs-v0.4.0`)を手で作ります(決まったこと 8)。

## HLD・LLD に入れる変更

- hld.md 3 章: 図の「入口と表示」に `task-rs(実験)` の箱。矢印は `cli` へ「人が y で確かめたとき task merge、start、send-back、comment」、
  `state` へ「board-cache、runs、events、readiness を読む」、`gh` へ「コメントと PR の大きさを読む(query だけ)」。表に task-rs の行
  (上の「変わる部品」の表)
- hld.md 9 章「表示」の行: 判断の操作の例に task-rs を足す
- lld.md 5 章: `state/task-rs/checks.json` と `state/task-rs/comments-*.json` の行(後者は今もあるのに書かれていない)
- lld.md 6 章: 2 つの task-rs が `checks.json` を同時に書いたとき、片方のチェックが消えうること(見た目だけ)
- lld.md 7 章: task-rs のコメントの query、`gh pr view`、操作のあとの `fetch()`、`task` の子プロセス(5 分、プロセスグループ)の行
- lld.md 9 章: 38(上の「守る約束」)
- design.md の決定事項: 「ボードを見て判断する画面を task-rs にも持たせる。操作は task を呼ぶだけ。見た目は task-gpui に近づける。
  task-gpui は残す」。理由は、別のアプリを開かずに作業するターミナルの中で判断したいこと、Rex の block の入力は 1 行だけで、
  ターミナルのプログラムなら Ghostty でも Rex でも iPad の SSH でも同じものが使えること。task-rs に Markdown の crate を
  足した理由(エージェントの Markdown を正しく読む、task-gpui と同じ読み方)も書く。決定事項 42 の「ターミナルや task-gpui に
  移らずに」は「task-rs や task-gpui に」に直す
- local-board.md: 先頭にこのメモへのリンク(task-rs が `task` を呼ぶようになった)。本文は当時の設計として残す

## ドキュメントとのずれ

- gpui/README.md の「Where each GPUI idea is」の表は、task-rs の Markdown を「Shown as raw text」と書く。コードの task-rs の
  reader は見出し、箇条書き、太字、コード、code block、表を描いている(rust/README.md もそう書く)。生のまま出るのは、引用、
  リンク、斜体、取り消し線と、ボードの Details の欄の digest のレポート
- CONTRIBUTING.md のリポジトリの表に `gpui/` の行がない。コードには `gpui/` がある
- CONTRIBUTING.md の表は `rust/` を「読むだけの一覧と TUI」と書く。今も `g`(Lazygit)と `o`(`task open`)は読むだけではない。
  カード 4 のあとはさらに外れる
- lld.md の 5 章と 7 章に、task-rs 自身のファイル(`state/task-rs/comments-*.json`)と呼び出し(`COMMENTS_QUERY`、`fetch()`)がない。
  hld.md にも task-rs、task-gpui、Rex の block の箱がない(9 章の「表示」の行だけ)
- local-board.md の表は TUI のキーを `s`(sync)と書く。コードは `f`(fetch)
- CI は `gpui/` の `cargo test` を動かさない。gpui/README.md は `cargo test` でテストがあると書くが、CI では確かめていない

## 決めてほしいこと

ありません。下の 3 つは持ち主が 2026-12-28 に決めました(「決まったこと」の 10 から 12)。
