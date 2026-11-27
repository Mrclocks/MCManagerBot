from conftest import OWNER, USER
from mcmanagerbot import commands
from test_phase3 import setup_shop


async def test_default_commands_and_menu_button(h):
    await commands.apply_defaults(h.bot)
    sets = [d for n, d in h.session.calls if n == "SetMyCommands"]
    assert sets and all(c["description"] for d in sets for c in d["commands"])
    names = [c["command"] for c in sets[0]["commands"]]
    assert names == ["start", "ads", "myorders", "support", "help", "language", "cancel"]
    assert any(c["command"] == "settopic" for d in sets for c in d["commands"])
    assert any(c["command"] == "setarchive" for d in sets for c in d["commands"])
    assert h.session.last("SetChatMenuButton")["menu_button"]["type"] == "commands"


async def test_admin_gets_extra_command_and_loses_it_when_removed(h):
    await commands.set_for_admin(h.bot, OWNER)
    d = h.session.last("SetMyCommands")
    assert d["scope"]["chat_id"] == OWNER and d["commands"][-1]["command"] == "admin"
    await h.press("adm:adadd:555:admin", uid=OWNER)
    assert h.session.last("SetMyCommands")["scope"]["chat_id"] == 555
    await h.press("adm:ad:555:delok", uid=OWNER)
    last = h.session.last("SetMyCommands")                     # back to the ordinary list (no /admin)
    assert last["scope"]["chat_id"] == 555 and "admin" not in [c["command"] for c in last["commands"]]


async def test_help_ads_and_myorders_commands(h):
    await h.say("/help")
    assert "راهنما" in h.screen()[0] and "/ads" in h.screen()[0]
    await h.say("/myorders")
    assert "هنوز سفارشی" in h.screen()[0]
    await setup_shop(h)
    await h.say("/ads")
    assert "تبلیغات پاسارگارد" in h.screen()[0]
    await h.press("ads:days:3")
    await h.say("/myorders")
    text, rows = h.screen()
    assert "#1" in text and "ads:inv:1" in str(rows)
    await h.press("ads:inv:1")
    assert "سفارش #1" in h.screen()[0]
