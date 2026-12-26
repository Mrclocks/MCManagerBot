#!/usr/bin/env bash
# /usr/local/bin/mcmanagerbot - management command for the MCManagerBot service
set -uo pipefail

APP="${MCMANAGERBOT_APP:-/opt/mcmanagerbot}"
ETC="${MCMANAGERBOT_ETC:-/etc/mcmanagerbot}"
SVC="${MCMANAGERBOT_SERVICE:-mcmanagerbot}"
RUN_AS="${MCMANAGERBOT_USER:-mcmanagerbot}"
BIN="${MCMANAGERBOT_BIN:-/usr/local/bin/mcmanagerbot}"
UNIT_DIR="${MCMANAGERBOT_UNIT_DIR:-/etc/systemd/system}"
DATA="${MCMANAGERBOT_DATA:-/var/lib/mcmanagerbot}"

[[ -f "$ETC/install.conf" ]] && source "$ETC/install.conf"
BRANCH="${BRANCH:-main}"
REPO="${REPO:-Mrclocks/MCManagerBot}"
REMOTE="${MCMANAGERBOT_REMOTE:-https://github.com/$REPO.git}"
PY3="${MCMANAGERBOT_PYTHON:-python3}"
umask 022

die()       { echo "✗ $*" >&2; exit 1; }
need_root() { [[ $EUID -eq 0 ]] || die "Run this command with sudo."; }
# The code directory belongs to root and is read-only for the bot: if the bot were ever compromised it could not
# change the code, the systemd units or this command that root installs from there. git runs as root, with the
# repository's own hooks and fsmonitor switched off.
as_app()    { runuser -u "$RUN_AS" -- "$@"; }
git_root()  { git -c safe.directory="$APP" -c core.hooksPath=/dev/null -c core.fsmonitor=false -C "$APP" "$@"; }
git_read()  { git_root "$@"; }
# the token is read from its file by a credential helper: it never appears on a command line (visible in `ps`)
export GIT_TERMINAL_PROMPT=0
git_auth() {
  local args=()
  if [[ -s "$ETC/git-token" ]]; then
    args=(-c credential.helper= -c "credential.https://github.com.helper=!f() { test \"\$1\" = get && printf 'username=x-access-token\npassword=%s\n' \"\$(cat '$ETC/git-token')\"; }; f")
  fi
  git_root "${args[@]+"${args[@]}"}" "$@"
}
# run python with the bot's configuration loaded safely by Python's parse_env_file (never sourced by bash)
py() { as_app env "MCMANAGERBOT_ENV=$ETC/env" "$APP/venv/bin/python" "$@"; }
short()     { git_read log -1 --format='%h %s (%cr)' "${1:-HEAD}" 2>/dev/null || echo "unknown"; }
wait_active() { local i; for i in $(seq 1 "${MCMANAGERBOT_WAIT:-${1:-15}}"); do systemctl is-active --quiet "$SVC" && return 0; sleep 1; done; return 1; }

MIGRATED=0
secure_checkout() {  # an older install let the service user own the code: give it to root and rebuild what it touched
  [[ -d "$APP/.git" ]] || return 0
  [[ -z "$(find "$APP" ! -user root -print -quit 2>/dev/null)" ]] && return 0
  echo "▶ Securing $APP: the code now belongs to root (read-only for the bot)..."
  chown -R root:root "$APP" && chmod -R go-w "$APP" || die "could not take ownership of $APP"
  # the service user could have planted hooks, filters or another remote: start from a clean git configuration
  rm -rf "$APP/.git/hooks" "$APP/.git/objects/info/alternates" "$APP/.git/info/grafts"
  mkdir -p "$APP/.git/hooks"
  printf '[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n' \
    >"$APP/.git/config"
  git_root remote add origin "$REMOTE"
  rm -rf "$APP/venv"                                   # rebuilt by root below (it may have been modified)
  MIGRATED=1
}
ensure_venv() { [[ -x "$APP/venv/bin/python" ]] || "$PY3" -m venv "$APP/venv"; }
deps() {
  ensure_venv || return 1
  "$APP/venv/bin/pip" install -q -r "$APP/requirements.txt" || return 1
  "$APP/venv/bin/python" -m compileall -q "$APP/mcmanagerbot" >/dev/null 2>&1 || true   # the bot can't write caches
}

install_files() {   # refresh systemd units from the freshly downloaded code
  local f
  for f in mcmanagerbot.service mcmanagerbot-backup.service mcmanagerbot-backup.timer; do
    [[ -f "$APP/deploy/$f" ]] && install -m 644 "$APP/deploy/$f" "$UNIT_DIR/$f"
  done
  systemctl daemon-reload
}
self_update() {     # replace atomically (the running script keeps its old inode)
  [[ -f "$APP/deploy/mcmanagerbot-cli.sh" ]] || return 0
  cmp -s "$APP/deploy/mcmanagerbot-cli.sh" "$BIN" && return 0
  cp "$APP/deploy/mcmanagerbot-cli.sh" "$BIN.new" && chmod 755 "$BIN.new" && mv -f "$BIN.new" "$BIN" \
    && echo "  (management command refreshed)"
}

do_update() {
  need_root
  [[ -d "$APP/.git" ]] || die "$APP is not a git checkout; re-run the installer."
  secure_checkout
  git_root remote set-url origin "$REMOTE" 2>/dev/null || git_root remote add origin "$REMOTE"
  local prev new
  prev="$(git_read rev-parse HEAD)" || die "cannot read the current version of $APP"
  echo "▶ Current version: $(short)   (branch: $BRANCH)"
  echo "▶ Fetching the latest version..."
  git_auth fetch --quiet origin "$BRANCH" || die "Could not fetch '$BRANCH' from GitHub (network, branch name or token?)."
  new="$(git_read rev-parse "origin/$BRANCH")" || die "branch '$BRANCH' does not exist on GitHub"
  if [[ $MIGRATED -eq 1 ]] && ! git_read merge-base --is-ancestor "$prev" "$new" 2>/dev/null; then
    prev="$new"                                        # never roll back to a version GitHub does not have
  fi
  if [[ "$prev" == "$new" && $MIGRATED -eq 0 ]]; then
    echo "✓ Already up to date: $(short)"
    if [[ "$BRANCH" != main ]] && git_auth fetch --quiet origin main 2>/dev/null; then
      local ahead; ahead="$(git_read rev-list --count "HEAD..origin/main" 2>/dev/null || echo 0)"
      [[ "$ahead" -gt 0 ]] && echo "⚠ This server follows branch '$BRANCH', but 'main' has $ahead newer commit(s)." \
                               "Switch with:  sudo mcmanagerbot branch main"
    fi
    return 0
  fi
  local pre_backup=""
  pre_backup="$(cd "$APP" && py -m mcmanagerbot.tools backup 2>/dev/null | tail -1 || true)"
  if [[ -n "$pre_backup" ]]; then
    echo "  (database backed up: $pre_backup)"
  elif [[ -f "$DATA/mcmanagerbot.db" ]]; then
    echo "⚠ The database could NOT be backed up before this update (disk full?). If the new version fails to start," \
         "the code is rolled back but the database can't be. Details:  sudo mcmanagerbot backup"
  fi
  git_auth reset --hard --quiet "origin/$BRANCH" || die "could not switch to the new version"
  git_root clean -ffdxq -e venv
  if ! deps; then
    # the new version never ran, so the database is untouched: keep it (restoring would drop what the running
    # bot wrote while the libraries were being installed)
    echo "✗ Installing libraries failed; rolling back..."; rollback "$prev"; exit 1
  fi
  install_files
  systemctl restart "$SVC"
  if wait_active 20; then
    echo "✓ Updated: $(short $prev | cut -d' ' -f1)  →  $(short)"
    echo "  $(git_read rev-list --count "$prev..HEAD" 2>/dev/null || echo '?') new commit(s)"
    self_update
  else
    echo "✗ The service did not start with the new version; rolling back..."
    journalctl -u "$SVC" -n 25 --no-pager 2>/dev/null
    rollback "$prev" "$pre_backup"; exit 1      # the new version may have changed the database: restore it
  fi
}
rollback() {
  local target_rev="$1" pre_backup="${2:-}"
  systemctl stop "$SVC" >/dev/null 2>&1 || true
  git_auth reset --hard --quiet "$target_rev"; git_root clean -ffdxq -e venv; deps; install_files
  if [[ -n "$pre_backup" && -f "$pre_backup" ]]; then
    # restore only when the new version migrated the database (the old code can't read a newer schema);
    # otherwise keep it, with everything written since the backup
    if (cd "$APP" && py -m mcmanagerbot.tools changed "$pre_backup" >/dev/null 2>&1); then
      (cd "$APP" && py -m mcmanagerbot.tools restore "$pre_backup" >/dev/null 2>&1) \
        && echo "  (database restored from the pre-update backup: $pre_backup)" \
        || echo "  ✗ restoring the pre-update backup failed - do it by hand: mcmanagerbot restore $pre_backup"
    else
      echo "  (database kept: the new version did not change its structure)"
    fi
  fi
  systemctl restart "$SVC"
  wait_active 20 && echo "↩ Rolled back to $(short)" || echo "✗ Rollback also failed - check: mcmanagerbot logs"
}

do_uninstall() {
  need_root
  local purge=0 yes=0 a
  for a in "$@"; do
    case "$a" in --purge) purge=1;; --yes|-y) yes=1;; *) die "unknown option: $a";; esac
  done
  if [[ $yes -eq 0 ]]; then
    read -rp "Remove MCManagerBot and its service? [y/N] " a
    [[ "$a" =~ ^[yY]$ ]] || { echo "Cancelled."; return 0; }
    if [[ $purge -eq 0 ]]; then
      read -rp "Also delete the settings, database and backups ($ETC, $DATA)? [y/N] " a
      [[ "$a" =~ ^[yY]$ ]] && purge=1
    fi
    local keep_final=0
    if [[ $purge -eq 1 && -d "$APP" ]]; then
      read -rp "Keep a copy of the database in /root before deleting it? [Y/n] " a
      [[ ! "$a" =~ ^[nN]$ ]] && keep_final=1
    fi
  fi
  systemctl disable --now "$SVC" mcmanagerbot-backup.timer >/dev/null 2>&1
  if [[ "${keep_final:-0}" -eq 1 && -f "$DATA/mcmanagerbot.db" ]]; then
    local out="/root/mcmanagerbot-final-$(date +%Y%m%d-%H%M%S).db"
    # service is already stopped; use SQLite backup API when available so WAL pages are flushed cleanly
    if [[ -x "$APP/venv/bin/python" ]]; then
      "$APP/venv/bin/python" -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); s.close(); d.close()" "$DATA/mcmanagerbot.db" "$out" 2>/dev/null \
        || cp "$DATA/mcmanagerbot.db" "$out"
    else
      cp "$DATA/mcmanagerbot.db" "$out"
    fi
    chmod 600 "$out" 2>/dev/null || true
    echo "  (saved in $out)"
  fi
  rm -f "$UNIT_DIR"/mcmanagerbot*.service "$UNIT_DIR"/mcmanagerbot*.timer
  systemctl daemon-reload >/dev/null 2>&1
  rm -rf "$APP"
  if [[ $purge -eq 1 ]]; then
    rm -rf "$ETC" "$DATA"
    id -u "$RUN_AS" >/dev/null 2>&1 && userdel "$RUN_AS" >/dev/null 2>&1
    echo "✓ MCManagerBot was removed completely (code, service, settings, database, backups)."
  else
    echo "✓ MCManagerBot was removed. Settings ($ETC) and data ($DATA) were kept;"
    echo "  installing again will reuse them. To delete them too:  sudo rm -rf $ETC $DATA"
  fi
  rm -f "$BIN"
}

menu() {
  local choice
  while true; do
    cat <<M

  MCManagerBot  —  $(short)   [branch: $BRANCH]
  ─────────────────────────────────────────
   1) Status            6) Change branch
   2) Live log          7) Edit settings
   3) Restart           8) Backup now
   4) Stop / Start      9) Restore a backup
   5) Update           10) Uninstall
   0) Exit
M
    read -rp "  Choose: " choice || return 0
    case "$choice" in
      1) "$0" status;;
      2) "$0" logs;;
      3) "$0" restart;;
      4) if systemctl is-active --quiet "$SVC"; then "$0" stop; else "$0" start; fi;;
      5) "$0" update;;
      6) read -rp "  Branch name: " b; [[ -n "$b" ]] && "$0" branch "$b";;
      7) "$0" config;;
      8) "$0" backup;;
      9) read -rp "  Backup file path: " f; [[ -n "$f" ]] && "$0" restore "$f";;
      10) do_uninstall; return 0;;
      0|q|"") return 0;;
      *) echo "  Unknown option.";;
    esac
  done
}

if [[ $# -eq 0 && -t 0 && -t 1 ]]; then set -- menu; fi     # in a terminal, no arguments = the menu
cmd="${1:-help}"; shift || true
case "$cmd" in
  status)
    systemctl --no-pager status "$SVC" 2>&1 | head -15; echo
    echo "Version: $(short)"; echo "Branch:  $BRANCH";;
  version)  echo "$(short)  [branch: $BRANCH]";;
  logs)     journalctl -u "$SVC" -n "${1:-100}" --no-pager -f;;
  start|stop|restart) need_root; systemctl "$cmd" "$SVC" && echo "OK";;
  config)
    need_root
    ed="${EDITOR:-}"; [[ -z $ed ]] && for ed in nano vim vi; do command -v "$ed" >/dev/null && break; done
    "$ed" "$ETC/env" && systemctl restart "$SVC" && echo "Configuration applied.";;
  backup)   need_root; (cd "$APP" && py -m mcmanagerbot.tools backup);;
  restore)
    need_root; f="${1:-}"; [[ -f "$f" ]] || die "Usage: mcmanagerbot restore /path/to/file.db"
    systemctl stop "$SVC"
    ext=""; [[ "$f" == *.gz ]] && ext=".gz"
    staged="$DATA/.restore-staged-$$$ext"
    install -o "$RUN_AS" -g "$RUN_AS" -m 600 "$f" "$staged"
    rc=0; (cd "$APP" && py -m mcmanagerbot.tools restore "$staged") && echo "Restored." || rc=$?
    rm -f "$staged"
    systemctl start "$SVC"
    exit "$rc";;
  update)   do_update;;
  branch)
    need_root
    if [[ -z "${1:-}" ]]; then echo "Following branch: $BRANCH"; exit 0; fi
    [[ "$1" =~ ^[A-Za-z0-9._/-]+$ ]] || die "invalid branch name"
    printf 'REPO=%s\nBRANCH=%s\n' "$REPO" "$1" >"$ETC/install.conf"
    BRANCH="$1"; echo "Now following branch: $BRANCH"; do_update;;
  uninstall) do_uninstall "$@";;
  menu)     menu;;
  *) cat <<H
MCManagerBot commands:
  mcmanagerbot status          service status, version and branch
  mcmanagerbot version         current version
  mcmanagerbot logs [N]        live log
  mcmanagerbot restart|stop|start
  mcmanagerbot update          update (backs up first, rolls back automatically on failure)
  mcmanagerbot branch [NAME]   show / switch the branch this server follows (e.g. main), then update
  mcmanagerbot config          edit the settings file (.env) and restart
  mcmanagerbot backup          backup the database now
  mcmanagerbot restore FILE    restore a backup
  mcmanagerbot uninstall [--purge] [--yes]
                               remove the bot; --purge also deletes settings, database and backups
  mcmanagerbot menu            interactive menu (also shown when run without arguments in a terminal)
H
  ;;
esac
