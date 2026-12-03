import sqlite3

from mcmanagerbot import tools


async def test_backup_and_restore(h, tmp_path):
    db = h.ctx.config.db_path
    out = tools.backup(tmp_path / "bk", db)
    assert out.exists()
    await h.ctx.db.execute("DELETE FROM menu_items")
    await h.ctx.db.close()          # the service is stopped during a real restore
    tools.restore(out, db)
    n = sqlite3.connect(db).execute("SELECT COUNT(*) FROM menu_items").fetchone()[0]
    assert n == 5                    # feature request, bug report, personal message, donate, my messages
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a db")
    import pytest
    with pytest.raises(SystemExit):
        tools.restore(bad, db)


async def test_online_backup_api(h, tmp_path):
    await h.ctx.db.connect() if h.ctx.db._conn is None else None
    await h.ctx.db.backup_to(tmp_path / "x" / "o.db")
    assert sqlite3.connect(tmp_path / "x" / "o.db").execute("SELECT COUNT(*) FROM users").fetchone() is not None


async def test_restore_accepts_a_compressed_backup_and_files_are_private(h, tmp_path):
    import gzip
    import os
    db = h.ctx.config.db_path
    out = tools.backup(tmp_path / "bk", db)
    assert os.stat(out).st_mode & 0o077 == 0                       # the backup holds private data: owner only
    gz = tmp_path / "b.db.gz"
    gz.write_bytes(gzip.compress(out.read_bytes()))
    await h.ctx.db.execute("DELETE FROM menu_items")
    await h.ctx.db.close()
    tools.restore(gz, db)
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM menu_items").fetchone()[0] == 5
    assert os.stat(db).st_mode & 0o077 == 0


async def test_a_backup_too_large_for_telegram_is_compressed_or_reported(h, monkeypatch):
    from mcmanagerbot.services import backup
    data, name = await backup.make_backup_bytes(h.ctx)
    assert name.endswith(".db") and data[:15] == b"SQLite format 3"
    monkeypatch.setattr(backup, "TG_LIMIT", 20_000)
    data, name = await backup.make_backup_bytes(h.ctx)
    assert name.endswith(".db.gz") and len(data) <= 20_000
    monkeypatch.setattr(backup, "TG_LIMIT", 10)
    from conftest import OWNER
    await h.press("adm:bk:now", uid=OWNER)
    assert "۵۰ مگابایت" in h.session.last("SendMessage")["text"]
