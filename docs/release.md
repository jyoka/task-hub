# リリース

task-hub の変更は、1 コミットごとではなく 1 リリースごとに知らせます。利用者は、リリースノートを読めば
「何が変わったか」と「更新で何をすればよいか」がわかります。ここには、版の付け方、リリースの手順、
リリースノートの型を書きます。

リリースの一覧: https://github.com/jyoka/task-hub/releases

## 版の付け方

- 版は [semver](https://semver.org/lang/ja/)(`MAJOR.MINOR.PATCH`)です。
- 版は `bin/task` の `VERSION` に書きます。`task --version` で出る値です。本体は `bin/task_hub.py` ですが、版はランチャーの
  `bin/task` に置きます(前の版の `task update` が、ここを読むため。[lld.md の 1 章](architecture/lld.md#1-bintask-の構成))。
- タグは `v<VERSION>` です(`VERSION = "0.6.0"` なら `v0.6.0`)。**タグの名前と、そのタグのコミットの `VERSION` は
  必ず一致させます。** 一致しないと、`task --version` とリリースの一覧で版の名前が食い違います。
- 1.0.0 になるまでは、次のように上げます。

| 上げる桁 | いつ | 例 |
|---|---|---|
| MINOR(`0.6.0` → `0.7.0`) | 機能を足したとき。更新で利用者の作業が要るとき(設定、Project の欄、Kiro のコピーし直しなど) | 0.5 で Project に Base branch の欄が要るようになった |
| PATCH(`0.6.0` → `0.6.1`) | 直しだけで、更新で要る作業が `task update` だけのとき | 表示の崩れを直す |

**タグは消したり、付け替えたりしません。** 利用者の clone は、手元にあるタグを信じています。直したいときは、
直したコミットで次の版を出します。

かんたんセットアップ(Mac の `kiro/install.sh`、Windows の `windows\install.ps1`)も、このタグの版を入れます。
選ぶのは `v0.12.0` 以上で一番新しいものです([kiro-ide.md の 9 章](kiro-ide.md#9-配布する版を出す))。
タグを付けるとすぐ利用者に届くので、付ける前に 9 章の確認をします。

## リリースの手順

1. **VERSION を上げる PR を出して、マージします。** `bin/task` の `VERSION` を新しい版にします。
   リリースノートの下書き(下の型)を PR の本文に書いておくと、3 でそのまま使えます。
   2 つの README と docs が、この版の使い方と合っているかも確かめます(README のコマンドの表はテストが確かめます。
   構成は [CONTRIBUTING.md](../CONTRIBUTING.md#readme-の構成))。
   弱い PC で重くなっていないかを `python3 tests/bench.py` で測り、結果を PR の本文に貼ります
   ([benchmark.md](benchmark.md))。
   かんたんセットアップで入れた Mac で、[kiro-ide.md の 9 章](kiro-ide.md#9-配布する版を出す)の通しの確認をします。
   Windows は、下の「Windows を本物のボードで確かめる」のボタンを 1 回押し、成功を PR の本文に書きます。
   画面を見ないと分からないこと([windows.md の 10 章](windows.md#10-実機で確かめること要確認事項))は、
   Windows を毎日使う人に 10 分ほど試してもらいます。
2. **main にタグを付けて push します。** タグを付ける前に、main の `VERSION` が新しい版になっていることを確かめます。
   main の最後のコミットの `macos` と `windows` が緑であることも確かめます。docs だけの PR と `rust/` だけの PR は
   関係するテストだけでマージされ、全部のテストはマージした後の main で動くためです
   ([CONTRIBUTING.md の「docs だけの PR」](../CONTRIBUTING.md#docs-だけの-pr)と
   [「rust だけの PR」](../CONTRIBUTING.md#rust-だけの-pr))。

   ```
   git fetch origin
   git show origin/main:bin/task | grep '^VERSION'       # VERSION = "0.7.0" と出ること
   git tag -a v0.7.0 -m "v0.7.0" origin/main
   git push origin v0.7.0
   ```

3. **GitHub のリリースを作ります。** ノートは、下の型で書いたファイルから読みます。

   ```
   gh release create v0.7.0 -R jyoka/task-hub --verify-tag --title v0.7.0 --notes-file notes.md
   ```

   `--verify-tag` は、タグが GitHub にまだないときに止めるためのものです(付けないと、gh がその場で main に
   タグを作ります。2 で確かめたコミットと違うかもしれません)。

   リリースを出すと、GitHub Actions の `release`(`.github/workflows/release.yml`)が、そのタグの
   `kiro/board-extension` から `task-hub-board-<VERSION>.vsix` を作ってリリースに付けます(1〜2 分)。`task update` と
   インストーラは、これを Kiro と VS Code に入れ直します([kiro-ide.md の 10 章](kiro-ide.md#更新))。
   失敗したら、Actions → release → Run workflow でタグを入れて走らせ直します。手で走らせるときも、拡張のコードは
   そのタグのもので、作り方(`scripts/package.mjs`)は main のものを使うので、前のタグにも同じ名前で付けられます。
   「dry run」に印を付けると、作って確かめた `.vsix` をその実行の artifact に残すだけで、リリースは変えません
   (タグのほか、`main` のようなブランチでも試せます)。

   同じ `release` が、macOS(Apple Silicon)でそのタグの `gpui/` から task-gpui(実験)を作り、
   `task-gpui-aarch64-apple-darwin` としてリリースに付けます。Mac の人が Rust や Xcode なしで
   入れるためで、`task update` は入れません([gpui/README.md](../gpui/README.md#install-the-binary-mac))。
   「dry run」では、これもその実行の artifact に残すだけです。`gpui/` のない前のタグでは作らずに飛ばします。
4. **確かめます。**

   ```
   git ls-remote --tags origin 'v*'                      # v0.7.0 が出ること
   gh release view v0.7.0 -R jyoka/task-hub              # ノートが読めること。asset に task-hub-board-0.7.0.vsix と
                                                         # task-gpui-aarch64-apple-darwin があること
   ```

## task-rs を出す(実験)

task-rs(`rust/`)は、task-hub とは別の版とタグ(`task-rs-v<版>`)の pre-release で配ります。`task update` は入れません。
付けるバイナリは 2 つです。

| バイナリ | 対象 | 作る人 |
|---|---|---|
| `task-rs-aarch64-apple-darwin` | Apple シリコンの Mac | 持ち主が手で作る |
| `task-rs-x86_64-unknown-linux-musl` | Linux x86-64 | GitHub Actions の `task-rs-linux`(`.github/workflows/task-rs-linux.yml`) |

1. **版を上げる PR を出して、マージします。** `rust/Cargo.toml`、`rust/Cargo.lock`、`rust/README.md`(Mac の入れ方のタグと、
   `hello` の行の版)を直します。`rust/` が変わるので、PR で `task-rs-linux` が動きます。緑であることを確かめます。
2. **main の CI が緑になり、マージキューがそのマージを見終わるまで待ちます。** タグも公開もその後です。マージキューは、
   マージしたコミットの実行を全部読み、新しく赤くなったものがあれば取り消しの PR を作ってキューを止めます。公開で動く `release` と
   `task-rs-linux` も同じコミットの実行に入るので、見ている間に落ちると、版を上げた PR を取り消す PR ができます。

   ```
   git fetch origin
   sha=$(git rev-parse origin/main)                       # タグを付けるコミット
   git show "$sha:rust/Cargo.toml" | grep '^version'      # 新しい版が出ること
   gh run list -R jyoka/task-hub --commit "$sha" --json workflowName,status,conclusion
                                                          # macos と windows があり、全部 completed で success か skipped
   python3 -m json.tool ~/.local/state/task-hub/merge-queue.json
                                                          # 親のマシンで。watch に、sha がこのコミットのものと、空のものがないこと
   ```

   緑になっても、`watch` から消えるのは `task watch` の次の確認のときです。残っていれば待ちます。キューを使わずに
   マージしたときは `watch` に入りません。`macos` が cancelled なら、次のマージの実行に替わっています。`git fetch` から
   やり直し、新しい main のコミットで確かめます。
3. **Mac 用のバイナリを作ります。** 2 で確かめたコミットで、Apple シリコンの Mac で作ります。

   ```
   (cd rust && cargo build --release --locked)
   cp rust/target/release/task-rs task-rs-aarch64-apple-darwin
   ```

4. **タグと pre-release を作ります。** タグの版と `rust/Cargo.toml` の版は一致させます。違うと `task-rs-linux` が失敗し、
   Linux 用は付きません。

   ```
   git tag -a task-rs-v0.4.5 -m "task-rs v0.4.5" <2 で確かめたコミット>
   git push origin task-rs-v0.4.5
   gh release create task-rs-v0.4.5 -R jyoka/task-hub --verify-tag --prerelease \
     --title "task-rs v0.4.5 (実験)" --notes-file notes.md task-rs-aarch64-apple-darwin
   ```

   `--prerelease` は必ず付けます。付けないと、task-hub の最新のリリースとして出ます。
5. **Linux 用が付くのを待ちます。** 公開すると `task-rs-linux` がタグのコードから作り、テストが通ったものだけを付けます。
   Mac 用のバイナリには触りません。

   ```
   gh release view task-rs-v0.4.5 -R jyoka/task-hub --json assets -q '.assets[].name'    # 2 つ出ること
   ```

`task-rs-linux` が失敗したら、その実行の画面で Re-run failed jobs を押します。手で走らせるときは、`--ref` にタグを渡します。

```
gh workflow run task-rs-linux.yml -R jyoka/task-hub --ref task-rs-v0.4.5    # 作って、テストして、付ける
gh workflow run task-rs-linux.yml -R jyoka/task-hub --ref <ブランチ>          # 作って、テストするだけ。artifact に残る
```

- **`--ref` を省かないでください。** 省くと main で動きます。マージキューは main の実行の結果を読むためです。`task-rs-linux` は
  main では何もせずに飛ばしますが、ほかの workflow はそうではありません。
- `task-rs-v0.4.4` までのタグには、この workflow がありません。前の版には Linux 用を付けられないので、次の版から付きます。
- 公開すると `release` も動きます。`task-rs-v*` は task-hub のリリースのタグの形でないので、何も付けずに失敗します
  (v0.4.0 は failure、v0.4.1 から v0.4.4 は途中で cancelled)。task-rs の配布には影響しません。ただし、マージキューが
  そのコミットを見ている間に失敗すると、取り消しの PR ができます。手順 2 で待つのはこのためです。

## Windows を本物のボードで確かめる

Windows の PC を借りなくても、GitHub Actions の Windows で、本物の GitHub のボードのカードを 1 枚、PR まで進められます
(エージェントは代わりのもので、AI は使いません)。ふだんの push のたびのテスト(偽物の GitHub)に加えて、版を出す前に
1 回押します。

**はじめに 1 回だけ用意するもの**

1. 試験用のボード: 試験用の Project と、カードの Issue を作るリポジトリ、PR を出してよいリポジトリ(壊れても困らない
   もの。中身は空でかまいません)。Project の列と欄は [setup.md](setup.md#github-側の準備1-回だけ) のとおり
2. トークン: GitHub の Settings → Developer settings → Personal access tokens (classic) で、`repo` と `project` の
   権限のものを作ります
3. このリポジトリ(jyoka/task-hub)の Settings → Secrets and variables → Actions に入れます

   | 種類 | 名前 | 値の例 |
   |---|---|---|
   | Secret | `TASK_HUB_LIVE_TOKEN` | 2 のトークン |
   | Variable | `TASK_HUB_LIVE_PROJECT` | `you/3`(試験用の Project) |
   | Variable | `TASK_HUB_LIVE_ISSUES` | `you/task-sandbox` |
   | Variable | `TASK_HUB_LIVE_REPO` | `you/task-sandbox`(PR を出す先) |

**押すとき**: GitHub の Actions → windows → Run workflow で、「live」に印を付けて Run workflow を押します。
`live` のジョブが緑なら成功です。カードを 1 枚作って PR まで進め、終わると PR を閉じてブランチを消し、カードを Done にします。
ふだんのテスト(`test`)と、管理者でないユーザーでのテスト(`standard-user`)も、同じときに全部動きます。

## リリースノートの型

読むのは task-hub の利用者です。コードの説明ではなく、利用者から見た変化を書きます。

```markdown
## 変わったこと

- <利用者から見た変化。1 行に 1 つ。関係する PR の番号を添える(#12)>

## 更新で要る作業

いつもの更新(`task update`。docs/setup.md の「インストール」)に加えて:

- <この版だけで要る作業。なければ「なし」と書く>
```

「更新で要る作業」には、次のようなものを書きます。

- Kiro IDE のフックとワークフローの定義を新しく入れること(新しい定義が増えたとき。入っている定義のコピーし直しは
  `task update` が行うので書かなくてよい。[setup.md](setup.md#インストール))
- Project の欄の追加や変更(例: 0.5 の Base branch)
- `config.ini` の設定の追加や変更
- launchd の plist の書き換えと登録し直し(plist に書く中身が変わったとき。[setup.md](setup.md#launchd-で常駐させるターミナルを開いておかない))
- スキルのリンクの追加(`skills/` に新しいスキルが増えたとき)

Kiro の拡張の入れ直しは書きません。`task update` が入れ直します([kiro-ide.md の 10 章](kiro-ide.md#更新))。
