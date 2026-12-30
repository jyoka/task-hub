# AGENTS.md

このリポジトリ(task-hub)で作業するエージェントへの案内です。人向けの決まりは [CONTRIBUTING.md](CONTRIBUTING.md)
にあり、ここはその入口です。食い違ったら CONTRIBUTING.md が正です。

task-hub を使いはじめるために、このリポジトリを開いて「セットアップして」と頼まれたときは、開発ではありません。
[.kiro/steering/setup.md](.kiro/steering/setup.md) の手順に従います。

## まず読むもの

| 知りたいこと | 読むもの |
|---|---|
| 全体の部品とデータの流れ | [docs/architecture/hld.md](docs/architecture/hld.md) |
| 関数、プロセス、ファイル、外部の呼び出し、守る約束 | [docs/architecture/lld.md](docs/architecture/lld.md) |
| なぜこの作りなのか | [docs/design.md](docs/design.md) の「決定事項」、[docs/lessons.md](docs/lessons.md) |
| 機能を足す前の設計 | [docs/architecture/feature-design.md](docs/architecture/feature-design.md)(Claude Code なら `system-designer` エージェント) |

## 書き方

- `bin/task`(ランチャー)と `bin/task_hub.py`(本体)のコード、コメント、コマンドの出力は英語。周りのコードに合わせる。Python 3.10 以上の標準ライブラリだけ
- README は英語の `README.md` と日本語の `README.ja.md` の 2 つで、同じ PR で両方を直す。`docs/` は日本語。書き方は [CONTRIBUTING.md の「README と docs の書き方」](CONTRIBUTING.md#readme-と-docs-の書き方)
- README の構成は決まっている([CONTRIBUTING.md の「README の構成」](CONTRIBUTING.md#readme-の構成))。詳しいことは
  README に足さず、docs に置いてリンクする
- 使い方が変わる変更は、同じ PR で README と関係する docs も直す。部品、流れ、ファイル、外部の呼び出しが変わるなら
  `docs/architecture/` の HLD と LLD も直す

## 確かめ方

```sh
python3 tests/run.py <名前の一部>          # 一部だけ(待たない)
python3 tests/fast.py <名前の一部>         # 同じテストを少ない CPU で(試し中。docs/fast-tests.md)
claude plugin test claude/task-board       # Claude Code の mod
(cd kiro/board-extension && npm test)      # Kiro の拡張
(cd durable && npm test)                   # B の実行役(実験。先に npm ci --ignore-scripts)
```

作業中は変えたところに関係する短いテストだけを手元で動かす。
全部のテストは GitHub Actions の `macos` で動かす(PR、main への push、手動実行)。
docs だけの PR では docs を読むテストだけを、`rust/` だけの PR では task-rs と docs のテストだけを動かす
(線と足し方は CONTRIBUTING.md の「docs だけの PR」と「rust だけの PR」)。
手元の Mac では、頼まれない限り全部のテストや Rust のビルドを動かさない。
CI のログは `macos-test-evidence` から読む。詳しくは CONTRIBUTING.md の「テスト」。
テストは低い優先度で動き、並べる数は `-j 4` のように変えられる。

不具合は、利用者から見た動きを再現するテストを先に書いてから直す。

## してはいけないこと

- 引数なしの `task`、`task watch`、`task start` を本物のボードに向けて動かさない(Ready のカードが始まる)。
  確かめるのはテストの偽物の GitHub で行う。本物で読むだけなら `task list`
- `~/.local/lib/task-hub`(動かす用の clone)を編集しない。作業はこのリポジトリのブランチで行う
- `rust/` は別の実験(task-rs)。頼まれない限り触らない。`bin/task` と `bin/task_hub.py` は Python 標準ライブラリだけのまま。
  task-rs は手元のファイルの形式(`board-cache.json` など)を読むので、形式を変えたら `rust/` も合わせる
