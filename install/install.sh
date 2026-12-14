#!/bin/sh
# Install antcde (macOS, Linux, WSL) from a GitHub Release of ANTCDE/antcde.
#
#   curl -fsSL https://github.com/ANTCDE/antcde/releases/latest/download/install.sh | sh
#   sh install.sh                       # latest release, asks about Claude and the environment
#   sh install.sh --version 0.3.0 --claude --env production
#   sh install.sh --no-claude --no-prompt   # unattended
#
# Downloads the public release files with curl (or wget); no GitHub account
# needed. When that fails and the GitHub CLI is installed, `gh release
# download` is tried instead (e.g. for a private fork in ANTCDE_REPO).
# Offline: put latest.json, SHA256SUMS and the archive for your platform next
# to this script, or point ANTCDE_INSTALL_SOURCE at a folder that holds them.
#
# Installs into ~/.local/share/antcde/<version> with a link ~/.local/bin/antcde
# (ANTCDE_HOME and ANTCDE_BIN_DIR override these).
set -eu

REPO="${ANTCDE_REPO:-ANTCDE/antcde}"
DOWNLOAD_BASE="${ANTCDE_DOWNLOAD_BASE:-https://github.com/$REPO/releases}"
INSTALL_HOME="${ANTCDE_HOME:-$HOME/.local/share/antcde}"
BIN_DIR="${ANTCDE_BIN_DIR:-$HOME/.local/bin}"
VERSION=""
CLAUDE="ask"
ENV_CHOICE=""
PROMPT="yes"

while [ $# -gt 0 ]; do
  case "$1" in
    --version) VERSION="${2#v}"; shift 2 ;;
    --claude) CLAUDE="yes"; shift ;;
    --no-claude) CLAUDE="no"; shift ;;
    --env) ENV_CHOICE="$2"; shift 2 ;;
    --no-prompt) PROMPT="no"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
fail() { printf 'antcde install: %s\n' "$*" >&2; exit 1; }

# Questions go to the terminal, also when this script is piped into sh; no terminal, no question.
ask() {
  if [ "$PROMPT" = "yes" ] && (true > /dev/tty) 2>/dev/null; then
    printf '%s ' "$1" > /dev/tty
    read -r answer < /dev/tty || answer=""
    printf '%s' "$answer"
  fi
}

# --- platform ---
case "$(uname -s)" in
  Darwin) os=macos ;;
  Linux) os=linux ;;
  *) fail "unsupported system $(uname -s); on Windows use install.ps1" ;;
esac
case "$(uname -m)" in
  arm64|aarch64) arch=arm64 ;;
  x86_64|amd64) arch=x86_64 ;;
  *) fail "unsupported processor $(uname -m)" ;;
esac
platform="$os-$arch"
[ "$platform" = "linux-arm64" ] && fail "no Linux arm64 build yet; use: uv tool install <wheel from the release>"

# --- download ---
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT INT TERM
script_dir=""
# Piped into sh, $0 is the shell, not this file: then there is no folder to install from.
[ -f "$0" ] && script_dir="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)"
source_dir="${ANTCDE_INSTALL_SOURCE:-}"
if [ -z "$source_dir" ] && [ -n "$script_dir" ] && [ -f "$script_dir/latest.json" ]; then
  source_dir="$script_dir"
fi

if [ -n "$VERSION" ]; then
  release_url="$DOWNLOAD_BASE/download/v$VERSION"
else
  release_url="$DOWNLOAD_BASE/latest/download"
fi

download() {  # download URL FILE; quiet, non-zero on any HTTP error
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 -o "$2" "$1"
  elif command -v wget >/dev/null 2>&1; then
    wget -q -O "$2" "$1"
  else
    return 127
  fi
}

fetch() {  # fetch FILE -> $tmp/FILE
  if [ -n "$source_dir" ]; then
    [ -f "$source_dir/$1" ] || fail "$1 not found in $source_dir"
    cp "$source_dir/$1" "$tmp/$1"
  elif download "$release_url/$1" "$tmp/$1"; then
    :
  elif command -v gh >/dev/null 2>&1 && \
       gh release download ${VERSION:+"v$VERSION"} --repo "$REPO" --pattern "$1" --dir "$tmp" --clobber; then
    :
  else
    fail "could not download $1 from $release_url.
Check the version and your connection (curl or wget is needed), or download latest.json,
SHA256SUMS and antcde-<version>-$platform.tar.gz from the release page next to this script."
  fi
}

fetch latest.json
fetch SHA256SUMS
release="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$tmp/latest.json" | head -n 1)"
[ -n "$release" ] || fail "no version in latest.json"
if [ -n "$VERSION" ] && [ "$VERSION" != "$release" ]; then
  fail "asked for $VERSION, but the release files are for $release"
fi
archive="antcde-$release-$platform.tar.gz"
say "Installing antcde $release for $platform"
fetch "$archive"

# --- checksum ---
expected="$(awk -v f="$archive" '$2 == f {print $1}' "$tmp/SHA256SUMS")"
[ -n "$expected" ] || fail "$archive is not listed in SHA256SUMS"
if command -v sha256sum >/dev/null 2>&1; then
  actual="$(sha256sum "$tmp/$archive" | awk '{print $1}')"
else
  actual="$(shasum -a 256 "$tmp/$archive" | awk '{print $1}')"
fi
[ "$expected" = "$actual" ] || fail "checksum mismatch for $archive (expected $expected, got $actual)"
say "Checksum ok"

# --- install ---
target="$INSTALL_HOME/$release"
rm -rf "$target"
mkdir -p "$target" "$BIN_DIR"
tar -xzf "$tmp/$archive" -C "$target"
if [ "$os" = "macos" ]; then
  # Gatekeeper blocks unsigned downloads; this build is not signed yet.
  xattr -dr com.apple.quarantine "$target" 2>/dev/null || true
fi
ln -sf "$target/antcde/antcde" "$BIN_DIR/antcde"
antcde="$BIN_DIR/antcde"
"$antcde" version >/dev/null || fail "the installed antcde does not start"
say "Installed $("$antcde" version) in $target"
say "Command: $antcde"

# --- PATH ---
case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *)
    case "${SHELL:-}" in
      */zsh) rc="$HOME/.zshrc" ;;
      */bash) rc="$HOME/.bashrc" ;;
      *) rc="$HOME/.profile" ;;
    esac
    line="export PATH=\"$BIN_DIR:\$PATH\""
    if ! grep -qsF "$line" "$rc"; then
      printf '\n# antcde\n%s\n' "$line" >> "$rc"
      say "Added $BIN_DIR to PATH in $rc; open a new terminal to use 'antcde'"
    fi
    ;;
esac

# --- Claude ---
if [ "$CLAUDE" = "ask" ]; then
  reply="$(ask "Connect antcde to Claude Code / Claude Desktop now? [y/N]")"
  case "$reply" in y|Y|yes|j|J|ja) CLAUDE="yes" ;; *) CLAUDE="no" ;; esac
fi
if [ "$CLAUDE" = "yes" ]; then
  if command -v claude >/dev/null 2>&1; then
    claude mcp remove --scope user antcde >/dev/null 2>&1 || true
    claude mcp add --scope user antcde -- "$antcde" mcp serve && say "Claude Code: antcde added (user scope)"
  else
    say "Claude Code not found; later: claude mcp add --scope user antcde -- $antcde mcp serve"
  fi
  if [ "$os" = "macos" ]; then
    "$antcde" mcp desktop-config --command "$antcde" --write
  fi
fi

# --- keyring (Linux/WSL: tokens need a Secret Service; nothing is installed here) ---
keyring_ok=yes
if [ "$os" = "linux" ]; then
  if ! "$antcde" auth keyring --json >"$tmp/keyring.json" 2>/dev/null; then
    keyring_ok=no
    hint="$(sed -n 's/.*"hint"[[:space:]]*:[[:space:]]*"\(.*\)",*$/\1/p' "$tmp/keyring.json" | head -n 1)"
    say ""
    say "Warning: no usable keyring for tokens on this machine, so 'antcde auth token add' will fail."
    [ -n "$hint" ] && say "$hint"
    say "Check again later with: antcde auth keyring"
  fi
fi

# --- environment and token ---
if [ -z "$ENV_CHOICE" ]; then
  ENV_CHOICE="$(ask "Environment to use (e.g. production, alpha; empty = later):")"
fi
if [ -n "$ENV_CHOICE" ] && [ "$keyring_ok" = "yes" ]; then
  "$antcde" env use "$ENV_CHOICE" || say "Run later: antcde env use <environment>"
elif [ -n "$ENV_CHOICE" ]; then
  say "Run 'antcde env use $ENV_CHOICE' once the keyring works."
fi
say ""
say "Next: antcde auth token add   (stores your ANT API token in the keyring)"
say "Then: antcde auth whoami"
