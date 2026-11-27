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
    assert n == 7                    # ads + service + channel + group + support + service payment + donate
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a db")
    import pytest
    with pytest.raises(SystemExit):
        tools.restore(bad, db)


async def test_online_backup_api(h, tmp_path):
    await h.ctx.db.connect() if h.ctx.db._conn is None else None
    await h.ctx.db.backup_to(tmp_path / "x" / "o.db")
    assert sqlite3.connect(tmp_path / "x" / "o.db").execute("SELECT COUNT(*) FROM users").fetchone() is not None
