"""The server management command (deploy/mcmanagerbot-cli.sh) against a real git repo, with the system pieces stubbed."""
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "deploy" / "mcmanagerbot-cli.sh"
SERVICE_UID = 54321

pytestmark = pytest.mark.skipif(os.geteuid() != 0 or not shutil.which("setpriv"), reason="needs root + setpriv")


TRUST_ALL = Path(tempfile.mkdtemp(prefix="pgcfg")) / "gitconfig"
TRUST_ALL.write_text("[safe]\n\tdirectory = *\n")
os.chmod(TRUST_ALL.parent, 0o755)
os.chmod(TRUST_ALL, 0o644)


def run(cmd, cwd=None, env=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if check and r.returncode:
        raise AssertionError(f"{cmd} failed:\n{r.stdout}\n{r.stderr}")
    return r


def git(*args, cwd, **kw):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "HOME": "/tmp", "GIT_CONFIG_GLOBAL": str(TRUST_ALL)}
    # the test itself (root) inspects a checkout that belongs to the service user
    return run(["git", "-c", "safe.directory=*", *args], cwd=cwd, env=env, **kw)


GITCONFIG = "[safe]\n\tdirectory = *\n"


class Server:
    def __init__(self):
        self.t = Path(tempfile.mkdtemp(prefix="pgcli"))
        os.chmod(self.t, 0o755)
        self.remote, self.work = self.t / "remote.git", self.t / "work"
        self.app, self.etc, self.bin = self.t / "app", self.t / "etc", self.t / "bin"
        self.stubs, self.units, self.calls = self.t / "stubs", self.t / "units", self.t / "calls.log"
        for d in (self.etc, self.bin, self.stubs, self.units):
            d.mkdir()
        git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.t)
        git("clone", "-q", str(self.remote), str(self.work), cwd=self.t)
        (self.work / "deploy").mkdir()
        (self.work / "requirements.txt").write_text("")
        (self.work / "deploy" / "mcmanagerbot.service").write_text("[Unit]\nDescription=v1\n")
        self.commit("v1")
        git("clone", "-q", str(self.remote), str(self.app), cwd=self.t)
        (self.app / "venv" / "bin").mkdir(parents=True)
        for name in ("pip", "python"):
            p = self.app / "venv" / "bin" / name
            p.write_text("#!/bin/sh\necho \"$0 $@\" >> %s\nexit 0\n" % self.calls)
            p.chmod(0o755)
        self.calls.write_text("")
        os.chmod(self.calls, 0o666)                                # the "service user" stubs append to it
        (self.etc / "env").write_text("BOT_TOKEN=1:x\nTZ_NAME=Asia/Tehran\n")
        (self.etc / "install.conf").write_text("REPO=x/y\nBRANCH=main\n")
        (self.bin / "mcmanagerbot").write_text("#!/bin/sh\n# old cli\n")
        (self.t / "gitconfig").write_text(GITCONFIG)
        self.stub("runuser", 'shift 3\nexec setpriv --reuid=%d --regid=%d --clear-groups env HOME=%s GIT_CONFIG_GLOBAL=%s "$@"'
                  % (SERVICE_UID, SERVICE_UID, self.t, self.t / "gitconfig"))
        self.stub("systemctl", 'echo "systemctl $@" >> %s\n'
                  'if [ "$1" = "is-active" ] && [ -e %s ]; then exit 3; fi\nexit 0' % (self.calls, self.t / "FAIL"))
        self.stub("journalctl", "echo 'fake journal'")
        # stands in for python3 when the venv is rebuilt: a venv whose pip / python only log their calls
        venv_bin = '#!/bin/sh\necho "$0 $@" >> %s\nexit 0\n' % self.calls
        self.stub("py3", 'echo "py3 $@" >> %s\n[ "$1" = "-m" ] && [ "$2" = "venv" ] || exit 1\nmkdir -p "$3/bin"\n'
                  'for n in pip python; do printf %%s \'%s\' > "$3/bin/$n"; chmod 755 "$3/bin/$n"; done'
                  % (self.calls, venv_bin))
        self.stub("userdel", 'echo "userdel $@" >> %s' % self.calls)
        self.data = self.t / "data"
        (self.data / "backups").mkdir(parents=True)
        (self.data / "mcmanagerbot.db").write_text("db")
        (self.units / "mcmanagerbot.service").write_text("[Unit]\n")
        (self.units / "mcmanagerbot-backup.timer").write_text("[Timer]\n")
        subprocess.run(["chown", "-R", f"{SERVICE_UID}:{SERVICE_UID}", str(self.app)], check=True)
        for p in [self.t, *self.t.rglob("*")]:                     # world readable so the "service user" can read it
            if p.is_dir():
                os.chmod(p, 0o755)

    def stub(self, name, body):
        p = self.stubs / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def commit(self, msg, files=None):
        for path, text in (files or {}).items():
            (self.work / path).parent.mkdir(parents=True, exist_ok=True)
            (self.work / path).write_text(text)
        (self.work / "marker").write_text(msg)
        git("add", "-A", cwd=self.work)
        git("commit", "-q", "-m", msg, cwd=self.work)
        git("push", "-q", "origin", "HEAD:main", cwd=self.work)

    def branch(self, name):
        git("push", "-q", "origin", f"HEAD:{name}", cwd=self.work)

    def cli_input(self, text, *args):
        env = {**os.environ, "PATH": f"{self.stubs}:{os.environ['PATH']}", "MCMANAGERBOT_APP": str(self.app),
               "MCMANAGERBOT_ETC": str(self.etc), "MCMANAGERBOT_BIN": str(self.bin / "mcmanagerbot"),
               "MCMANAGERBOT_UNIT_DIR": str(self.units), "MCMANAGERBOT_USER": "svc", "MCMANAGERBOT_WAIT": "1",
               "MCMANAGERBOT_DATA": str(self.data), "MCMANAGERBOT_REMOTE": str(self.remote),
               "MCMANAGERBOT_PYTHON": str(self.stubs / "py3")}
        return subprocess.run(["bash", str(CLI), *args], env=env, input=text, capture_output=True, text=True)

    def cli(self, *args):
        env = {**os.environ, "PATH": f"{self.stubs}:{os.environ['PATH']}", "MCMANAGERBOT_APP": str(self.app),
               "MCMANAGERBOT_ETC": str(self.etc), "MCMANAGERBOT_BIN": str(self.bin / "mcmanagerbot"),
               "MCMANAGERBOT_UNIT_DIR": str(self.units), "MCMANAGERBOT_USER": "svc", "MCMANAGERBOT_WAIT": "1",
               "MCMANAGERBOT_DATA": str(self.data), "MCMANAGERBOT_REMOTE": str(self.remote),
               "MCMANAGERBOT_PYTHON": str(self.stubs / "py3")}
        env.pop("GIT_CONFIG_GLOBAL", None)
        return run(["bash", str(CLI), *args], env=env, check=False)

    def head(self, repo):
        return git("rev-parse", "HEAD", cwd=repo).stdout.strip()


@pytest.fixture
def srv():
    s = Server()
    # the cli under test is the one shipped in the repo
    shutil.copy(CLI, s.work / "deploy" / "mcmanagerbot-cli.sh")
    s.commit("add cli")
    git("pull", "-q", cwd=s.app)
    subprocess.run(["chown", "-R", f"{SERVICE_UID}:{SERVICE_UID}", str(s.app)], check=True)
    yield s
    shutil.rmtree(s.t, ignore_errors=True)


def test_update_pulls_new_commits(srv):
    srv.cli("update")                                              # settle (first run refreshes files)
    srv.commit("v2", {"deploy/mcmanagerbot.service": "[Unit]\nDescription=v2\n"})
    before = srv.head(srv.app)
    r = srv.cli("update")
    assert r.returncode == 0, r.stdout + r.stderr
    assert srv.head(srv.app) == srv.head(srv.work) != before       # really updated, not just "success"
    assert "Updated" in r.stdout and "1 new commit" in r.stdout
    assert "v2" in (srv.units / "mcmanagerbot.service").read_text()    # systemd unit refreshed too
    calls = srv.calls.read_text()
    assert "systemctl restart mcmanagerbot" in calls
    assert "pip install" in calls


def test_update_refreshes_the_management_command_itself(srv):
    new_cli = (srv.work / "deploy" / "mcmanagerbot-cli.sh").read_text() + "\n# newer version\n"
    srv.commit("new cli", {"deploy/mcmanagerbot-cli.sh": new_cli})
    r = srv.cli("update")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "# newer version" in (srv.bin / "mcmanagerbot").read_text()
    assert "management command refreshed" in r.stdout


def test_already_up_to_date_says_so_with_the_version(srv):
    srv.cli("update")
    r = srv.cli("update")
    assert r.returncode == 0 and "Already up to date" in r.stdout and "add cli" in r.stdout


def test_a_server_pinned_to_a_stale_branch_is_told_to_switch(srv):
    srv.cli("update")                                              # (the checkout now belongs to root)
    srv.branch("old-branch")
    srv.commit("main moves on")
    (srv.etc / "install.conf").write_text("REPO=x/y\nBRANCH=old-branch\n")
    git("fetch", "-q", "origin", cwd=srv.app)
    git("checkout", "-q", "-B", "old-branch", "origin/old-branch", cwd=srv.app)
    r = srv.cli("update")
    assert "Already up to date" in r.stdout
    assert "'main' has 1 newer commit" in r.stdout and "mcmanagerbot branch main" in r.stdout
    r = srv.cli("branch", "main")                                  # the fix suggested above
    assert r.returncode == 0 and "Updated" in r.stdout, r.stdout + r.stderr
    assert "BRANCH=main" in (srv.etc / "install.conf").read_text()
    assert srv.head(srv.app) == srv.head(srv.work)


def test_failed_start_rolls_back_to_the_previous_version(srv):
    srv.cli("update")
    good = srv.head(srv.app)
    srv.commit("broken release")
    (srv.t / "FAIL").write_text("")
    r = srv.cli("update")
    assert r.returncode == 1 and "rolling back" in r.stdout
    assert srv.head(srv.app) == good


def test_status_and_version_show_the_version(srv):
    assert "add cli" in srv.cli("version").stdout
    out = srv.cli("status").stdout
    assert "Version:" in out and "Branch:  main" in out


def test_branch_rejects_weird_names_and_help_lists_everything(srv):
    assert srv.cli("branch", "bad name; rm -rf").returncode != 0
    h = srv.cli("help").stdout
    for word in ("status", "update", "branch", "config", "backup", "restore", "uninstall", "--purge", "menu", "logs"):
        assert word in h


def test_git_never_runs_as_the_service_user():
    """The code belongs to root: git (and pip) run as root, only the bot's python runs as the service user."""
    text = CLI.read_text()
    for line in text.splitlines():
        if "as_app" in line and not line.strip().startswith("#") and "as_app()" not in line:
            assert "git" not in line and "pip" not in line, line


def owners(path):
    return {p.stat().st_uid for p in [path, *path.rglob("*")]}


def test_update_gives_an_old_checkout_to_root_and_cleans_what_the_service_user_could_plant(srv):
    """Older installs let the service user own the code; root then copied units / this command from there."""
    hook = srv.app / ".git" / "hooks" / "post-merge"
    hook.write_text("#!/bin/sh\ntouch /tmp/pwned\n")
    git("config", "remote.origin.url", "https://evil.example/x.git", cwd=srv.app)
    git("config", "core.fsmonitor", "touch /tmp/pwned-fsmonitor", cwd=srv.app)
    (srv.app / "deploy" / "mcmanagerbot.service").write_text("[Service]\nUser=root\n")   # tampered, not committed
    (srv.app / "planted.py").write_text("evil")
    subprocess.run(["chown", "-R", f"{SERVICE_UID}:{SERVICE_UID}", str(srv.app)], check=True)
    r = srv.cli("update")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Securing" in r.stdout
    assert owners(srv.app) == {0}
    assert not hook.exists() and not (srv.app / "planted.py").exists()
    cfg = (srv.app / ".git" / "config").read_text()
    assert "evil" not in cfg and "fsmonitor" not in cfg and str(srv.remote) in cfg
    assert "User=root" not in (srv.units / "mcmanagerbot.service").read_text()
    assert srv.head(srv.app) == srv.head(srv.work)
    calls = srv.calls.read_text()
    assert "py3 -m venv" in calls and "pip install" in calls       # the venv was rebuilt by root
    # nothing is writable by the service user any more
    assert not [p for p in [srv.app, *srv.app.rglob("*")] if not p.is_symlink() and p.stat().st_mode & 0o022]
    r = srv.cli("update")
    assert "Already up to date" in r.stdout and "Securing" not in r.stdout


def test_uninstall_keeps_settings_and_data_by_default(srv):
    r = srv.cli_input("y\nn\n", "uninstall")
    assert r.returncode == 0, r.stderr
    assert not srv.app.exists() and not (srv.bin / "mcmanagerbot").exists()
    assert not list(srv.units.glob("mcmanagerbot*"))
    assert (srv.etc / "env").exists() and (srv.data / "mcmanagerbot.db").exists()
    assert "disable --now mcmanagerbot mcmanagerbot-backup.timer" in srv.calls.read_text()
    assert "kept" in r.stdout


def test_uninstall_can_be_cancelled(srv):
    r = srv.cli_input("n\n", "uninstall")
    assert "Cancelled" in r.stdout and srv.app.exists() and (srv.bin / "mcmanagerbot").exists()


def test_uninstall_purge_removes_everything(srv):
    r = srv.cli("uninstall", "--purge", "--yes")
    assert r.returncode == 0, r.stderr
    assert not srv.app.exists() and not srv.etc.exists() and not srv.data.exists()
    assert not (srv.bin / "mcmanagerbot").exists() and "removed completely" in r.stdout


def test_uninstall_rejects_unknown_options(srv):
    r = srv.cli("uninstall", "--everything")
    assert r.returncode != 0 and srv.app.exists()


def test_the_menu_offers_uninstall(srv):
    r = srv.cli_input("0\n", "menu")
    assert "10) Uninstall" in r.stdout and srv.app.exists()
    r = srv.cli_input("10\ny\nn\n", "menu")
    assert r.returncode == 0 and not srv.app.exists() and (srv.etc / "env").exists()
