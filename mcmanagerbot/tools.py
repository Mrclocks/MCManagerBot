"""Maintenance commands: python -m mcmanagerbot.tools backup | restore FILE | changed FILE."""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from .config import load_config


def backup(dest_dir: Path, db_path: Path, keep: int = 14) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"mcmanagerbot-{time.strftime('%Y%m%d-%H%M%S')}.db"
    os.close(os.open(out, os.O_WRONLY | os.O_CREAT, 0o600))      # the database holds private data: owner only
    os.chmod(out, 0o600)
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(out)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    for old in sorted(dest_dir.glob("mcmanagerbot-*.db"))[:-keep]:
        old.unlink(missing_ok=True)
    return out


def _keep_current(db_path: Path, before: Path) -> None:
    """A complete copy of the database about to be replaced: what is still only in its -wal file is included."""
    before.unlink(missing_ok=True)
    os.close(os.open(before, os.O_WRONLY | os.O_CREAT, 0o600))
    src = dst = None
    try:
        src, dst = sqlite3.connect(db_path), sqlite3.connect(before)
        with dst:
            src.backup(dst)
    except sqlite3.DatabaseError:                       # damaged (perhaps why it is being restored): keep it as it is
        if dst is not None:
            dst.close()
            dst = None
        shutil.copy2(db_path, before)
        wal = Path(str(db_path) + "-wal")
        if wal.exists():
            shutil.copy2(wal, str(before) + "-wal")
    finally:
        for con in (src, dst):
            if con is not None:
                con.close()
    os.chmod(before, 0o600)


def restore(src: Path, db_path: Path) -> None:
    if src.suffix == ".gz":                     # a backup the bot compressed to fit Telegram's file limit
        import gzip
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            plain = Path(d) / "restore.db"
            try:
                with gzip.open(src, "rb") as f, open(plain, "wb") as out:
                    shutil.copyfileobj(f, out)
            except (OSError, EOFError) as e:
                raise SystemExit("backup file is not a valid MCManagerBot database") from e
            return restore(plain, db_path)
    try:
        con = sqlite3.connect(src)
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        has_schema = con.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone()
        con.close()
    except sqlite3.DatabaseError:
        ok, has_schema = "bad", None
    if ok != "ok" or not has_schema:
        raise SystemExit("backup file is not a valid MCManagerBot database")
    if db_path.exists():
        _keep_current(db_path, db_path.with_suffix(".db.before-restore"))
    staged = Path(str(db_path) + ".restoring")          # (copied first, then put in place: a full disk loses nothing)
    try:
        shutil.copy2(src, staged)
        os.chmod(staged, 0o600)
    except OSError:
        staged.unlink(missing_ok=True)
        raise
    for ext in ("-wal", "-shm"):
        Path(str(db_path) + ext).unlink(missing_ok=True)
    os.replace(staged, db_path)


def schema_version(path: Path) -> int:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()


def schema_changed(src: Path, db_path: Path) -> bool:
    """The live database's schema differs from the backup's (a newer version migrated it). Used by a failed update's
    rollback: only then must the backup be restored, otherwise the live database (with everything written since
    the backup) is kept."""
    if not db_path.exists():
        return True
    try:
        return schema_version(db_path) != schema_version(src)
    except sqlite3.DatabaseError:
        return True


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    cfg = load_config()
    if cmd == "backup":
        print(backup(cfg.backup_dir, cfg.db_path))
    elif cmd == "restore" and len(argv) == 2:
        restore(Path(argv[1]), cfg.db_path)
        print("restored")
    elif cmd == "changed" and len(argv) == 2:           # exit 0: the schema changed since that backup
        changed = schema_changed(Path(argv[1]), cfg.db_path)
        print("changed" if changed else "same")
        return 0 if changed else 1
    else:
        print("usage: python -m mcmanagerbot.tools backup | restore FILE | changed FILE")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
