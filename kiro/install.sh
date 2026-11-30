#!/bin/sh
# kiro/install.sh: sets up task-hub on a Mac without admin rights (docs/kiro-ide.md, "インストーラが行うこと").
#   sh kiro/install.sh [--with-launchd] [--start-launchd] [--ref <branch or tag>]
# --with-launchd: also put the launchd plist that keeps `task watch` running (stage 10). It is only started with
# --start-launchd (which implies --with-launchd), after the user said yes.
# --ref: for developers, the version of task-hub to put in ~/.local/lib/task-hub (say main or v0.12.0), this run only.
# Without it, a new clone is on the newest release tag v<MAJOR>.<MINOR>.<PATCH> from v0.12.0 (docs/release.md),
# else on the default branch (stage 6).
# Each stage checks whether it is already done and skips it, so running this again is always safe.
# Everything goes under $HOME. What this script put there is recorded in
# ~/.local/state/task-hub/install-manifest.json, for the uninstaller (kiro/uninstall.sh). At the end it runs
# kiro/doctor.sh, which can also be run by itself at any time.
# For tests: TASK_INSTALL_GITHUB replaces https://github.com (release downloads, the reachability check),
# TASK_INSTALL_REPO the URL that task-hub is cloned from, TASK_INSTALL_KIRO_CLI https://prod.download.cli.kiro.dev,
# TASK_INSTALL_APPLICATIONS /Applications (where an installed Kiro CLI.app is looked for).
set -u

GITHUB=${TASK_INSTALL_GITHUB:-https://github.com}
BIN_DIR=$HOME/.local/bin
LIB_DIR=$HOME/.local/lib/task-hub
STATE_DIR=$HOME/.local/state/task-hub
MANIFEST=$STATE_DIR/install-manifest.json
ZPROFILE_LINE='export PATH="$HOME/.local/bin:$PATH"'
CONFIG=$HOME/.config/task-hub/config.ini
KIRO_CLI_DOWNLOAD=${TASK_INSTALL_KIRO_CLI:-https://prod.download.cli.kiro.dev}
KIRO_CLI_APP="$HOME/Applications/Kiro CLI.app"  # where this script puts Kiro CLI when there is none
KIRO_CLI_BIN="Contents/MacOS/kiro-cli"  # in the app
KIRO_CLI_TEAM=94KV3E626L  # AMZN Mobile LLC, who signs Kiro CLI.app (and Kiro.app)
KIRO_DIR=$HOME/.kiro
LAUNCHD_LABEL=com.task-hub.watch
PLIST=$HOME/Library/LaunchAgents/$LAUNCHD_LABEL.plist
# Slack triage (docs/slack-triage.md): the key ⌃⌥S, waited for by a small agent of launchd
ST_LABEL=com.task-hub.slack-triage
ST_PLIST=$HOME/Library/LaunchAgents/$ST_LABEL.plist
ST_CONFIG=$HOME/.config/task-hub/slack-triage.json
ST_STATUS=$HOME/.local/state/task-hub/slack-triage-hotkey.status
KEYCHAIN_SERVICE=task-hub-kiro-api-key  # docs/kiro-ide.md, section 6
MARK='task-hub: made by kiro/install.sh'
# The stages, in order. Each is a function stage_<name>.
# The logins come before task_hub: task-hub's repo is private, and git clones it with gh's login.
STAGES="prereq python gh kiro_cli gh_login kiro_login task_hub board config kiro launchd slack_triage"
# What the manifest records: "python" (the one ~/.local/bin/task uses) and, under "installed", what this script
# put there (only that: an existing gh or Python is used, not recorded). Shell variable M_<key>, "_" for "-".
MANIFEST_KEYS="uv uv_python gh git_credential kiro_cli kiro_cli_app task_hub task zprofile config kiro_skill_task
  kiro_skill_chief kiro_steering kiro_hook kiro_workflow kiro_settings launchd slack_triage slack_triage_launchd"
COPY_KEYS="kiro_hook kiro_workflow"  # fingerprints of copies this installer owns, before updating or removing them

here=$(cd "$(dirname "$0")/.." && pwd)
orig_path=$PATH
PATH=$BIN_DIR:$PATH  # finds what an earlier run put there
export PATH
changed= todo=  # todo: what is left to do by hand, said on the last line
restart=  # stage 9 changed what Kiro reads when it starts
mounted=  # the Kiro CLI disk image, while it is attached

say() { printf '%s\n' "$*"; }
tilde() { case $1 in "$HOME"/*) printf '~/%s' "${1#"$HOME"/}" ;; *) printf '%s' "$1" ;; esac; }
ok() { say "$label: $1${2:+($2)}"; }  # $1: 済み / 入れました ..., $2: details
die() {  # $1: what went wrong, $2: the one thing to do next
  say "$label: 止まりました。$1"
  say "次にすること: $2"
  exit 1
}

json() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
shquote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }

load_manifest() {
  M_python= M_kiro_cli_target=
  for k in $MANIFEST_KEYS; do eval "M_$k="; done
  for k in $COPY_KEYS; do eval "H_$k="; done
  [ -f "$MANIFEST" ] || return 0
  M_python=$(plutil -extract python raw -o - "$MANIFEST" 2>/dev/null) || M_python=
  M_kiro_cli_target=$(plutil -extract kiro-cli-target raw -o - "$MANIFEST" 2>/dev/null) || M_kiro_cli_target=
  for k in $MANIFEST_KEYS; do
    v=$(plutil -extract "installed.$(printf %s "$k" | tr _ -)" raw -o - "$MANIFEST" 2>/dev/null) || v=
    eval "M_$k=\$v"
  done
  for k in $COPY_KEYS; do
    v=$(plutil -extract "sha256.$(printf %s "$k" | tr _ -)" raw -o - "$MANIFEST" 2>/dev/null) || v=
    eval "H_$k=\$v"
  done
}

write_manifest() {
  {
    printf '{\n  "version": 1,\n'
    [ -n "$M_python" ] && printf '  "python": "%s",\n' "$(json "$M_python")"
    [ -n "$M_kiro_cli_target" ] && printf '  "kiro-cli-target": "%s",\n' "$(json "$M_kiro_cli_target")"
    printf '  "installed": {'
    sep=
    for k in $MANIFEST_KEYS; do
      eval "v=\$M_$k"
      [ -n "$v" ] || continue
      printf '%s\n    "%s": "%s"' "$sep" "$(printf %s "$k" | tr _ -)" "$(json "$v")"
      sep=,
    done
    printf '\n  },\n  "sha256": {'
    sep=
    for k in $COPY_KEYS; do
      eval "v=\$H_$k"
      [ -n "$v" ] || continue
      printf '%s\n    "%s": "%s"' "$sep" "$(printf %s "$k" | tr _ -)" "$v"
      sep=,
    done
    printf '\n  }\n}\n'
  } > "$MANIFEST.tmp" && mv -f "$MANIFEST.tmp" "$MANIFEST" || die "$(tilde "$MANIFEST") を書けませんでした" \
    "ホームの空き容量と権限を確かめて、もう一度実行してください"
}

fetch() {  # $1: URL, $2: file
  curl -fsSL --retry 2 --connect-timeout 20 --max-time 900 -o "$2" "$1" \
    || die "ダウンロードできませんでした: $1" "ネットワーク(VPN、プロキシ)を確かめて、もう一度実行してください"
}

latest_tag() {  # $1: owner/repo. Sets TAG from where releases/latest redirects to (no API calls)
  url=$(curl -fsSIL --connect-timeout 20 --max-time 60 -o /dev/null -w '%{url_effective}' "$GITHUB/$1/releases/latest") || url=
  case $url in
    */releases/tag/?*) TAG=${url##*/} ;;
    *) die "$1 の最新の版を調べられませんでした" "ネットワーク(VPN、プロキシ)を確かめて、もう一度実行してください" ;;
  esac
}

verify() {  # $1: downloaded file, $2: checksum list ("<sha256>  <name>" lines). Stops unless they match
  name=${1##*/}
  line=$(awk -v n="$name" '{ f = $2; sub(/^\*/, "", f) } f == n { print; exit }' "$2")
  if [ -z "$line" ] || ! (cd "$(dirname "$1")" && printf '%s\n' "$line" | shasum -a 256 -c -s); then
    got=$(shasum -a 256 "$1" | awk '{ print $1 }')
    die "$name のチェックサムが合いません(一覧: ${line%% *}、実際: $got)。入れていません" \
      "時間をおいてもう一度実行してください。続くときは task-hub の担当者に知らせてください"
  fi
}

install_bin() {  # $1: file -> $BIN_DIR/$2, replaced in one step
  mkdir -p "$BIN_DIR" && cp "$1" "$BIN_DIR/.$2.tmp" && chmod 755 "$BIN_DIR/.$2.tmp" \
    && mv -f "$BIN_DIR/.$2.tmp" "$BIN_DIR/$2" \
    || die "$(tilde "$BIN_DIR/$2") に置けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
}

python_ok() { [ -n "$1" ] && [ "$1" != /usr/bin/python3 ] && [ -x "$1" ] \
  && "$1" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; }

# --- stages ---

stage_prereq() {
  label="1. 前提の確認"
  [ "$(uname -s)" = Darwin ] || die "macOS 用です(この OS: $(uname -s))" "docs/setup.md の手順で手作業で入れてください"
  case $(uname -m) in
    arm64) ARCH=arm64 ;;
    x86_64) ARCH=x86_64 ;;
    *) die "この CPU($(uname -m))には対応していません" "docs/setup.md の手順で手作業で入れてください" ;;
  esac
  # git: /usr/bin/git is a shim that opens the "install the developer tools" dialog when they are missing, so
  # look for the real one where xcode-select says the tools are, without running the shim.
  dev=$(xcode-select -p 2>/dev/null) || dev=
  if [ -z "$dev" ] || [ ! -x "$dev/usr/bin/git" ]; then
    say "$label: 止まりました。git がありません(Xcode の Command Line Tools が入っていません)。"
    say "情シスへの依頼文:"
    say "  task-hub(業務ツール)を使うため、この Mac に Xcode の Command Line Tools を入れてください"
    say "  (ターミナルで xcode-select --install。管理者権限が要る場合があります)。"
    say "  macOS $(sw_vers -productVersion 2>/dev/null)、CPU ${ARCH}、ユーザー $(id -un)"
    say "次にすること: 上の依頼文を情シスに送り、入ったらもう一度実行してください"
    exit 1
  fi
  GIT=$dev/usr/bin/git
  # Proxy: curl, git, gh, and uv read HTTPS_PROXY but not the system settings, so copy it from there.
  # A PAC file cannot be read; that only matters if GitHub is unreachable without it (below).
  # SSL_CERT_FILE is never set: gh would stop using the keychain.
  proxy= pac=
  if [ -z "${HTTPS_PROXY:-}${https_proxy:-}" ]; then
    sc=$(scutil --proxy 2>/dev/null)
    sc_get() { printf '%s\n' "$sc" | sed -n "s/^ *$1 : //p" | head -n 1; }
    if [ "$(sc_get HTTPSEnable)" = 1 ] && [ -n "$(sc_get HTTPSProxy)" ]; then
      port=$(sc_get HTTPSPort)
      HTTPS_PROXY=http://$(sc_get HTTPSProxy)${port:+:$port}
      export HTTPS_PROXY
      proxy=$HTTPS_PROXY
    elif [ "$(sc_get ProxyAutoConfigEnable)" = 1 ]; then
      pac=1
    fi
  fi
  if ! curl -fsSI --connect-timeout 20 --max-time 60 -o /dev/null "$GITHUB"; then
    if [ -n "$pac" ]; then
      die "GitHub に届きません。この Mac は自動プロキシ設定(PAC)を使っていて、インストーラはそれを読めません" \
        "情シスにプロキシのホストとポートを聞き、HTTPS_PROXY=http://ホスト:ポート sh kiro/install.sh で実行してください"
    fi
    die "GitHub($GITHUB)に届きません${proxy:+(プロキシ $proxy)}" "ネットワーク(VPN、プロキシ)を確かめて、もう一度実行してください"
  fi
  ok 済み "macOS ${ARCH}、git、GitHub に接続${proxy:+、プロキシ $proxy}"
}

stage_python() {
  label="2. Python"
  # The one an earlier run chose, if it still works: ~/.local/bin/task keeps running the same Python.
  if python_ok "$M_python"; then
    PY=$M_python
    ok 済み "$(tilde "$PY")"
    return
  fi
  for name in python3.13 python3.12 python3.11 python3.10 python3; do
    p=$(command -v "$name" 2>/dev/null) || continue
    if python_ok "$p"; then  # never /usr/bin/python3: 3.9, or the developer tools dialog
      PY=$p M_python=$p
      write_manifest
      ok "済み" "$(tilde "$PY") を使います"
      return
    fi
  done
  # None: get uv (a single binary) and let it fetch Python into the home folder.
  # Not uv's install script: it skips the checksum when sha256sum is missing, as it is on macOS.
  uv=$(command -v uv 2>/dev/null) || uv=
  if [ -z "$uv" ]; then
    say "$label: uv を取っています…"
    case $ARCH in arm64) triple=aarch64-apple-darwin ;; *) triple=x86_64-apple-darwin ;; esac
    latest_tag astral-sh/uv
    asset=uv-$triple.tar.gz
    fetch "$GITHUB/astral-sh/uv/releases/download/$TAG/$asset" "$work/$asset"
    fetch "$GITHUB/astral-sh/uv/releases/download/$TAG/$asset.sha256" "$work/$asset.sha256"
    verify "$work/$asset" "$work/$asset.sha256"
    tar -xzf "$work/$asset" -C "$work" || die "$asset を展開できませんでした" "もう一度実行してください"
    install_bin "$work/uv-$triple/uv" uv
    uv=$BIN_DIR/uv M_uv=$BIN_DIR/uv
    write_manifest
  fi
  # one of uv's own already (uv before 0.8 puts none on PATH as python3.12): used, but not recorded, so the
  # uninstaller never removes a Python the user's virtualenvs are built on. --system: not an active virtualenv's
  had=
  "$uv" python find --python-preference only-managed --system 3.12 >/dev/null 2>&1 && had=1
  say "$label: uv で Python 3.12 を取っています…"
  # UV_SYSTEM_CERTS: trust the keychain (a company's SSL inspection root), not only uv's own list.
  if ! UV_SYSTEM_CERTS=1 UV_PYTHON_BIN_DIR=$BIN_DIR "$uv" python install 3.12 >"$work/uv.log" 2>&1; then
    die "uv で Python を入れられませんでした($(tail -n 1 "$work/uv.log"))" \
      "ネットワーク(releases.astral.sh に届くか)を確かめて、もう一度実行してください"
  fi
  [ -n "$had" ] || { M_uv_python=3.12; write_manifest; }  # now: the next run would find it as had
  python_ok "$BIN_DIR/python3.12" || die "入れた Python($(tilde "$BIN_DIR/python3.12"))が動きません" \
    "もう一度実行してください。続くときは task-hub の担当者に知らせてください"
  PY=$BIN_DIR/python3.12 M_python=$BIN_DIR/python3.12
  write_manifest
  changed=1
  ok 入れました "uv で Python 3.12、$(tilde "$PY")"
}

stage_gh() {
  label="3. gh"
  if gh=$(command -v gh 2>/dev/null) && "$gh" --version >/dev/null 2>&1; then
    ok 済み "$(tilde "$gh")"
    return
  fi
  say "$label: GitHub CLI を取っています…"
  latest_tag cli/cli
  ver=${TAG#v}
  case $ARCH in arm64) a=arm64 ;; *) a=amd64 ;; esac
  dir=gh_${ver}_macOS_$a
  sums=gh_${ver}_checksums.txt
  fetch "$GITHUB/cli/cli/releases/download/$TAG/$dir.zip" "$work/$dir.zip"
  fetch "$GITHUB/cli/cli/releases/download/$TAG/$sums" "$work/$sums"
  verify "$work/$dir.zip" "$work/$sums"
  unzip -q -o "$work/$dir.zip" -d "$work" || die "$dir.zip を展開できませんでした" "もう一度実行してください"
  install_bin "$work/$dir/bin/gh" gh
  M_gh=$BIN_DIR/gh
  write_manifest
  "$BIN_DIR/gh" --version >/dev/null 2>&1 || die "入れた gh が動きません" \
    "情シスに、ホームの下に置いた実行ファイルを止めていないか確かめてください"
  changed=1
  ok 入れました "gh ${ver}、$(tilde "$BIN_DIR/gh")"
}

runs() { [ -x "$1" ] && "$1" --version >/dev/null 2>&1; }

stage_kiro_cli() {
  label="4. kiro-cli"
  link=$BIN_DIR/kiro-cli
  if runs "$link"; then
    ok 済み "$(tilde "$link")"
    return
  fi
  if [ -e "$link" ] && [ ! -L "$link" ]; then
    die "$(tilde "$link") がありますが、動きません" "それを消すか移してから、もう一度実行してください"
  fi
  if [ -L "$link" ] && { [ "$M_kiro_cli" != "$link" ] || [ -z "$M_kiro_cli_target" ] \
    || [ "$(readlink "$link")" != "$M_kiro_cli_target" ]; }; then
    die "$(tilde "$link") のリンク先をこのインストーラのものと確認できないので書き換えていません" \
      "リンク先を確かめて別の場所に移してから、もう一度実行してください"
  fi
  # One there already (a link left in ~/.local/bin that no longer works is skipped by command -v, or replaced)
  found=
  for k in "$(command -v kiro-cli 2>/dev/null)" "${TASK_INSTALL_APPLICATIONS:-/Applications}/Kiro CLI.app/$KIRO_CLI_BIN" \
    "$KIRO_CLI_APP/$KIRO_CLI_BIN"; do
    if [ -n "$k" ] && [ "$k" != "$link" ] && runs "$k"; then
      found=$k
      break
    fi
  done
  how=リンクしました
  if [ -z "$found" ]; then
    # The official install script copies the app to /Applications, which needs admin rights. This does what it
    # does, but into ~/Applications: the disk image from the official manifest, checked with its sha256.
    say "$label: Kiro CLI を取っています(公式の手順ではありません: 公式のスクリプトは管理者権限の要る /Applications に入れるため)…"
    fetch "$KIRO_CLI_DOWNLOAD/stable/latest/manifest.json" "$work/kiro-manifest.json"
    info=$("$PY" -c 'import json, sys, urllib.parse
p = next(p for p in json.load(open(sys.argv[1]))["packages"] if p["os"] == "macos" and p["fileType"] == "dmg")
print(urllib.parse.quote(p["download"]), p["sha256"], sep="\n")' "$work/kiro-manifest.json" 2>/dev/null) \
      || die "Kiro CLI の一覧(manifest.json)に macOS 用の DMG がありません" "時間をおいてもう一度実行してください。続くときは task-hub の担当者に知らせてください"
    dl=$(printf '%s\n' "$info" | sed -n 1p) sum=$(printf '%s\n' "$info" | sed -n 2p)
    dmg=$work/kiro-cli.dmg
    fetch "$KIRO_CLI_DOWNLOAD/stable/$dl" "$dmg"
    got=$(shasum -a 256 "$dmg" | awk '{ print $1 }')
    [ "$got" = "$sum" ] || die "Kiro CLI の DMG のチェックサムが合いません(一覧: ${sum}、実際: ${got})。入れていません" \
      "時間をおいてもう一度実行してください。続くときは task-hub の担当者に知らせてください"
    mkdir -p "$work/kiro-dmg"
    hdiutil attach -readonly -nobrowse -noautoopen -mountpoint "$work/kiro-dmg" "$dmg" >"$work/hdiutil.log" 2>&1 \
      || die "Kiro CLI の DMG を開けませんでした($(tail -n 1 "$work/hdiutil.log"))。入れていません" \
        "情シスに、Kiro CLI を /Applications に入れてもらってから、もう一度実行してください"
    mounted=$work/kiro-dmg
    app=$mounted/Kiro\ CLI.app
    if ! codesign --verify --deep --strict "$app" >"$work/codesign.log" 2>&1 \
      || ! codesign --verify -R="anchor apple generic and certificate leaf[subject.OU] = \"$KIRO_CLI_TEAM\"" \
        "$app/$KIRO_CLI_BIN" >>"$work/codesign.log" 2>&1; then
      die "Kiro CLI の署名を確かめられませんでした($(tail -n 1 "$work/codesign.log"))。入れていません" \
        "時間をおいてもう一度実行してください。続くときは task-hub の担当者に知らせてください"
    fi
    tmp=$HOME/Applications/.Kiro\ CLI.app.tmp
    rm -rf "$tmp"
    mkdir -p "$HOME/Applications" && ditto "$app" "$tmp" && rm -rf "$KIRO_CLI_APP" && mv "$tmp" "$KIRO_CLI_APP" \
      || die "$(tilde "$KIRO_CLI_APP") に置けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
    hdiutil detach -quiet "$mounted" >/dev/null 2>&1
    mounted=
    M_kiro_cli_app=$KIRO_CLI_APP
    write_manifest
    found=$KIRO_CLI_APP/$KIRO_CLI_BIN
    runs "$found" || die "入れた kiro-cli が動きません" "情シスに、ホームの下に置いたアプリを止めていないか確かめてください"
    how="入れました"
  fi
  mkdir -p "$BIN_DIR" && ln -sfn "$found" "$link" \
    || die "$(tilde "$link") を作れませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
  M_kiro_cli=$link M_kiro_cli_target=$found
  write_manifest
  changed=1
  if [ "$how" = 入れました ]; then
    ok "$how" "$(tilde "$KIRO_CLI_APP")、$(tilde "$link")。公式の手順ではありません"
  else
    ok "$how" "$(tilde "$link") → $(tilde "$found")"
  fi
}

gh_user() {  # sets GH_USER and GH_SCOPES from the token gh uses; fails when gh is not logged in
  r=$(gh api -i user 2>/dev/null) || return 1
  GH_SCOPES=$(printf '%s\n' "$r" | tr -d '\r' | grep -i '^x-oauth-scopes:' | sed 's/^[^:]*: *//' | head -n 1)
  GH_USER=$(printf '%s\n' "$r" | sed -n 's/^{"login":"\([^"]*\)".*/\1/p' | head -n 1)  # the body starts with it
  [ -n "$GH_USER" ]
}

# gh is git's credential helper for GitHub (`gh auth setup-git`): git can read the private repos the login can
git_uses_gh() { "$GIT" config --global --get-all credential.https://github.com.helper 2>/dev/null | grep -q 'auth git-credential'; }
# git asks this installer's gh for the login: kiro/uninstall.sh takes that away with it
save_git_credential() {
  [ -n "$M_gh" ] && [ "$M_git_credential" != "$M_gh" ] || return 0
  M_git_credential=$M_gh
  write_manifest
}

open_terminal() {  # $1: file name, rest: the command. Writes it to a .command file and opens that in Terminal
  file=$STATE_DIR/$1
  shift
  command_tmp=$(mktemp "$STATE_DIR/.login.XXXXXX") \
    || die "ログイン用の一時ファイルを作れませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
  (
    umask 077
    { printf '#!/bin/sh\n# task-hub: made by kiro/install.sh. Runs this in a Terminal window, where it can ask its questions.\n'
    printf '/bin/rm -f "$0"\n'
    # Terminal has its own environment. Preserve network/config settings, including the proxy from scutil.
    # Values may contain credentials: the temporary file is private, and the command removes itself on start.
    for name in HTTPS_PROXY https_proxy HTTP_PROXY http_proxy ALL_PROXY all_proxy NO_PROXY no_proxy \
      GH_CONFIG_DIR SSL_CERT_FILE SSL_CERT_DIR; do
      eval "present=\${$name+x} value=\${$name-}"
      [ -z "$present" ] || printf 'export %s=%s\n' "$name" "$(shquote "$value")"
    done
    sep=
    for a in "$@"; do printf '%s%s' "$sep" "$(shquote "$a")"; sep=' '; done
    printf '\necho\necho "終わったら、このウィンドウを閉じて、もう一度 kiro/install.sh を実行してください"\n'
    } > "$command_tmp" && chmod 700 "$command_tmp" && mv -f "$command_tmp" "$file"
  ) \
    || die "$(tilde "$file") を書けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
  open "$file" >/dev/null 2>&1 || die "ターミナルを開けませんでした" "Finder で $(tilde "$file") をダブルクリックして進め、終わったらもう一度実行してください"
}

stage_gh_login() {
  label="5. GitHub のログイン"
  GH_USER= GH_SCOPES=
  if gh_user && case ", $GH_SCOPES," in *", project,"*) true ;; *) false ;; esac; then
    rm -f "$STATE_DIR/gh-login.command"
    # git (task-hub's clones and pushes) uses the same login; non-interactive `gh auth login` does not set that up
    if git_uses_gh; then
      save_git_credential  # set up by an earlier version, which did not record it
      ok 済み "$GH_USER"
      return
    fi
    gh auth setup-git -h github.com >"$work/gh.log" 2>&1 \
      || die "git に GitHub のログインを設定できませんでした($(tail -n 1 "$work/gh.log"))" "もう一度実行してください"
    save_git_credential
    changed=1
    ok 設定しました "${GH_USER}、git も gh のログインを使います"
    return
  fi
  if [ -n "$GH_USER" ]; then
    set -- auth refresh -h github.com -s project
    need="Projects の権限(project)が要ります"
  else
    set -- auth login --web -s project -h github.com -p https
    need="GitHub にログインしていません"
  fi
  if [ -n "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ]; then  # gh refuses to log in while one is set
    die "${need}。環境変数 GH_TOKEN(または GITHUB_TOKEN)があるので、gh ではログインできません" \
      "その環境変数を外すか、project の権限があるトークンにしてから、もう一度実行してください"
  fi
  gh=$(command -v gh)
  open_terminal gh-login.command "$gh" "$@"
  die "${need}。開いたターミナルで、案内に沿ってブラウザで承認してください" "承認が終わったら、もう一度実行してください"
}

stage_kiro_login() {
  label="5. kiro-cli のログイン"
  if ! kiro=$(command -v kiro-cli 2>/dev/null); then
    ok 飛ばしました "kiro-cli が見つかりません。Kiro IDE だけで使う範囲は進めます"
    return
  fi
  if "$kiro" whoami </dev/null >/dev/null 2>&1; then
    rm -f "$STATE_DIR/kiro-login.command"
    ok 済み
    return
  fi
  # kiro-cli login first asks how to log in, in a menu that needs a terminal.
  open_terminal kiro-login.command "$kiro" login
  die "kiro-cli にログインしていません。開いたターミナルで、ログインの方法を選んでブラウザで承認してください" \
    "ログインが終わったら、もう一度実行してください"
}

g() { "$GIT" -C "$LIB_DIR" "$@"; }  # git in the clone
# of tag names, the newest release v<MAJOR>.<MINOR>.<PATCH> from v0.12.0, the first the easy setup installs (the ones
# before it lack what this installer puts in place); numbers compared as numbers
release_newest() {
  grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sed 's/^v//' | awk -F. '$1 > 0 || $2 >= 12' \
    | sort -t . -k 1,1n -k 2,2n -k 3,3n | tail -n 1 | sed 's/^./v&/'
}
clone_version() {  # the release tag the clone is on, else its branch and commit (or tag, or commit)
  if b=$(g symbolic-ref -q --short HEAD); then printf '%s %s' "$b" "$(g rev-parse --short HEAD)"; return; fi
  t=$(g tag --points-at HEAD | release_newest)
  [ -n "$t" ] || t=$(g describe --tags --exact-match HEAD 2>/dev/null) || t=$(g rev-parse --short HEAD)
  printf '%s' "$t"
}
switch_to() {  # $1: a tag or a branch of origin, already fetched. The copy there still works if it fails
  if g rev-parse -q --verify "refs/tags/$1" >/dev/null; then
    g checkout -q --detach "refs/tags/$1" >"$work/git.log" 2>&1
  elif g rev-parse -q --verify "refs/remotes/origin/$1" >/dev/null; then
    g checkout -q "$1" >"$work/git.log" 2>&1 && g pull --ff-only -q >"$work/git.log" 2>&1
  else
    die "$1 という版(ブランチかタグ)がありません" "--ref の名前を確かめて、もう一度実行してください"
  fi || say "$label: $1 に切り替えられませんでした($(tail -n 1 "$work/git.log"))。今の版のまま進めます"
}

remember_legacy_copies() {  # identify old manifest-owned copies against the old clone, before its update
  saved=
  for k in $COPY_KEYS; do
    eval "owned=\$M_$k hash=\$H_$k"
    [ -n "$owned" ] && [ -z "$hash" ] && [ -f "$owned" ] && [ ! -L "$owned" ] || continue
    case $k in
      kiro_hook) source=$LIB_DIR/kiro/hooks/task-hub-events.json ;;
      kiro_workflow) source=$LIB_DIR/kiro/workflows/task-hub-events.workflow.json ;;
    esac
    cmp -s "$owned" "$source" || continue
    hash=$(shasum -a 256 "$owned" | awk '{ print $1 }')
    eval "H_$k=\$hash"
    saved=1
  done
  [ -z "$saved" ] || write_manifest
}

stage_task_hub() {
  label="6. task-hub 本体"
  did=
  export GIT_TERMINAL_PROMPT=0  # fail instead of waiting for a password nobody can type
  if [ -d "$LIB_DIR/.git" ]; then
    remember_legacy_copies
    before=$(clone_version)
    branch=$(g symbolic-ref -q --short HEAD) || branch=
    # The installer's clone (in the manifest, or not on a branch) follows the newest release. A clone on a branch
    # that someone made by hand (a developer's, following main) is only pulled, as before.
    if [ -z "$ref" ] && [ -z "$M_task_hub" ] && [ -n "$branch" ]; then
      g pull --ff-only -q >"$work/git.log" 2>&1 \
        || say "$label: $(tilde "$LIB_DIR") を更新できませんでした($(tail -n 1 "$work/git.log"))。今の版のまま進めます"
    elif ! g fetch -q --tags >"$work/git.log" 2>&1; then  # the copy there still works: go on with it
      say "$label: $(tilde "$LIB_DIR") を更新できませんでした($(tail -n 1 "$work/git.log"))。今の版のまま進めます"
    elif [ -n "$ref" ]; then
      switch_to "$ref"
    else
      newest=$(g tag -l 'v*' | release_newest)
      current=
      [ -n "$branch" ] || current=$(g tag --points-at HEAD | release_newest)
      if [ -n "$newest" ] && [ "$newest" != "$current" ] \
        && [ "$(printf '%s\n' "$newest" "$current" | release_newest)" = "$newest" ]; then
        switch_to "$newest"
      elif [ -n "$branch" ]; then  # no release yet: the branch, as before
        g pull --ff-only -q >"$work/git.log" 2>&1 \
          || say "$label: $(tilde "$LIB_DIR") を更新できませんでした($(tail -n 1 "$work/git.log"))。今の版のまま進めます"
      fi
    fi
    after=$(clone_version)
    [ "$before" = "$after" ] || did="${did}${before} → ${after}、"
  elif [ -e "$LIB_DIR" ]; then
    die "$(tilde "$LIB_DIR") がありますが、git の clone ではありません" "中身を確かめて別の場所に移してから、もう一度実行してください"
  else
    url=${TASK_INSTALL_REPO:-$("$GIT" -C "$here" remote get-url origin 2>/dev/null)}
    url=${url:-https://github.com/jyoka/task-hub.git}
    # The repo is private: without gh's login, git would only fail asking for a user name (stage 5 sets it up)
    git_uses_gh || die "git が GitHub のログインを使えないので、$url を clone していません" \
      "もう一度実行して、5. GitHub のログインの案内どおりにログインしてください"
    mkdir -p "$(dirname "$LIB_DIR")"
    if [ -n "$ref" ]; then
      "$GIT" clone -q -b "$ref" "$url" "$LIB_DIR" >"$work/git.log" 2>&1 \
        || die "$url の $ref を clone できませんでした($(tail -n 1 "$work/git.log"))" \
          "--ref の名前と、GitHub でこのリポジトリを読めるかを確かめて、もう一度実行してください"
    else
      "$GIT" clone -q "$url" "$LIB_DIR" >"$work/git.log" 2>&1 \
        || die "$url を clone できませんでした($(tail -n 1 "$work/git.log"))" \
          "GitHub でこのリポジトリを読めるか確かめて、もう一度実行してください"
      newest=$(g tag -l 'v*' | release_newest)
      [ -z "$newest" ] || g checkout -q --detach "refs/tags/$newest" >"$work/git.log" 2>&1 \
        || die "$newest に切り替えられませんでした($(tail -n 1 "$work/git.log"))" "もう一度実行してください"
    fi
    M_task_hub=$LIB_DIR
    write_manifest
    did="${did}clone($(clone_version))、"
  fi

  # ~/.local/bin/task is a wrapper, not a link: bin/task's "#!/usr/bin/env python3" could find /usr/bin/python3.
  wrapper=$BIN_DIR/task
  want="#!/bin/sh
# task-hub: made by kiro/install.sh. Runs bin/task with the Python the installer checked (3.10 or later).
exec $(shquote "$PY") $(shquote "$LIB_DIR/bin/task") \"\$@\""
  if [ -L "$wrapper" ]; then  # the link from docs/setup.md's manual install is replaced; anything else is left alone
    case $(readlink "$wrapper") in
      "$LIB_DIR/bin/task") ;;
      *) die "$(tilde "$wrapper") が別のもの($(readlink "$wrapper"))を指しています" "それを消すか移してから、もう一度実行してください" ;;
    esac
  elif [ -f "$wrapper" ] && ! grep -q '^# task-hub: made by kiro/install.sh' "$wrapper"; then
    die "$(tilde "$wrapper") が既にあります(このインストーラが作ったものではありません)" "それを消すか移してから、もう一度実行してください"
  fi
  if [ -L "$wrapper" ] || [ "$(cat "$wrapper" 2>/dev/null)" != "$want" ]; then
    mkdir -p "$BIN_DIR" && printf '%s\n' "$want" > "$wrapper.tmp" && chmod 755 "$wrapper.tmp" \
      && mv -f "$wrapper.tmp" "$wrapper" || die "$(tilde "$wrapper") を書けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
    did="${did}$(tilde "$wrapper")、"
  fi
  M_task=$wrapper
  write_manifest

  case ":$orig_path:" in
    *":$BIN_DIR:"*|*":$BIN_DIR/:"*) ;;
    *)
      if ! grep -qxF "$ZPROFILE_LINE" "$HOME/.zprofile" 2>/dev/null; then
        printf '\n# task-hub (kiro/install.sh)\n%s\n' "$ZPROFILE_LINE" >> "$HOME/.zprofile" \
          || die "~/.zprofile に書けませんでした" "~/.zprofile の権限を確かめて、もう一度実行してください"
        M_zprofile=$ZPROFILE_LINE
        write_manifest
        did="${did}~/.zprofile に PATH、"
      fi
      ;;
  esac

  if [ -n "$did" ]; then
    changed=1
    ok 入れました "${did%、}"
  else
    ok 済み "$(tilde "$LIB_DIR")($(clone_version))、$(tilde "$wrapper")"
  fi
}

helper() {  # kiro/install-board: the board, config.ini, and Kiro's settings.json, where JSON and INI are easier in Python
  "$PY" "$here/kiro/install-board" "$@"
  case $? in
    0) ;;
    3) changed=1 ;;
    1) exit 1 ;;  # it said why and what to do next
    *) die "思わぬエラーで終わりました" "task-hub の担当者に知らせてください" ;;
  esac
  [ -s "$work/todo" ] && todo=$(cat "$work/todo")
  return 0
}

stage_board() {
  label="7. ボード"
  helper board "$label" "$GH_USER" "$work"
}

stage_config() {
  label="8. 設定"
  new=
  [ -e "$CONFIG" ] || new=1
  if [ -n "$new" ]; then  # recorded first: the stage can stop after writing it (task list failed), and the next run,
    M_config=$CONFIG      # which finds it there, would never record it; the uninstaller would then leave it
    write_manifest
  fi
  helper config "$label" "$work"
  if [ -n "$new" ] && [ ! -f "$CONFIG" ]; then
    M_config=
    write_manifest
  fi
}

real() { "$PY" -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"; }

link_into() {  # $1: in the clone, $2: the link Kiro reads, $3: manifest key. Adds to $did, or to $kept
  [ -e "$1" ] || die "$(tilde "$1") がありません" "task-hub を更新できているか確かめて、もう一度実行してください"
  if [ -L "$2" ] && [ ! -e "$2" ]; then  # a link to a clone moved or removed since: it serves nothing, so replaced
    rm -f "$2" || die "$(tilde "$2") を消せませんでした" "そのリンクを手で消して、もう一度実行してください"
  fi
  if [ -e "$2" ] || [ -L "$2" ]; then
    if [ "$(real "$2")" = "$(real "$1")" ]; then  # also through another link (docs/setup.md's ~/.agents/skills)
      :  # an existing manual link is the user's; only newly created links are recorded
    else  # someone's own (another checkout of task-hub, say)
      kept="${kept}$(tilde "$2")、"
    fi
    return
  fi
  mkdir -p "$(dirname "$2")" && ln -sfn "$1" "$2" \
    || die "$(tilde "$2") を作れませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
  eval "M_$3=\$2"
  write_manifest  # a later resource can fail: newly created links must still be uninstallable
  did="${did}$(tilde "$2")(リンク)、"
}

copy_into() {  # $1: in the clone, $2: the copy Kiro reads, $3: manifest key. Adds to $did
  [ -f "$1" ] || die "$(tilde "$1") がありません" "task-hub を更新できているか確かめて、もう一度実行してください"
  eval "owned=\$M_$3 hash=\$H_$3"
  if [ -e "$2" ] || [ -L "$2" ]; then
    if [ -L "$2" ] && [ "$(real "$2")" = "$(real "$1")" ]; then
      :  # migrate the manual link to a copy, as Kiro requires
    elif [ ! -L "$2" ] && [ -f "$2" ] && cmp -s "$1" "$2"; then
      # A legacy manifest without fingerprints can be upgraded when the copy still matches the packaged file.
      if [ "$owned" = "$2" ]; then
        hash=$(shasum -a 256 "$2" | awk '{ print $1 }')
        eval "H_$3=\$hash"
        write_manifest
      fi
      return 0
    elif [ "$owned" != "$2" ] || [ -z "$hash" ] || [ -L "$2" ] || [ ! -f "$2" ] \
      || [ "$(shasum -a 256 "$2" | awk '{ print $1 }')" != "$hash" ]; then
      die "$(tilde "$2") は、このインストーラが入れた内容と確認できないので書き換えていません" \
        "中身を確かめて別の場所に移してから、もう一度実行してください(旧版の記録には内容の識別情報がありません)"
    fi
  fi
  how=コピー
  [ -e "$2" ] || [ -L "$2" ] && how=コピーし直し  # changed by a pull, or the link of an earlier manual install
  tmp=$(dirname "$2")/.${2##*/}.tmp
  mkdir -p "$(dirname "$2")" && cp "$1" "$tmp" && mv -f "$tmp" "$2" \
    || die "$(tilde "$2") に置けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
  eval "M_$3=\$2"
  hash=$(shasum -a 256 "$2" | awk '{ print $1 }')
  eval "H_$3=\$hash"
  write_manifest
  did="${did}$(tilde "$2")(${how})、"
}

stage_kiro() {
  label="9. Kiro との連携"
  did= kept=
  # Kiro reads skills and steering through links, but not hooks and workflows: its extension reads only plain
  # files there, and checks the allowed folders with the real path (Kiro IDE 1.2.4, 2026-10-02). So those are
  # copies, made again whenever the clone's differ (after a pull).
  link_into "$LIB_DIR/skills/task" "$KIRO_DIR/skills/task" kiro_skill_task
  link_into "$LIB_DIR/skills/chief" "$KIRO_DIR/skills/chief" kiro_skill_chief
  link_into "$LIB_DIR/kiro/steering/task-hub.md" "$KIRO_DIR/steering/task-hub.md" kiro_steering
  copy_into "$LIB_DIR/kiro/hooks/task-hub-events.json" "$KIRO_DIR/hooks/task-hub-events.json" kiro_hook
  copy_into "$LIB_DIR/kiro/workflows/task-hub-events.workflow.json" "$KIRO_DIR/workflows/task-hub-events.workflow.json" \
    kiro_workflow
  write_manifest
  rm -f "$work/kiro-settings"
  c0=$changed
  helper kiro-settings "$label" "$work"
  changed=$c0
  tab=$(printf '\t')
  IFS=$tab read -r kind what < "$work/kiro-settings"
  case $kind in
    changed)
      did="${did}${what}、"
      M_kiro_settings=$(sed -n 2p "$work/kiro-settings")
      write_manifest
      ;;
    manual) kept_note=$what ;;
  esac
  if [ -n "$did" ]; then
    changed=1 restart=1
    detail="${did%、}。Kiro を再起動すると読み込まれます"
  else
    detail="スキル、steering、フック、ワークフロー、Workflows の設定"
  fi
  [ -n "$kept" ] && detail="${detail}。${kept%、} は別のものを指しているので、そのままにしました"
  [ "$kind" = manual ] && detail="${detail}。${kept_note}"
  # The board extension (docs/kiro-ide.md, section 10): this release's, from its GitHub release, in the IDEs that
  # have an older one. Never stops the installer; what it did or why it could not is told here.
  ext=$("$PY" "$LIB_DIR/bin/task" _kiro-extension 2>&1 | sed -n 's/^kiro_extension: //p' | paste -sd ';' -)
  [ -n "$ext" ] && detail="${detail}。ボードの拡張: ${ext}"
  if [ -n "$did" ]; then ok 入れました "$detail"; else ok 済み "$detail"; fi
}

xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

stage_launchd() {
  label="10. 常駐"
  if [ -z "$with_launchd" ]; then
    ok 飛ばしました "任意です。task watch を launchd で動かすときは --with-launchd を付けて実行します"
    return
  fi
  # docs/setup.md and docs/kiro-ide.md (section 6). launchd gives no login shell PATH: ~/.local/bin (task, and
  # kiro-cli and gh when this script put them there), where kiro-cli and gh are (also behind the link: the app's
  # folder, where kiro-cli's own helpers are), and the system's.
  path=$BIN_DIR
  for c in kiro-cli gh; do
    c=$(command -v "$c")
    for d in "$(dirname "$c")" "$(dirname "$( [ -L "$c" ] && readlink "$c" || echo "$c")")"; do
      case ":$path:" in *":$d:"*) ;; *) path=$path:$d ;; esac
    done
  done
  path=$path:/usr/bin:/bin:/usr/sbin:/sbin
  # KIRO_API_KEY: read from the keychain when task watch starts, never written in the plist. Without a key there,
  # kiro-cli uses its login.
  if security find-generic-password -s "$KEYCHAIN_SERVICE" >/dev/null 2>&1; then
    run="KIRO_API_KEY=\$(/usr/bin/security find-generic-password -s $KEYCHAIN_SERVICE -w) || { echo \"task-hub: no $KEYCHAIN_SERVICE in the keychain\" >&2; exit 1; }; export KIRO_API_KEY; exec $(shquote "$BIN_DIR/task") watch"
    args="    <string>/bin/sh</string>
    <string>-c</string>
    <string>$(xml "$run")</string>"
    key="KIRO_API_KEY はキーチェーンから読みます"
  else
    args="    <string>$(xml "$BIN_DIR/task")</string>
    <string>watch</string>"
    key="KIRO_API_KEY は使いません(使うなら docs/kiro-ide.md の 6 章のとおりキーチェーンに入れ、もう一度 --with-launchd で実行します)"
  fi
  want="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<!-- $MARK (docs/setup.md). Runs task watch while you are logged in. -->
<plist version=\"1.0\">
<dict>
  <key>Label</key>
  <string>$LAUNCHD_LABEL</string>
  <key>ProgramArguments</key>
  <array>
$args
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>$(xml "$path")</string>
    <key>HOME</key>
    <string>$(xml "$HOME")</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$(xml "$STATE_DIR/watch.out.log")</string>
  <key>StandardErrorPath</key>
  <string>$(xml "$STATE_DIR/watch.err.log")</string>
</dict>
</plist>"
  if [ -e "$PLIST" ] && ! grep -qF "$MARK" "$PLIST"; then
    die "$(tilde "$PLIST") が既にあります(このインストーラが作ったものではありません)" \
      "それを使い続けるなら --with-launchd を付けずに実行してください。インストーラのものにするなら、それを移してから、もう一度実行してください"
  fi
  wrote=
  if [ "$(cat "$PLIST" 2>/dev/null)" != "$want" ]; then
    printf '%s\n' "$want" > "$work/plist" && plutil -lint -s "$work/plist" >/dev/null \
      && mkdir -p "$(dirname "$PLIST")" && mv -f "$work/plist" "$PLIST" \
      || die "$(tilde "$PLIST") を書けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
    wrote=1 changed=1
  fi
  M_launchd=$PLIST
  write_manifest
  # Starting it (launchctl bootstrap) only when the user said yes: --start-launchd
  domain=gui/$(id -u)
  loaded=
  stale=$STATE_DIR/launchd-stale  # the plist changed since the running one was started
  if launchctl print "$domain/$LAUNCHD_LABEL" >/dev/null 2>&1; then
    loaded=1
    [ -z "$wrote" ] || : > "$stale"
  else
    rm -f "$stale"
  fi
  if [ -n "$loaded" ] && [ ! -e "$stale" ]; then
    ok 済み "$(tilde "$PLIST")、動いています。${key}"
    return
  fi
  if [ -z "$start_launchd" ]; then
    ask="常駐を始めてよければ、sh kiro/install.sh --start-launchd を実行してください(ログインしている間 task watch が動き、Ready のカードを始めます)"
    state=まだ始めていません
    if [ -n "$loaded" ]; then
      ask="常駐に変えた設定を読み込ませてよければ、sh kiro/install.sh --start-launchd を実行してください(動いている task watch を起動し直します)"
      state="動いているのは変える前の設定です"
    fi
    [ -n "$todo" ] || todo=$ask
    ok "$([ -n "$wrote" ] && echo 置きました || echo 済み)" "$(tilde "$PLIST")、${state}。${key}"
    return
  fi
  [ -n "$loaded" ] && launchctl bootout "$domain/$LAUNCHD_LABEL" >/dev/null 2>&1
  i=0
  until launchctl bootstrap "$domain" "$PLIST" >"$work/launchctl.log" 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 5 ] || die "launchd に登録できませんでした($(tail -n 1 "$work/launchctl.log"))" \
      "時間をおいて、もう一度 sh kiro/install.sh --start-launchd を実行してください"
    sleep 1  # bootout ends the old one in the background
  done
  rm -f "$stale"
  changed=1
  ok 始めました "$(tilde "$PLIST")、ログは $(tilde "$STATE_DIR")/watch.err.log。${key}"
}

stage_slack_triage() {
  label="11. Slackトリアージ"
  # docs/slack-triage.md. Copy a Slack thread, press ⌃⌥S: Kiro (an agent with no tools) proposes tasks, and `task new`
  # runs only for those the user says yes to. A small program kept by launchd waits for the key
  # (RegisterEventHotKey: no Accessibility or Input Monitoring permission). Everyone gets it; `slack-triage off`
  # stops it, and this stage then leaves it stopped.
  src=$LIB_DIR/slack-triage
  if [ ! -f "$src/app/main.py" ]; then
    ok 飛ばしました "この版の task-hub にはありません"
    return
  fi
  did=
  # The program that waits for the key is not in the repository: it is built here from hotkey/main.swift, with swiftc
  # of the Command Line Tools (stage 1), and built again when a new version of task-hub changed that source.
  hotkey=$src/bin/slack-triage-hotkey
  srcsum=$(shasum -a 256 "$src/hotkey/main.swift" | awk '{ print $1 }')
  if [ ! -x "$hotkey" ] || [ "$(cat "$hotkey.source.sha256" 2>/dev/null)" != "$srcsum" ]; then
    xcrun --find swiftc >/dev/null 2>&1 \
      || die "Slackトリアージのキー受付プログラムを作る swiftc がありません(Xcode の Command Line Tools が古いか、足りません)" \
        "情シスに Xcode の Command Line Tools を入れ直してもらい(ターミナルで xcode-select --install。管理者権限が要る場合があります)、もう一度実行してください"
    sh "$src/hotkey/build.sh" >"$work/build.log" 2>&1 \
      || die "Slackトリアージのキー受付プログラムをビルドできませんでした($(tail -n 1 "$work/build.log"))" \
        "もう一度実行してください。続くときは task-hub の担当者に知らせてください"
    printf '%s\n' "$srcsum" > "$hotkey.source.sha256"
    did="${did}$(tilde "$hotkey")(ビルド)、"
  fi
  "$hotkey" </dev/null >/dev/null 2>&1
  [ $? -eq 2 ] || die "Slackトリアージのキー受付プログラム($(tilde "$hotkey"))がこの Mac で動きません" \
    "情シスに、ホームの下に置いた実行ファイルを止めていないか確かめてください"
  # ~/.local/bin/slack-triage: a wrapper with the Python the installer checked, as ~/.local/bin/task
  wrapper=$BIN_DIR/slack-triage
  want="#!/bin/sh
# $MARK. Runs Slack triage (docs/slack-triage.md) with the Python the installer checked.
exec $(shquote "$PY") $(shquote "$src/app/main.py") \"\$@\""
  if [ -e "$wrapper" ] && ! grep -q "^# $MARK" "$wrapper"; then
    die "$(tilde "$wrapper") が既にあります(このインストーラが作ったものではありません)" "それを消すか移してから、もう一度実行してください"
  fi
  if [ "$(cat "$wrapper" 2>/dev/null)" != "$want" ]; then
    mkdir -p "$BIN_DIR" && printf '%s\n' "$want" > "$wrapper.tmp" && chmod 755 "$wrapper.tmp" \
      && mv -f "$wrapper.tmp" "$wrapper" || die "$(tilde "$wrapper") を書けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
    did="${did}$(tilde "$wrapper")、"
  fi
  M_slack_triage=$wrapper
  write_manifest

  want="<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<!-- $MARK (docs/slack-triage.md). Waits for the key of Slack triage while you are logged in. -->
<plist version=\"1.0\">
<dict>
  <key>Label</key>
  <string>$ST_LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml "$hotkey")</string>
    <string>--config</string>
    <string>$(xml "$ST_CONFIG")</string>
    <string>--status</string>
    <string>$(xml "$ST_STATUS")</string>
    <string>--</string>
    <string>$(xml "$wrapper")</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>ProcessType</key>
  <string>Interactive</string>
  <key>StandardErrorPath</key>
  <string>$(xml "$STATE_DIR/slack-triage-hotkey.err.log")</string>
</dict>
</plist>"
  if [ -e "$ST_PLIST" ] && ! grep -qF "$MARK" "$ST_PLIST"; then
    die "$(tilde "$ST_PLIST") が既にあります(このインストーラが作ったものではありません)" "それを移してから、もう一度実行してください"
  fi
  wrote=
  if [ "$(cat "$ST_PLIST" 2>/dev/null)" != "$want" ]; then
    printf '%s\n' "$want" > "$work/st-plist" && plutil -lint -s "$work/st-plist" >/dev/null \
      && mkdir -p "$(dirname "$ST_PLIST")" && mv -f "$work/st-plist" "$ST_PLIST" \
      || die "$(tilde "$ST_PLIST") を書けませんでした" "ホームの空き容量と権限を確かめて、もう一度実行してください"
    wrote=1 did="${did}$(tilde "$ST_PLIST")、"
  fi
  M_slack_triage_launchd=$ST_PLIST
  write_manifest

  # The key, and whether it is stopped, from its settings (written by slack-triage, its first run asks the name)
  set -- $("$PY" - "$ST_CONFIG" <<'EOF' 2>/dev/null
import json, sys
try:
    c = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    c = {}
c = c if isinstance(c, dict) else {}
print("off" if c.get("enabled") is False else "on", c.get("hotkey_key") or "s", c.get("hotkey_mods") or "ctrl,opt",
      "named" if c.get("owner_name") else "new")
EOF
  )
  enabled=${1:-on} hk=${2:-s} mods=${3:-ctrl,opt} named=${4:-new}
  keyname=
  case ",$mods," in *,ctrl,*|*,control,*) keyname="${keyname}⌃" ;; esac
  case ",$mods," in *,opt,*|*,option,*|*,alt,*) keyname="${keyname}⌥" ;; esac
  case ",$mods," in *,shift,*) keyname="${keyname}⇧" ;; esac
  case ",$mods," in *,cmd,*|*,command,*) keyname="${keyname}⌘" ;; esac
  keyname=${keyname}$(printf '%s' "$hk" | tr 'a-z' 'A-Z')
  domain=gui/$(id -u)
  loaded=
  launchctl print "$domain/$ST_LABEL" >/dev/null 2>&1 && loaded=1
  if [ "$enabled" = off ]; then
    [ -n "$did" ] && changed=1
    ok "$([ -n "$did" ] && echo 入れました || echo 済み)" "${did}止めています(slack-triage off)。使うときは slack-triage on"
    return
  fi
  # Started again when its plist or its program changed (a new version of task-hub)
  sum=$(shasum -a 256 "$hotkey" | awk '{ print $1 }')
  sumfile=$STATE_DIR/slack-triage-hotkey.sha256
  [ "$(cat "$sumfile" 2>/dev/null)" = "$sum" ] || wrote=1
  if [ -n "$loaded" ] && [ -z "$wrote" ] && case $(cat "$ST_STATUS" 2>/dev/null) in ok*) true ;; *) false ;; esac; then
    [ -n "$did" ] && changed=1
    ok "$([ -n "$did" ] && echo 入れました || echo 済み)" "${did}Slack のスレッドをコピーして ${keyname} で使えます"
    return
  fi
  [ -n "$loaded" ] && launchctl bootout "$domain/$ST_LABEL" >/dev/null 2>&1
  rm -f "$ST_STATUS"
  i=0
  until launchctl bootstrap "$domain" "$ST_PLIST" >"$work/launchctl.log" 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 5 ] || die "Slackトリアージの起動キーを launchd に登録できませんでした($(tail -n 1 "$work/launchctl.log"))" \
      "時間をおいて、もう一度実行してください"
    sleep 1  # bootout ends the old one in the background
  done
  # A slow Mac can take a while to start it: wait up to 30 seconds, saying so after 2, and go on as soon as it answers
  i=0
  while [ "$i" -lt 120 ] && [ ! -s "$ST_STATUS" ]; do
    [ "$i" = 8 ] && say "$label: 起動キー ${keyname} の登録を待っています(30 秒まで)…"
    sleep 0.25; i=$((i + 1))
  done
  [ -s "$ST_STATUS" ] || die "Slackトリアージの起動キー ${keyname} を登録できませんでした(起動キーを待つ常駐が、30 秒待っても登録の結果を書きませんでした)" \
    "もう一度実行してください。続くときは task-hub の担当者に知らせてください"
  case $(cat "$ST_STATUS" 2>/dev/null) in
    ok*) ;;
    *) die "Slackトリアージの起動キー ${keyname} を登録できませんでした($(cat "$ST_STATUS"))" \
         "slack-triage key t のように別のキーにしてから、もう一度実行してください" ;;
  esac
  printf '%s\n' "$sum" > "$sumfile"
  changed=1
  first=
  [ "$named" = new ] && first="。初めて押したときに、あなたの名前と登録先のリポジトリを聞きます"
  ok 入れました "${did}Slack のスレッドをコピーして ${keyname} で使えます${first}。止めるときは slack-triage off"
}

# --- main ---

label="準備"
with_launchd= start_launchd= ref=
while [ $# -gt 0 ]; do
  case $1 in
    --with-launchd) with_launchd=1 ;;
    --start-launchd) with_launchd=1 start_launchd=1 ;;
    --ref|--ref=*)
      if [ "$1" = --ref ]; then ref=${2:-}; [ $# -lt 2 ] || shift; else ref=${1#--ref=}; fi
      case $ref in ""|-*) die "--ref に版の名前(ブランチかタグ)がありません" "sh kiro/install.sh --ref v0.12.0 のように実行してください" ;; esac
      ;;
    *) die "知らない引数です: $1" "sh kiro/install.sh(常駐も入れるなら --with-launchd を付けて)で実行してください" ;;
  esac
  shift
done
say "task-hub をセットアップします(管理者権限は使いません)"
mkdir -p "$STATE_DIR" || die "$(tilde "$STATE_DIR") を作れませんでした" "ホームの権限を確かめてください"
work=$(mktemp -d "$STATE_DIR/install.XXXXXX") || die "作業用のフォルダを作れませんでした" "ホームの空き容量を確かめてください"
trap '[ -z "$mounted" ] || hdiutil detach -quiet "$mounted" >/dev/null 2>&1; rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM
TMPDIR=$work/  # what the tools write temporarily stays in the home folder too
export TMPDIR
load_manifest
PY=

for stage in $STAGES; do
  "stage_$stage"
done

# 12. the diagnosis: the list only; the one next step is said below
doctor_ok=1
PATH=$orig_path sh "$here/kiro/doctor.sh" --in-install || doctor_ok=  # the PATH it was run with: is ~/.local/bin on it

if [ -n "$changed" ]; then
  say "ここまで終わりました。"
else
  say "すべて済みです。変えたものはありません。"
fi
if [ -n "$todo" ]; then
  say "次にすること: $todo"
elif [ -z "$doctor_ok" ]; then
  say "次にすること: 診断の × の行の → のとおりにしてください"
elif [ -n "$restart" ]; then
  say "次にすること: Kiro を再起動し(開いているチャットには、少なくともウィンドウの再読み込みが要ります)、新しいチャットで /task を試してください"
else
  say "次にすること: Kiro の新しいチャットで /task を試してください"
fi
