"""Panel conveniences: 🛡 profiles, 📜 history and ⏪ undo, 🧪 rules test, 🧭 path, ⭐️ shortcuts and 🔎 settings search."""
import json
import time

from conftest import OWNER
from helpers import callbacks
from mcmanagerbot.group.common import groups
from mcmanagerbot.group.profiles import PROFILES
from aiogram.types import User
from test_groups import (ADMIN, GROUP, MEMBER, _fresh, _fresh_memory, feed, gmsg, install_admins,  # noqa: F401
                         last_markup, press_group, say, setup_group)


async def conf(h):
    return await groups(h.ctx).conf(GROUP)


async def entries(h):
    return await h.ctx.db.fetchall("SELECT * FROM setting_history WHERE scope=? ORDER BY id", (f"g:{GROUP}",))


def undo_cb(h):
    return next((c for c in callbacks(h) if c.startswith("adm:undo:")), None)


# ---- 🛡 profiles ----------------------------------------------------------------------------------------------------
async def test_a_profile_shows_its_changes_applies_them_and_one_tap_takes_it_back(h):
    await setup_group(h)
    before = await conf(h)
    await h.press(f"adm:gp:{GROUP}", uid=OWNER)
    assert f"adm:gp:{GROUP}:strict" in callbacks(h)
    await h.press(f"adm:gp:{GROUP}:strict", uid=OWNER)
    text = h.screen()[0]
    assert "عوض می‌شود" in text and "کپچا" in text and f"adm:gp:{GROUP}:strict:ok" in callbacks(h)
    assert (await conf(h))["warn_mode"] == before["warn_mode"]                  # nothing yet
    await h.press(f"adm:gp:{GROUP}:strict:ok", uid=OWNER)
    now = await conf(h)
    assert {k: now[k] for k in PROFILES["strict"][2]} == PROFILES["strict"][2]
    assert now["welcome"] == before["welcome"] and now["log_chat"] == before["log_chat"]
    assert len(await entries(h)) == 1
    await h.press(undo_cb(h), uid=OWNER)
    assert await conf(h) == before
    assert (await entries(h))[0]["undone"] == 1


async def test_the_intro_offers_profiles_to_group_admins_only(h):
    install_admins(h, {ADMIN: "admin", OWNER: "creator"})
    await feed(h, gmsg(OWNER, new_chat_members=[User(id=h.bot.id, is_bot=True, first_name="bot")]))
    assert {b["callback_data"] for b in last_markup(h)} == {"gp:open", "gp:normal", "gp:strict"}
    await press_group(h, MEMBER, "gp:strict")
    assert (await conf(h))["warn_limit"] != 3
    await press_group(h, ADMIN, "gp:strict")
    assert (await conf(h))["warn_limit"] == 3 and (await entries(h))[-1]["by"] == ADMIN


# ---- 📜 history / ⏪ undo ------------------------------------------------------------------------------------------
async def test_quick_presses_are_one_entry_and_the_history_reverts_it(h):
    await setup_group(h)
    for _ in range(3):
        await h.press(f"adm:gs:{GROUP}:warn_limit:+", uid=OWNER)
    rows = await entries(h)
    assert len(rows) == 1 and json.loads(rows[0]["old"]) == {"warn_limit": 4} and json.loads(rows[0]["new"]) == {"warn_limit": 7}
    assert undo_cb(h) == f"adm:undo:{rows[0]['id']}:adm:g:{GROUP}:wr"                    # under the redrawn screen
    await h.press(f"adm:gy:{GROUP}", uid=OWNER)
    assert "4 ← 7" in h.screen()[0] and "U1001" in h.screen()[0]
    await h.press(f"adm:gyu:{GROUP}:{rows[0]['id']}:0", uid=OWNER)
    assert (await conf(h))["warn_limit"] == 4


async def test_pressing_back_to_the_start_leaves_no_entry(h):
    await setup_group(h)
    await h.press(f"adm:gs:{GROUP}:captcha_on:t", uid=OWNER)
    await h.press(f"adm:gs:{GROUP}:captcha_on:t", uid=OWNER)
    assert not await entries(h) and undo_cb(h) is None


async def test_an_older_change_is_not_undone_over_a_newer_one(h):
    await setup_group(h)
    await h.press(f"adm:gs:{GROUP}:warn_limit:+", uid=OWNER)
    first = (await entries(h))[0]["id"]
    await h.ctx.db.execute("UPDATE setting_history SET ts=ts-3600")          # long ago: the next press is a new entry
    await h.press(f"adm:gs:{GROUP}:warn_limit:+", uid=OWNER)
    assert len(await entries(h)) == 2
    await h.press(f"adm:undo:{first}", uid=OWNER)
    assert (await conf(h))["warn_limit"] == 6


async def test_a_group_command_is_recorded_with_its_author(h):
    await setup_group(h)
    await say(h, ADMIN, "/lock link")
    rows = await entries(h)
    assert rows and rows[-1]["by"] == ADMIN and json.loads(rows[-1]["new"]) == {"locks": ["link"]}


async def test_a_bot_setting_change_can_be_undone(h):
    await h.press("adm:st:t:maintenance", uid=OWNER)
    assert h.ctx.settings.get("maintenance")
    await h.press(undo_cb(h), uid=OWNER)
    assert not h.ctx.settings.get("maintenance")
    assert "adm:st:t:maintenance" in callbacks(h)                                   # the same screen again


async def test_bookkeeping_and_scheduler_changes_are_not_recorded(h):
    await setup_group(h)
    await groups(h.ctx).set(GROUP, last_error="x", warn_limit=9)                     # no person behind it
    assert not await entries(h)


# ---- 🧪 rules test ------------------------------------------------------------------------------------------------------
async def test_the_rules_test_names_the_lock_or_word_and_does_nothing(h):
    await setup_group(h)
    await groups(h.ctx).set(GROUP, locks=["link"])
    await h.press(f"adm:gt:{GROUP}:m", uid=OWNER)
    await h.say("ببین https://example.com", uid=OWNER)
    assert "قفل «لینک»" in h.screen()[0]
    await h.press(f"adm:gt:{GROUP}:m", uid=OWNER)
    await h.say("تو کیر", uid=OWNER)
    assert "کلمه‌ی ممنوع" in h.screen()[0]
    await h.press(f"adm:gt:{GROUP}:m", uid=OWNER)
    await h.say("سلام بچه‌ها", uid=OWNER)
    assert "رد می‌شود" in h.screen()[0]
    await h.press(f"adm:gt:{GROUP}:u", uid=OWNER)
    await h.say(str(ADMIN), uid=OWNER)
    assert "مدیر گروه است" in h.screen()[0]
    await say(h, MEMBER, "سلام")
    await h.press(f"adm:gt:{GROUP}:u", uid=OWNER)
    await h.say(f"@user{MEMBER}", uid=OWNER)
    assert "عضو عادی" in h.screen()[0] and "اخطارها: 0" in h.screen()[0]


# ---- 🧭 path / ⭐️ shortcuts --------------------------------------------------------------------------------------------
async def test_the_path_is_above_a_screen_opened_with_a_button(h):
    await setup_group(h)
    await h.press(f"adm:g:{GROUP}:wr", uid=OWNER)
    assert h.screen()[0].startswith("<i>⚙️ تنظیمات › 👥 گروه‌ها › 👥 Test Group</i>\n")
    await h.press(f"adm:gs:{GROUP}:warn_limit:+", uid=OWNER)                       # redrawn after a change: still there
    assert h.screen()[0].startswith("<i>⚙️ تنظیمات › 👥 گروه‌ها")
    await h.press("adm:set", uid=OWNER)
    assert not h.screen()[0].startswith("<i>")                                       # nothing above it but the panel


async def test_shortcuts_are_the_most_opened_screens_the_role_may_open(h):
    await setup_group(h)
    for _ in range(3):
        await h.press(f"adm:gl:{GROUP}", uid=OWNER)
        await h.press("adm:ss:sys", uid=OWNER)
    await h.press(f"adm:g:{GROUP}:wr", uid=OWNER)                                     # once: not enough
    await h.press("adm:home", uid=OWNER)
    stars = [c for t, c, _ in sum(h.screen()[1], []) if t.startswith("⭐️")]
    assert set(stars) == {f"adm:gl:{GROUP}", "adm:ss:sys"}
    assert any("قفل‌ها · Test Group" in t for t, _, _ in sum(h.screen()[1], []))
    approver = 7007
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'approver', 0)", (approver,))
    day = int(time.time() // 86400)
    await h.ctx.db.execute("INSERT INTO admin_usage(user_id, key, day, n) VALUES(?,?,?,9)", (approver, "adm:ss:sys", day))
    await h.press("adm:home", uid=approver)
    assert not [t for t, _, _ in sum(h.screen()[1], []) if t.startswith("⭐️")]


# ---- 🔎 settings search -------------------------------------------------------------------------------------------------
async def search_for(h, query):
    await h.press("adm:sr", uid=OWNER)
    await h.say(query, uid=OWNER)
    return callbacks(h)


async def test_search_finds_bot_and_group_settings(h):
    await setup_group(h)
    assert "adm:ss:sys" in await search_for(h, "حالت تعمیر")
    assert f"adm:g:{GROUP}:c" in await search_for(h, "کپچا")                  # one group: straight there
    assert f"adm:gl:{GROUP}" in await search_for(h, "قفل فوروارد")
    await h.ctx.db.execute("INSERT INTO groups(chat_id, title, active, conf, added_at) VALUES(-200, 'Other', 1, '{}', 0)")
    found = await search_for(h, "کپچا")
    pick = next(c for c in found if c.startswith("adm:sgp:"))
    await h.press(pick, uid=OWNER)
    assert {f"adm:g:{GROUP}:c", "adm:g:-200:c"} <= set(callbacks(h))
    assert not [c for c in await search_for(h, "42") if c.startswith(("adm:ss", "adm:sgp", "adm:g:"))]
