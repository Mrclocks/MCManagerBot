"""Main menu, admin panel, roles, editors (menu, texts, buttons) and premium-emoji / colour fallbacks."""
from conftest import OWNER, USER
from helpers import back_of, buttons, callbacks, flat


async def test_start_shows_exactly_the_four_main_sections(h):
    await h.say("/start")
    text, rows = h.screen()
    assert "خوش آمدید" in text and "MrClock" in text
    main = flat(rows)
    assert [(b[0], b[1]) for b in main] == [("💡 درخواست فیچر", "tk:new:feature"), ("🐞 گزارش باگ", "tk:new:bug"),
                                            ("✉️ پیام شخصی", "tk:new:pm"), ("💝 دونیت", "pay:open:donate"),
                                            ("📨 پیام‌های من", "tk:mine")]
    assert [len(r) for r in rows][:3] == [2, 2, 1]             # feature + bug, personal message + donate, my messages
    assert not any(b[1] == "adm:home" for b in flat(rows))     # normal users see no admin button


async def test_admin_sees_panel_button_and_panel(h):
    await h.say("/start", uid=OWNER)
    assert "adm:home" in callbacks(h)
    await h.say("/admin", uid=OWNER)
    text, rows = h.screen()
    assert "پنل مدیریت" in text
    cbs = set(callbacks(h))
    assert [[b[1] for b in r] for r in rows] == [["adm:in"], ["adm:sr", "adm:pq:h"], ["adm:set", "adm:stats"],
                                                 ["menu:home"]]                  # four doors
    await h.press("adm:set", uid=OWNER)                          # everything set up once lives under ⚙️
    assert {"adm:c:pay", "adm:c:look", "adm:c:people", "adm:c:sys", "adm:cn"} <= set(callbacks(h))
    await h.press("adm:c:sys", uid=OWNER)
    assert back_of(h) == "adm:set"


async def test_normal_user_cannot_open_admin(h):
    await h.say("/admin")
    await h.press("adm:home")
    await h.press("adm:menu:0")
    await h.press("tka:k:bug")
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
    assert "adm:home" in callbacks(h)                           # the message carries its next step
    await h.say("/claim secret", uid=6)   # only first time
    assert await h.ctx.role_of(6) is None


async def test_menu_editor_add_edit_move(h):
    await h.press("adm:c:look", uid=OWNER)
    assert "adm:menu:0" in callbacks(h)
    await h.press("adm:mnew:0", uid=OWNER)
    await h.press("adm:mk:0:text", uid=OWNER)
    await h.say("📘 راهنما", uid=OWNER)
    await h.say("<b>متن راهنما</b>", uid=OWNER)
    rows = await h.ctx.db.fetchall("SELECT * FROM menu_items ORDER BY sort")
    assert rows[0]["kind"] == "feature" and rows[-1]["title"] == "📘 راهنما"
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


async def test_text_edit_and_reset(h):
    await h.press("adm:tx:start:edit", uid=OWNER)
    await h.say("سلام {name} عزیز", uid=OWNER)
    await h.say("/start")
    assert "سلام U2002 عزیز" in h.screen()[0]
    await h.press("adm:tx:start:reset", uid=OWNER)
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]


async def test_every_section_description_is_an_editable_text(h):
    """The description of each section (shown with its category picker) is a text an admin can edit."""
    await h.press("adm:tx:bug_intro:edit", uid=OWNER)
    await h.say("🐞 باگ جدید را اینجا بفرستید", uid=OWNER)
    await h.press("tk:new:bug")
    assert "باگ جدید را اینجا" in h.screen()[0]
    await h.press("adm:txg:feature", uid=OWNER)
    assert "adm:tx:feature_intro" in callbacks(h)


async def test_button_label_colour_and_premium_emoji_are_editable(h):
    assert h.ctx.buttons.style("back") == "danger"
    await h.press("adm:ub:back:style", uid=OWNER)                 # cycles: danger -> default
    assert h.ctx.buttons.style("back") is None
    await h.press("adm:ub:back:label", uid=OWNER)
    await h.say("⬅️ برگرد", uid=OWNER)
    assert h.ctx.buttons.label("back") == "⬅️ برگرد"
    await h.press("adm:ub:back:reset", uid=OWNER)
    assert h.ctx.buttons.label("back") == "🔙 بازگشت" and h.ctx.buttons.style("back") == "danger"
    # a premium emoji sent with the label becomes the button's icon
    ent = [{"type": "custom_emoji", "offset": 0, "length": 2, "custom_emoji_id": "5368324170671202286"}]
    await h.press("adm:ub:cat_bot:label", uid=OWNER)
    await h.say("⭐️ ربات", uid=OWNER, entities=ent)
    assert h.ctx.buttons.emoji("cat_bot") == "5368324170671202286" and h.ctx.buttons.label("cat_bot") == "ربات"
    assert h.ctx.buttons.style("cat_bot") == "primary"            # editing the label keeps the colour


async def test_premium_emoji_fallback(h):
    await h.ctx.texts.set("start", '<tg-emoji emoji-id="5368324170671202286">⭐️</tg-emoji> سلام')
    await h.ctx.db.execute("UPDATE menu_items SET emoji_id='123' WHERE system=1")
    h.session.reject_premium = True
    await h.say("/start")
    text, rows = h.screen()
    assert "tg-emoji" not in text and "⭐️" in text
    assert "icon_custom_emoji_id" not in str(h.session.last("SendMessage"))


async def test_colour_rejected_by_server_falls_back_to_plain_buttons(h):
    h.session.reject_premium = True
    h.session.reject_style = True
    await h.say("/start")
    kbd = h.session.last("SendMessage")["reply_markup"]["inline_keyboard"]
    assert all("style" not in b and "icon_custom_emoji_id" not in b for r in kbd for b in r)


async def test_admin_management(h):
    await h.press("adm:adnew", uid=OWNER)
    await h.say("555", uid=OWNER)
    await h.press("adm:adadd:555:approver", uid=OWNER)
    assert await h.ctx.role_of(555) == "approver"
    await h.press("adm:ad:555:role:admin", uid=OWNER)
    assert await h.ctx.role_of(555) == "admin"
    await h.press("adm:adnew", uid=555)                         # an admin (not owner) cannot manage admins
    await h.press("adm:ad:555:delok", uid=555)
    assert await h.ctx.role_of(555) == "admin"
    await h.press("adm:ad:555:delok", uid=OWNER)
    assert await h.ctx.role_of(555) is None
    await h.press(f"adm:ad:{OWNER}:delok", uid=OWNER)           # the owner can't be removed
    assert await h.ctx.role_of(OWNER) == "owner"


async def test_settings_toggle_and_numbers(h):
    await h.press("adm:st:t:maintenance", uid=OWNER)
    assert h.ctx.settings.get("maintenance") is True
    assert "🟢 روشن" in str(buttons(h))                            # value shown on the button
    await h.press("adm:st:n:ticket_max_open", uid=OWNER)
    await h.say("۷", uid=OWNER)
    assert h.ctx.settings.get("ticket_max_open") == 7
    await h.press("adm:st:n:ticket_max_open", uid=OWNER)
    await h.say("999", uid=OWNER)                                 # out of range: refused
    assert h.ctx.settings.get("ticket_max_open") == 7
    await h.press("adm:bp", uid=OWNER)
    assert "TestBot" in h.screen()[0]


async def test_setting_values_are_copies(h):
    chans = h.ctx.settings.get("force_join_channels")
    chans.append({"chat": "@x"})
    assert len(h.ctx.settings.get("force_join_channels")) == 1     # the defaults were not changed in place
