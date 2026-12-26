#!/usr/bin/env bash
# MCManagerBot interactive installer (Ubuntu / Debian).
#   curl -fsSL https://raw.githubusercontent.com/Mrclocks/MCManagerBot/main/deploy/install.sh | sudo bash
# Uninstall:  ... | sudo bash -s -- uninstall      (add --purge to also delete settings, database and backups)
# (private repo: pass GH_TOKEN=<read-only token> to both curl -H "Authorization: token ..." and sudo)
# Re-running is safe: it updates the code and keeps your existing configuration.
set -euo pipefail

REPO="${REPO:-Mrclocks/MCManagerBot}"
BRANCH="${BRANCH:-main}"
APP=/opt/mcmanagerbot
ETC=/etc/mcmanagerbot
DATA=/var/lib/mcmanagerbot
USER_NAME=mcmanagerbot

c_ok=$'\e[32m'; c_err=$'\e[31m'; c_dim=$'\e[2m'; c_b=$'\e[1m'; c_0=$'\e[0m'
say()  { echo "${c_b}▶ $*${c_0}"; }
ok()   { echo "${c_ok}✓ $*${c_0}"; }
die()  { echo "${c_err}✗ $*${c_0}" >&2; exit 1; }
# prompts must read from the terminal even when the script itself is piped
TTY=/dev/tty
[[ -r $TTY ]] || TTY=/dev/stdin
ask() { # ask VAR "prompt" "default"
  local __v="$1" __p="$2" __d="${3:-}" __a
  read -r -p "$__p${__d:+ [$__d]}: " __a <"$TTY" || true
  printf -v "$__v" '%s' "${__a:-$__d}"
}

[[ $EUID -eq 0 ]] || die "Run as root (use sudo)."
command -v apt-get >/dev/null || die "Only Ubuntu/Debian is supported for now."
command -v systemctl >/dev/null || die "systemd was not found."

echo "${c_b}
╔══════════════════════════════════╗
║      MCManagerBot installer      ║
╚══════════════════════════════════╝${c_0}"

# ---- 0. already installed? offer update / uninstall -------------------------
run_uninstall() {
  local cli=""
  for c in /usr/local/bin/mcmanagerbot "$APP/deploy/mcmanagerbot-cli.sh"; do [[ -f $c ]] && { cli=$c; break; }; done
  [[ -n $cli ]] || die "MCManagerBot is not installed on this server."
  exec bash "$cli" uninstall "$@" <"$TTY"
}
if [[ "${1:-}" == uninstall ]]; then
  shift; run_uninstall "$@"
fi
if [[ -f $ETC/env || -d $APP/.git ]]; then
  echo "MCManagerBot is already installed on this server."
  echo "  1) Update / reinstall (keeps your settings and data)"
  echo "  2) Uninstall"
  echo "  0) Exit"
  ask CHOICE "Choose" "1"
  case "$CHOICE" in
    1) ;;
    2) run_uninstall;;
    *) echo "Nothing changed."; exit 0;;
  esac
fi

# ---- 1. packages ---------------------------------------------------------
say "Installing prerequisites (python3, git, curl)..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git curl ca-certificates >/dev/null
python3 - <<'PY' || die "Python 3.11 or newer is required (found: $(python3 -V)). Ubuntu 22.04+ is recommended."
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY
ok "Prerequisites are ready"

# ---- 2. questions --------------------------------------------------------
UPDATING=0
[[ -f $ETC/env ]] && UPDATING=1

GH_TOKEN="${GH_TOKEN:-}"
if [[ -z $GH_TOKEN && -s $ETC/git-token ]]; then GH_TOKEN="$(cat $ETC/git-token)"; fi
# public repo: no token needed. We only ask for one if anonymous access fails (private repo).
if [[ -z $GH_TOKEN ]] && ! GIT_TERMINAL_PROMPT=0 git ls-remote "https://github.com/$REPO.git" HEAD >/dev/null 2>&1; then
  echo
  echo "${c_dim}The repository is not publicly readable. Enter a GitHub token with read access (Contents: Read).${c_0}"
  ask GH_TOKEN "GitHub token"
  [[ -n $GH_TOKEN ]] || die "A GitHub token is required."
fi

if [[ $UPDATING -eq 1 ]]; then
  ask KEEP "Existing configuration found. Keep it? (y/n)" "y"
  [[ $KEEP =~ ^[nN]$ ]] && UPDATING=0
fi

if [[ $UPDATING -eq 0 ]]; then
  echo
  while true; do
    ask BOT_TOKEN "Bot token (from @BotFather)"
    BOT_TOKEN="$(printf '%s' "$BOT_TOKEN" | tr -d '[:space:]')"
    [[ $BOT_TOKEN =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || { echo "${c_err}That does not look like a bot token.${c_0}"; continue; }
    # the token goes to curl on stdin, not on its command line (where every local user could read it in `ps`)
    resp="$(curl -fsS --max-time 15 -K - <<<"url = \"https://api.telegram.org/bot${BOT_TOKEN}/getMe\"" 2>/dev/null || true)"
    uname="$(printf '%s' "$resp" | python3 -c 'import sys,json
try:
    d=json.load(sys.stdin); print(d["result"]["username"] if d.get("ok") else "")
except Exception: print("")')"
    [[ -n $uname ]] && { ok "Bot found: @$uname"; break; }
    echo "${c_err}Invalid token, or this server cannot reach Telegram. Try again.${c_0}"
  done

  echo
  echo "${c_dim}Get your numeric Telegram id from @userinfobot. If you leave it empty, you can become the owner after install with /claim.${c_0}"
  while true; do
    ask OWNER_ID "Owner numeric Telegram id (optional)"
    [[ -z $OWNER_ID || $OWNER_ID =~ ^[0-9]+$ ]] && break
    echo "${c_err}Digits only.${c_0}"
  done
  CLAIM_CODE=""
  if [[ -z $OWNER_ID ]]; then
    CLAIM_CODE="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
  fi
  ask TZ_NAME "Time zone" "Asia/Tehran"
  python3 -c "import zoneinfo,sys; zoneinfo.ZoneInfo(sys.argv[1])" "$TZ_NAME" 2>/dev/null \
    || { echo "Invalid time zone; using Asia/Tehran."; TZ_NAME=Asia/Tehran; }
fi

# ---- 3. user, dirs, code -------------------------------------------------
# The code belongs to root and is read-only for the bot: a compromised bot can't change what root later runs or
# installs from there. Only the data directory belongs to the service user (and nobody else can read it).
say "Creating system user and directories..."
id -u $USER_NAME >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin $USER_NAME
mkdir -p "$APP" "$ETC" "$DATA/backups"
chown -R $USER_NAME:$USER_NAME "$DATA"
chmod 700 "$DATA" "$DATA/backups"
find "$DATA" -type f -exec chmod 600 {} +
if [[ -n $GH_TOKEN ]]; then
  umask 077; printf '%s' "$GH_TOKEN" >"$ETC/git-token"; umask 022
  chown root:root "$ETC/git-token"; chmod 600 "$ETC/git-token"
else
  rm -f "$ETC/git-token"
fi
printf 'REPO=%s\nBRANCH=%s\n' "$REPO" "$BRANCH" >"$ETC/install.conf"
REMOTE="https://github.com/$REPO.git"

auth=()
# the token is read from its file by a credential helper: it never appears on a command line (visible in `ps`)
export GIT_TERMINAL_PROMPT=0
[[ -n $GH_TOKEN ]] && auth=(-c credential.helper= -c "credential.https://github.com.helper=!f() { test \"\$1\" = get && printf 'username=x-access-token\npassword=%s\n' \"\$(cat '$ETC/git-token')\"; }; f")
git_root() { git -c safe.directory="$APP" -c core.hooksPath=/dev/null -c core.fsmonitor=false "${auth[@]+"${auth[@]}"}" "$@"; }

say "Downloading code from GitHub ($REPO @ $BRANCH)..."
if [[ -d $APP/.git ]]; then
  if [[ -n "$(find "$APP" ! -user root -print -quit)" ]]; then
    # an older install let the service user own the code: take it back and drop anything it could have planted
    chown -R root:root "$APP"
    rm -rf "$APP/.git/hooks" "$APP/.git/objects/info/alternates" "$APP/.git/info/grafts" "$APP/venv"
    mkdir -p "$APP/.git/hooks"
    printf '[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n' \
      >"$APP/.git/config"
    git_root -C "$APP" remote add origin "$REMOTE"
  fi
  git_root -C "$APP" remote set-url origin "$REMOTE"
  git_root -C "$APP" fetch --quiet origin "$BRANCH" || die "Download failed; check the token / repository access."
  git_root -C "$APP" reset --hard --quiet "origin/$BRANCH"
  git_root -C "$APP" clean -ffdxq -e venv
else
  rmdir "$APP" 2>/dev/null || true
  git_root clone --quiet --branch "$BRANCH" "$REMOTE" "$APP" \
    || die "Clone failed; check the repository name, branch and token."
fi
chown -R root:root "$APP"; chmod -R go-w "$APP"; chmod 755 "$APP"
ok "Code downloaded ($(git_root -C "$APP" log -1 --format=%h))"

say "Creating the Python environment and installing libraries (may take a minute)..."
[[ -x $APP/venv/bin/python ]] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q -r "$APP/requirements.txt"
"$APP/venv/bin/python" -m compileall -q "$APP/mcmanagerbot" >/dev/null 2>&1 || true
ok "Libraries installed"

# ---- 4. config -----------------------------------------------------------
if [[ $UPDATING -eq 0 ]]; then
  umask 077
  cat >"$ETC/env" <<EOF
BOT_TOKEN=$BOT_TOKEN
OWNER_ID=$OWNER_ID
CLAIM_CODE=$CLAIM_CODE
DATA_DIR=$DATA
TZ_NAME=$TZ_NAME
LOG_LEVEL=INFO
EOF
  umask 022
  chown root:$USER_NAME "$ETC/env"; chmod 640 "$ETC/env"
  ok "Configuration saved ($ETC/env)"
fi

# ---- 5. services ---------------------------------------------------------
say "Installing the systemd service and daily backup..."
install -m 644 "$APP"/deploy/mcmanagerbot.service /etc/systemd/system/
install -m 644 "$APP"/deploy/mcmanagerbot-backup.service /etc/systemd/system/
install -m 644 "$APP"/deploy/mcmanagerbot-backup.timer /etc/systemd/system/
install -m 755 "$APP"/deploy/mcmanagerbot-cli.sh /usr/local/bin/mcmanagerbot
systemctl daemon-reload
systemctl enable --now mcmanagerbot-backup.timer >/dev/null 2>&1
systemctl enable mcmanagerbot >/dev/null 2>&1
systemctl restart mcmanagerbot
sleep 4
if systemctl is-active --quiet mcmanagerbot; then
  ok "The bot is running"
else
  journalctl -u mcmanagerbot -n 25 --no-pager || true
  die "The service did not start; see the log above."
fi

# ---- 6. summary ----------------------------------------------------------
# (read the two values instead of sourcing the file as root)
OWNER_ID="$(sed -n 's/^OWNER_ID=//p' "$ETC/env" | head -1)"
CLAIM_CODE="$(sed -n 's/^CLAIM_CODE=//p' "$ETC/env" | head -1)"
echo
echo "${c_ok}${c_b}🎉 Installation complete!${c_0}"
if [[ -z "${OWNER_ID:-}" && -n "${CLAIM_CODE:-}" ]]; then
  echo "To become the owner, send this message to your bot:  ${c_b}/claim $CLAIM_CODE${c_0}"
else
  echo "Start the bot in Telegram and send /admin to open the admin panel."
fi
cat <<EOF

Management commands:
  mcmanagerbot status     service status
  mcmanagerbot logs       live log
  mcmanagerbot update     update to the latest version
  mcmanagerbot config     edit settings
  mcmanagerbot backup     backup the database now
  mcmanagerbot uninstall  remove the bot (or just run: mcmanagerbot  for the menu)
EOF
