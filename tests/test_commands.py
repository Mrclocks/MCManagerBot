from conftest import OWNER
from helpers import callbacks
from mcmanagerbot import commands


async def test_default_commands_and_menu_button(h):
    await commands.apply_defaults(h.bot)
    sets = [d for n, d in h.session.calls if n == "SetMyCommands"]
    assert sets and all(c["description"] for d in sets for c in d["commands"])
    names = [c["command"] for c in sets[0]["commands"]]
    assert names == ["start", "feature", "bug", "pm", "donate", "mytickets", "help", "cancel"]
    assert h.session.last("SetChatMenuButton")["menu_button"]["type"] == "commands"


async def test_admin_gets_extra_command_and_loses_it_when_removed(h):
    await commands.set_for_admin(h.bot, OWNER)
    d = h.session.last("SetMyCommands")
    assert d["scope"]["chat_id"] == OWNER and [c["command"] for c in d["commands"]][-2:] == ["admin", "inbox"]
    await h.press("adm:adadd:555:admin", uid=OWNER)
    assert h.session.last("SetMyCommands")["scope"]["chat_id"] == 555
    await h.press("adm:ad:555:delok", uid=OWNER)
    last = h.session.last("SetMyCommands")                     # back to the ordinary list (no /admin)
    assert last["scope"]["chat_id"] == 555 and not {"admin", "inbox"} & {c["command"] for c in last["commands"]}


async def test_section_commands_open_their_sections(h):
    await h.say("/help")
    assert "راهنما" in h.screen()[0] and "/feature" in h.screen()[0] and "tk:mine" in callbacks(h)
    await h.say("/feature")
    assert "tk:cat:feature:bot" in callbacks(h)
    await h.say("/bug")
    assert "tk:cat:bug:migration" in callbacks(h)
    await h.say("/pm")
    assert "پیام خود را بنویسید" in h.screen()[0] and not any(c.startswith("tk:cat:") for c in callbacks(h))
    await h.say("/donate")
    assert "pay:amt:10" in callbacks(h)
    await h.say("/mytickets")
    assert "هنوز پیامی نفرستاده‌اید" in h.screen()[0]


async def test_a_command_wins_over_a_half_written_message(h):
    await h.press("tk:new:bug")
    await h.press("tk:cat:bug:bot")
    await h.say("/mytickets")                                   # not swallowed as the bug report
    assert await h.ctx.db.scalar("SELECT COUNT(*) FROM tickets") == 0
    assert "پیامی نفرستاده‌اید" in h.screen()[0]
    await h.say("/cancel")
    assert "خوش آمدید" in h.screen()[0]
