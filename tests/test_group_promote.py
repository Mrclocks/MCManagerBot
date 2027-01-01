"""/promote and /demote: a group admin with limited rights (no /approve, locks...)."""
from __future__ import annotations

import itertools
from datetime import datetime

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import (Chat, ChatMemberAdministrator, ChatMemberMember, ChatMemberOwner, ChatMemberUpdated,
                           Update, User)

from conftest import OWNER
from mcmanagerbot.group import common
from mcmanagerbot.group.common import groups
from test_groups import ADMIN, GROUP, MEMBER, _fresh, gmsg, say, sent_texts, setup_group  # noqa: F401

OTHER = 6006
_ids = itertools.count(90000)


def _telegram(h):
    """Admins as Telegram sees them; promoteChatMember changes them."""
    rights: dict[int, dict] = {ADMIN: dict(can_restrict_members=True, can_delete_messages=True)}
    original = h.session.make_request

    async def make_request(bot, method, timeout=None):
        name = type(method).__name__
        if name == "PromoteChatMember":
            h.session.calls.append((name, method.model_dump(exclude_none=True)))
            given = {k: v for k, v in method.model_dump(exclude_none=True).items() if k.startswith("can_") and v}
            rights.pop(method.user_id, None)
            if given:
                rights[method.user_id] = given
            return True
        if name == "GetChatMember" and method.chat_id == GROUP:
            uid = method.user_id
            user = User(id=uid, is_bot=uid == bot.id, first_name=f"U{uid}", username=f"user{uid}")
            if uid == OWNER:
                return ChatMemberOwner.model_construct(status="creator", user=user)
            if uid == bot.id:
                return ChatMemberAdministrator.model_construct(
                    status="administrator", user=user, can_restrict_members=True, can_delete_messages=True,
                    can_pin_messages=True, can_change_info=True, can_promote_members=True)
            if uid in rights:
                return ChatMemberAdministrator.model_construct(status="administrator", user=user, **rights[uid])
            return ChatMemberMember.model_construct(status="member", user=user)
        return await original(bot, method, timeout)

    h.session.make_request = make_request
    return rights


def _promotions(h):
    return [d for n, d in h.session.calls if n == "PromoteChatMember"]


async def _approved(h):
    return await groups(h.ctx).approved_ids(GROUP)


async def test_promoted_admin_can_moderate_but_not_trust(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    assert set(rights[MEMBER]) == {"can_manage_chat", "can_delete_messages", "can_restrict_members",
                                   "can_pin_messages"}
    await say(h, MEMBER, "/approve", reply_to=gmsg(OTHER, "x"))
    assert not await _approved(h)
    assert any("محدود است" in t for t in sent_texts(h))
    await say(h, MEMBER, "/lock link")
    assert not await groups(h.ctx).get(GROUP, "locks")
    await say(h, MEMBER, "/warn", reply_to=gmsg(OTHER, "x"))
    assert await groups(h.ctx).warn_count(GROUP, OTHER) == 1
    await say(h, OWNER, "/demote", reply_to=gmsg(MEMBER, "x"))
    assert MEMBER not in rights and await groups(h.ctx).mod_perms(GROUP, MEMBER) is None


async def test_only_admins_who_may_add_admins_promote(h):
    await setup_group(h)
    _telegram(h)
    await say(h, MEMBER, "/promote", reply_to=gmsg(OTHER, "x"))
    await say(h, ADMIN, "/promote", reply_to=gmsg(OTHER, "x"))        # an admin without that right
    assert not _promotions(h)


async def test_promote_and_demote_leave_other_admins_alone(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(ADMIN, "x"))
    await say(h, OWNER, "/demote", reply_to=gmsg(ADMIN, "x"))
    assert not _promotions(h) and ADMIN in rights


async def test_more_rights_given_in_telegram_lift_the_limit(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    rights[MEMBER]["can_change_info"] = True
    common.forget_admins()
    await say(h, MEMBER, "/approve", reply_to=gmsg(OTHER, "x"))
    assert OTHER in await _approved(h)


async def test_permissions_are_chosen_in_the_panel(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    screen = f"adm:gm:{GROUP}:{MEMBER}"
    await h.press(f"{screen}:approve", uid=OWNER)
    await say(h, MEMBER, "/approve", reply_to=gmsg(OTHER, "x"))
    assert OTHER in await _approved(h)
    for key in ("ban", "mute"):
        await h.press(f"{screen}:{key}", uid=OWNER)
    assert "can_restrict_members" not in rights[MEMBER]
    await say(h, MEMBER, "/ban", reply_to=gmsg(OTHER, "x"))
    assert not [n for n, _ in h.session.calls if n == "BanChatMember"]
    await h.press(f"{screen}:off", uid=OWNER)
    assert MEMBER not in rights and await groups(h.ctx).mod_perms(GROUP, MEMBER) is None


def _menu(h):
    """The latest "/" list set for one member (None: it was removed)."""
    for name, d in reversed(h.session.calls):
        if name in ("SetMyCommands", "DeleteMyCommands") and d["scope"].get("user_id") == MEMBER:
            return {c["command"] for c in d["commands"]} if name == "SetMyCommands" else None
    raise AssertionError("no menu was set")


async def test_the_menu_shows_only_what_they_may_do(h):
    await setup_group(h)
    _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    assert {"ban", "warn", "del", "pin", "rules"} <= _menu(h)
    assert not {"approve", "lock", "setlog", "teach"} & _menu(h)
    await h.press(f"adm:gm:{GROUP}:{MEMBER}:approve", uid=OWNER)
    assert "approve" in _menu(h)
    await say(h, OWNER, "/demote", reply_to=gmsg(MEMBER, "x"))
    assert _menu(h) is None


def _admin(**rights):
    base = dict.fromkeys(("can_be_edited", "is_anonymous", "can_manage_chat", "can_delete_messages",
                          "can_manage_video_chats", "can_restrict_members", "can_promote_members", "can_change_info",
                          "can_invite_users", "can_post_stories", "can_edit_stories", "can_delete_stories",
                          "can_pin_messages", "can_send_welcome_messages"), False)
    return ChatMemberAdministrator.model_construct(status="administrator", user=_member(), **{**base, **rights})


def _member():
    return User(id=MEMBER, is_bot=False, first_name="Neo")


async def _owner_edits(h, old, new):
    chat = Chat(id=GROUP, type="supergroup", title="Test Group")
    upd = ChatMemberUpdated(chat=chat, from_user=User(id=OWNER, is_bot=False, first_name="o"), date=datetime.now(),
                            old_chat_member=old, new_chat_member=new)
    await h.dp.feed_update(h.bot, Update(update_id=next(_ids), chat_member=upd))


async def test_telegram_edits_never_widen_what_they_may_do(h):
    await setup_group(h)
    _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    full = _admin(can_restrict_members=True, can_delete_messages=True, can_pin_messages=True)
    await _owner_edits(h, full, _admin(can_restrict_members=True, can_delete_messages=True, can_pin_messages=True,
                                       custom_title="helper"))
    assert "ban" in await groups(h.ctx).mod_perms(GROUP, MEMBER)
    await _owner_edits(h, full, _admin(can_restrict_members=True, can_pin_messages=True))
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == {"ban", "mute", "warn", "pin"}
    await _owner_edits(h, full, ChatMemberMember.model_construct(status="member", user=_member()))
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) is None and _menu(h) is None


async def test_someone_already_removed_can_be_taken_off_the_list(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    rights.pop(MEMBER)                              # removed without the bot hearing of it; Telegram now refuses
    original = h.session.make_request

    async def make_request(bot, method, timeout=None):
        if type(method).__name__ == "PromoteChatMember":
            raise TelegramBadRequest(method, "Bad Request: USER_NOT_PARTICIPANT")
        return await original(bot, method, timeout)

    h.session.make_request = make_request
    await h.press(f"adm:gm:{GROUP}:{MEMBER}:off", uid=OWNER)
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) is None


async def test_nobody_gives_rights_they_do_not_have(h):
    await setup_group(h)
    rights = _telegram(h)
    rights[ADMIN] = dict(can_promote_members=True)
    await say(h, ADMIN, "/promote", reply_to=gmsg(MEMBER, "x"))
    assert not _promotions(h) and await groups(h.ctx).mod_perms(GROUP, MEMBER) is None
    rights[ADMIN] = dict(can_promote_members=True, can_delete_messages=True)
    common.forget_admins()
    await say(h, ADMIN, "/promote", reply_to=gmsg(MEMBER, "x"))
    assert set(rights[MEMBER]) == {"can_manage_chat", "can_delete_messages"}
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == {"delete"}


async def test_promoting_again_does_not_bring_back_more_than_the_sender_has(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    rights.pop(MEMBER)                              # removed without the bot hearing of it: the record is still there
    rights[ADMIN] = dict(can_promote_members=True, can_pin_messages=True)
    common.forget_admins()
    await say(h, ADMIN, "/promote", reply_to=gmsg(MEMBER, "x"))
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == {"pin"}


async def test_a_network_failure_never_lifts_the_limit(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    original, down = h.session.make_request, True

    async def make_request(bot, method, timeout=None):
        name = type(method).__name__
        if down and (name == "PromoteChatMember" or name == "GetChatMember" and method.user_id == MEMBER):
            raise TelegramNetworkError(method, "timeout")
        return await original(bot, method, timeout)

    h.session.make_request = make_request
    await h.press(f"adm:gm:{GROUP}:{MEMBER}:off", uid=OWNER)
    down = False
    assert MEMBER in rights and await groups(h.ctx).mod_perms(GROUP, MEMBER) is not None
    await say(h, MEMBER, "/approve", reply_to=gmsg(OTHER, "x"))
    assert not await _approved(h)


async def test_losing_the_restrict_right_takes_warn_too(h):
    await setup_group(h)
    _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    await _owner_edits(h, _admin(can_restrict_members=True, can_delete_messages=True, can_pin_messages=True),
                       _admin(can_delete_messages=True, can_pin_messages=True))
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == {"delete", "pin"}


async def _bot_admin(h, uid):
    await h.ctx.db.execute("INSERT INTO admins(user_id, role, added_at) VALUES(?, 'admin', 0)", (uid,))


async def test_add_from_the_panel_by_id_or_username(h):
    await setup_group(h)
    rights = _telegram(h)
    await h.press(f"adm:gm:{GROUP}:add", uid=OWNER)
    await h.say(str(MEMBER), uid=OWNER)
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == set(common.MOD_DEFAULT) and MEMBER in rights
    assert any(b[1] == f"adm:gm:{GROUP}:{MEMBER}:approve" for row in h.screen()[1] for b in row)
    await say(h, OTHER, "hi")                       # seen by the bot: found by username
    await h.ctx.db.execute("UPDATE group_members SET username=? WHERE user_id=?", (f"user{OTHER}", OTHER))
    await h.press(f"adm:gm:{GROUP}:add", uid=OWNER)
    await h.say(f"@user{OTHER}", uid=OWNER)
    assert OTHER in rights and await groups(h.ctx).mod_perms(GROUP, OTHER) is not None


async def test_panel_add_refuses_admins_strangers_and_stale_usernames(h):
    await setup_group(h)
    _telegram(h)
    await h.ctx.db.execute("INSERT INTO group_members(chat_id, user_id, first_name, username, last_seen) "
                           "VALUES(?,?,?,?,0) ON CONFLICT DO UPDATE SET username=excluded.username",
                           (GROUP, MEMBER, "x", "oldname"))
    for typed in (str(ADMIN), str(OWNER), str(h.bot.id), "@oldname", "@nobody", "hello"):
        await h.press(f"adm:gm:{GROUP}:add", uid=OWNER)
        await h.say(typed, uid=OWNER)
    assert not _promotions(h) and not await groups(h.ctx).mods(GROUP)


async def test_a_bot_admin_needs_the_right_in_the_group_itself(h):
    await setup_group(h)
    rights = _telegram(h)
    await _bot_admin(h, ADMIN)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    before = await groups(h.ctx).mod_perms(GROUP, MEMBER)
    for data in (f"{MEMBER}:approve", f"{MEMBER}:off", "add"):
        await h.press(f"adm:gm:{GROUP}:{data}", uid=ADMIN)
        await h.say(str(OTHER), uid=ADMIN)
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == before and OTHER not in rights
    rights[ADMIN] = dict(can_promote_members=True, can_delete_messages=True)
    common.forget_admins()
    await h.press(f"adm:gm:{GROUP}:{MEMBER}:approve", uid=ADMIN)        # not theirs to give
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == before
    await h.press(f"adm:gm:{GROUP}:{MEMBER}:locks", uid=ADMIN)
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == before | {"locks"}
    await h.press(f"adm:gm:{GROUP}:add", uid=ADMIN)
    await h.say(str(OTHER), uid=ADMIN)
    assert await groups(h.ctx).mod_perms(GROUP, OTHER) == {"delete"}


async def test_the_list_shows_the_other_admins_too(h):
    await setup_group(h)
    await h.press(f"adm:gm:{GROUP}", uid=OWNER)
    assert f"👑 U{OWNER}" in h.screen()[0] and f"• U{ADMIN}" in h.screen()[0]


async def test_promoting_someone_with_every_permission_off_starts_over(h):
    await setup_group(h)
    _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    for key in common.MOD_DEFAULT:
        await h.press(f"adm:gm:{GROUP}:{MEMBER}:{key}", uid=OWNER)
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == set()
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == set(common.MOD_DEFAULT)


async def test_new_admins_start_with_the_groups_own_defaults(h):
    await setup_group(h)
    rights = _telegram(h)
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    for key in ("ban", "mute", "pin", "approve"):
        await h.press(f"adm:gm:{GROUP}:def:{key}", uid=OWNER)
    chosen = {"warn", "delete", "approve"}
    assert await common.default_perms(h.ctx, GROUP) == chosen
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == set(common.MOD_DEFAULT)      # the present ones stay
    await say(h, OWNER, "/demote", reply_to=gmsg(MEMBER, "x"))
    await say(h, OWNER, "/promote", reply_to=gmsg(MEMBER, "x"))
    assert await groups(h.ctx).mod_perms(GROUP, MEMBER) == chosen
    assert set(rights[MEMBER]) == {"can_manage_chat", "can_delete_messages"}
    await h.press(f"adm:gm:{GROUP}:add", uid=OWNER)
    await h.say(str(OTHER), uid=OWNER)
    assert await groups(h.ctx).mod_perms(GROUP, OTHER) == chosen


async def test_defaults_keep_one_permission_and_need_the_right_in_the_group(h):
    await setup_group(h)
    rights = _telegram(h)
    await _bot_admin(h, ADMIN)
    await h.press(f"adm:gm:{GROUP}:def:pin", uid=ADMIN)                 # may not add admins in the group
    assert await common.default_perms(h.ctx, GROUP) == set(common.MOD_DEFAULT)
    rights[ADMIN] = dict(can_promote_members=True)
    common.forget_admins()
    await h.press(f"adm:gm:{GROUP}:def:approve", uid=ADMIN)             # not theirs to give
    assert await common.default_perms(h.ctx, GROUP) == set(common.MOD_DEFAULT)
    for key in common.MOD_DEFAULT:
        await h.press(f"adm:gm:{GROUP}:def:{key}", uid=OWNER)
    assert await common.default_perms(h.ctx, GROUP) == {common.MOD_DEFAULT[-1]}


async def test_the_history_names_the_defaults_in_persian(h):
    await setup_group(h)
    _telegram(h)
    await h.press(f"adm:gm:{GROUP}:def:pin", uid=OWNER)
    await h.press(f"adm:gy:{GROUP}", uid=OWNER)
    assert "دسترسی‌های پیش‌فرض مدیران" in h.screen()[0] and "mod_default" not in h.screen()[0]
