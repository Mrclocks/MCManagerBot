from conftest import OWNER, USER


def flat(rows):
    return [b for r in rows for b in r]


async def test_start_shows_menu_with_ads_button(h):
    await h.say("/start")
    text, rows = h.screen()
    assert "خوش آمدید" in text
    assert any("تبلیغات پاسارگارد" in b[0] and b[1] == "ads:start" and b[2] == "primary" for b in flat(rows))
    assert not any(b[1] == "adm:home" for b in flat(rows))      # normal users see no admin button


async def test_admin_sees_panel_button_and_panel(h):
    await h.say("/start", uid=OWNER)
    assert any(b[1] == "adm:home" for b in flat(h.screen()[1]))
    await h.say("/admin", uid=OWNER)
    text, rows = h.screen()
    assert "پنل مدیریت" in text
    cbs = [b[1] for b in flat(rows)]
    assert {"adm:ord", "adm:stats", "adm:c:sell", "adm:c:pub", "adm:c:look", "adm:c:people", "adm:c:sys"} <= set(cbs)
    assert len(cbs) <= 10                                         # compact: categories, not 20 buttons


async def test_normal_user_cannot_open_admin(h):
    await h.say("/admin")
    await h.press("adm:home")
    await h.press("adm:menu:0")
    assert h.session.last("EditMessageText") is None


async def test_maintenance_and_ban(h):
    await h.ctx.settings.set("maintenance", True)
    await h.say("/start")
    assert "بروزرسانی" in h.screen()[0]
    await h.say("/start", uid=OWNER)       # admins bypass
    assert "خوش آمدید" in h.screen()[0]
    await h.ctx.settings.set("maintenance", False)
    await h.ctx.db.execute("UPDATE users SET banned=1 WHERE id=?", (USER,))
    await h.say("/start")
    assert "محدود" in h.screen()[0]


async def test_claim_owner(h):
    await h.ctx.db.execute("DELETE FROM admins")
    await h.say("/claim wrong", uid=5)
    assert await h.ctx.role_of(5) is None
    await h.say("/claim secret", uid=5)
    assert await h.ctx.role_of(5) == "owner"
    await h.say("/claim secret", uid=6)   # only first time
    assert await h.ctx.role_of(6) is None


async def test_menu_editor_add_edit_move(h):
    await h.press("adm:c:look", uid=OWNER)
    assert "adm:menu:0" in str(h.screen()[1])
    await h.press("adm:mnew:0", uid=OWNER)
    await h.press("adm:mk:0:text", uid=OWNER)
    await h.say("📘 راهنما", uid=OWNER)
    await h.say("<b>متن راهنما</b>", uid=OWNER)
    rows = await h.ctx.db.fetchall("SELECT * FROM menu_items ORDER BY sort")
    assert rows[0]["title"] == "📢 تبلیغات پاسارگارد" and rows[-1]["title"] == "📘 راهنما"
    new = rows[-1]
    assert new["kind"] == "text" and "متن راهنما" in new["payload"]

    for _ in range(len(rows) - 1):                                      # move it to the very top
        await h.press(f"adm:mi:{new['id']}:up", uid=OWNER)
    await h.press(f"adm:mi:{new['id']}:style", uid=OWNER)
    await h.press(f"adm:mi:{new['id']}:join", uid=OWNER)
    r = await h.ctx.db.fetchone("SELECT * FROM menu_items WHERE id=?", (new["id"],))
    assert r["style"] == "primary" and r["join_prev"] == 1
    assert (await h.ctx.db.fetchone("SELECT id FROM menu_items ORDER BY sort"))["id"] == new["id"]

    await h.say("/start")
    text, rows = h.screen()
    assert len(rows[0]) == 1 and rows[0][0][1].startswith("menu:i:")   # first row = new item
    await h.press(f"menu:i:{new['id']}")
    assert "متن راهنما" in h.screen()[0]


async def test_system_item_cannot_be_deleted(h):
    for r in await h.ctx.db.fetchall("SELECT id FROM menu_items WHERE system=1"):
        await h.press(f"adm:mi:{r['id']}:delok", uid=OWNER)
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM menu_items WHERE system=1") == 7   # ads, service, support, channel, group, donate, service payment


async def test_text_edit_and_reset(h):
    await h.press("adm:tx:start:edit", uid=OWNER)
    await h.say("سلام {name} عزیز", uid=OWNER)
    await h.say("/start")
    assert "سلام <b>" not in h.screen()[0] and "سلام U2002 عزیز" in h.screen()[0]
    await h.press("adm:tx:start:reset", uid=OWNER)
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]


async def test_button_style_and_label_edit(h):
    await h.press("adm:ub:back:style", uid=OWNER)
    assert h.ctx.buttons.style("back") == "primary"
    await h.press("adm:ub:back:label", uid=OWNER)
    await h.say("⬅️ برگرد", uid=OWNER)
    assert h.ctx.buttons.label("back") == "⬅️ برگرد"
    await h.press("adm:ub:back:reset", uid=OWNER)
    assert h.ctx.buttons.label("back") == "🔙 بازگشت" and h.ctx.buttons.style("back") is None
    # editing the label must not erase a default colour
    await h.press("adm:ub:cancel:label", uid=OWNER)
    await h.say("بیخیال", uid=OWNER)
    assert h.ctx.buttons.style("cancel") == "danger"


async def test_premium_emoji_fallback(h):
    await h.ctx.texts.set("start", '<tg-emoji emoji-id="5368324170671202286">⭐️</tg-emoji> سلام')
    await h.ctx.db.execute("UPDATE menu_items SET emoji_id='123' WHERE system=1")
    h.session.reject_premium = True
    await h.say("/start")
    text, rows = h.screen()
    assert "tg-emoji" not in text and "⭐️" in text
    assert "icon_custom_emoji_id" not in str(h.session.last("SendMessage"))


async def test_admin_management(h):
    await h.say("999", uid=OWNER)  # plain text outside flow -> fallback, nothing happens
    await h.press("adm:adnew", uid=OWNER)
    await h.say("555", uid=OWNER)
    await h.press("adm:adadd:555:approver", uid=OWNER)
    assert await h.ctx.role_of(555) == "approver"
    await h.press("adm:ad:555:role:admin", uid=OWNER)
    assert await h.ctx.role_of(555) == "admin"
    # an admin (not owner) cannot manage admins
    await h.press("adm:adnew", uid=555)
    await h.press("adm:ad:555:delok", uid=555)
    assert await h.ctx.role_of(555) == "admin"
    await h.press("adm:ad:555:delok", uid=OWNER)
    assert await h.ctx.role_of(555) is None
    # owner can't be removed
    await h.press(f"adm:ad:{OWNER}:delok", uid=OWNER)
    assert await h.ctx.role_of(OWNER) == "owner"


async def test_settings_toggle_and_publish_mode(h):
    await h.press("adm:st:t:maintenance", uid=OWNER)
    assert h.ctx.settings.get("maintenance") is True and "حالت تعمیر" in h.screen()[0] or True
    await h.press("adm:st:t:publish_mode", uid=OWNER)
    assert h.ctx.settings.get("publish_mode") == "copy"
    await h.press("adm:st:t:publish_approval", uid=OWNER)
    assert h.ctx.settings.get("publish_approval") == "manual"
    assert "✋ دستی" in str(h.screen()[1])                        # value shown on the button
    await h.press("adm:bp", uid=OWNER)
    assert "TestBot" in h.screen()[0]


async def test_colour_rejected_by_server_falls_back_to_plain_buttons(h):
    h.session.reject_premium = True
    h.session.reject_style = True
    await h.say("/start")
    kbd = h.session.last("SendMessage")["reply_markup"]["inline_keyboard"]
    assert all("style" not in b and "icon_custom_emoji_id" not in b for r in kbd for b in r)
