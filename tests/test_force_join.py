"""Forced channel membership (default: @MrClockHub)."""
from conftest import OWNER, USER
from helpers import buttons, callbacks, sent_to
from mcmanagerbot.services import force_join


async def test_default_channel_is_mrclock_hub_and_on(h):
    assert h.ctx.settings.get("force_join_enabled") is True
    assert force_join.channels(h.ctx) == [{"chat": "@MrClockHub", "url": "https://t.me/MrClockHub",
                                           "title": "MrClock Hub", "enabled": True}]


async def test_non_member_is_stopped_until_they_join(h):
    h.session.member_status[USER] = "left"
    await h.say("/start")
    text, rows = h.screen()
    assert "عضویت در کانال" in text
    assert buttons(h)[0][:2] == ("📣 عضویت در MrClock Hub", "https://t.me/MrClockHub")
    assert buttons(h)[-1][1:] == ("fj:check", "success")
    await h.press("tk:new:bug")                                     # nothing else works meanwhile
    assert "عضویت در کانال" in h.screen()[0]
    await h.press("fj:check")
    assert "عضویت در کانال" in h.screen()[0]
    h.session.member_status[USER] = "member"
    await h.press("fj:check")
    assert "خوش آمدید" in h.screen()[0]
    await h.press("tk:new:bug")
    assert "گزارش باگ" in h.screen()[0]


async def test_admins_are_exempt(h):
    h.session.member_status[OWNER] = "left"
    await h.say("/start", uid=OWNER)
    assert "خوش آمدید" in h.screen()[0]


async def test_switching_it_off_lets_everyone_in(h):
    h.session.member_status[USER] = "kicked"
    await h.press("adm:fj:onoff", uid=OWNER)
    assert h.ctx.settings.get("force_join_enabled") is False
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]


async def test_a_broken_setup_never_locks_users_out_and_warns_the_owner(h):
    h.session.fail_member = "Bad Request: member list is inaccessible"
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]
    warn = [d for d in sent_to(h, OWNER) if "عضویت اجباری" in d.get("text", "")]
    assert len(warn) == 1 and warn[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "adm:fj"
    await h.say("/start", uid=3003)
    assert len([d for d in sent_to(h, OWNER) if "عضویت اجباری" in d.get("text", "")]) == 1   # at most hourly


async def test_admin_adds_edits_disables_and_deletes_channels(h):
    await h.press("adm:fj:add", uid=OWNER)
    await h.say("https://t.me/MrClockDev", uid=OWNER)
    chans = force_join.channels(h.ctx, only_enabled=False)
    assert chans[1]["chat"] == "@MrClockDev" and chans[1]["url"] == "https://t.me/MrClockDev"
    await h.press("adm:fj:add", uid=OWNER)
    await h.say("@mrclockhub", uid=OWNER)                          # already there (case-insensitive)
    assert len(force_join.channels(h.ctx, only_enabled=False)) == 2
    await h.press("adm:fj:add", uid=OWNER)
    await h.say("not a channel!", uid=OWNER)
    assert len(force_join.channels(h.ctx, only_enabled=False)) == 2
    await h.press("adm:fj:1:title", uid=OWNER)
    await h.say("MrClock Dev", uid=OWNER)
    await h.press("adm:fj:1:toggle", uid=OWNER)
    assert [c["chat"] for c in force_join.channels(h.ctx)] == ["@MrClockHub"]
    await h.press("adm:fj:1:test", uid=OWNER)
    assert "ادمین کانال است" in h.screen()[0]
    await h.press("adm:fj:1:delok", uid=OWNER)
    assert [c["chat"] for c in force_join.channels(h.ctx, only_enabled=False)] == ["@MrClockHub"]
    await h.press("adm:fj:1:delok", uid=USER)                     # not an admin: nothing happens
    assert len(force_join.channels(h.ctx, only_enabled=False)) == 1


async def test_join_texts_and_buttons_are_editable(h):
    h.session.member_status[USER] = "left"
    await h.press("adm:tx:force_join:edit", uid=OWNER)
    await h.say("اول عضو شو", uid=OWNER)
    await h.press("adm:ub:force_join_check:label", uid=OWNER)
    await h.say("☑️ عضو شدم، ادامه", uid=OWNER)
    await h.say("/start")
    assert h.screen()[0] == "اول عضو شو" and "fj:check" in callbacks(h)
    assert buttons(h)[-1][0] == "☑️ عضو شدم، ادامه"


def test_channel_references_are_parsed_strictly():
    assert force_join.parse_chat("@MrClockHub") == "@MrClockHub"
    assert force_join.parse_chat("t.me/MrClockHub") == "@MrClockHub"
    assert force_join.parse_chat("https://t.me/MrClockHub/") == "@MrClockHub"
    assert force_join.parse_chat("-1001234567890") == "-1001234567890"
    assert force_join.parse_chat("hello world") is None
    assert force_join.parse_chat("https://evil.example/MrClockHub") is None


async def test_start_always_rechecks_a_user_who_left(h):
    await h.say("/start")
    assert "خوش آمدید" in h.screen()[0]                            # a member (cached as one)
    h.session.member_status[USER] = "left"
    await h.say("/start")
    assert "عضویت در کانال" in h.screen()[0]                        # left the channel: stopped at once


async def test_a_failing_check_is_shown_on_the_panel_and_the_channel_screen(h):
    h.session.fail_member = "Bad Request: chat not found"
    await h.say("/start")
    await h.say("/admin", uid=OWNER)
    assert "عضویت اجباری کار نمی‌کند" in h.screen()[0] and "@MrClockHub" in h.screen()[0]
    await h.press("adm:fj", uid=OWNER)
    assert "chat not found" in h.screen()[0] and "معاف" in h.screen()[0]
    h.session.fail_member = None
    await h.say("/start", uid=3003)                                   # the next good check clears it
    await h.say("/admin", uid=OWNER)
    assert "عضویت اجباری کار نمی‌کند" not in h.screen()[0]


async def test_owner_tests_a_user_id(h):
    h.session.member_status[USER] = "left"
    await h.press("adm:fj:try", uid=OWNER)
    await h.say(str(USER), uid=OWNER)
    assert "عضو نیست" in h.screen()[0] and "<b>می‌بیند</b>" in h.screen()[0]
    await h.press("adm:fj:try", uid=OWNER)
    await h.say(str(OWNER), uid=OWNER)
    assert "معاف" in h.screen()[0]
