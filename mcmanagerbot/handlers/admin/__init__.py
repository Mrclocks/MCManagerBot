from __future__ import annotations

from aiogram import Router

from . import (admins, ai_ui, group_tools_ui, settings_search, backup_ui, broadcast_ui, buttons_ui, canned_ui, categories, close_ui, force_join_ui, github_ui, groups_quick_ui, groups_ui,
               inbox_ui, inputs, look_ui, menu_editor, panel, payreq_ui, settings, stats_ui, texts_ui, tickets_ui, users_ui,
               wallets_ui)


def build_admin_router() -> Router:
    root = Router(name="admin")
    for mod in (panel, inbox_ui, categories, payreq_ui, tickets_ui, canned_ui, close_ui, stats_ui, users_ui, broadcast_ui, backup_ui, wallets_ui,
                force_join_ui, groups_ui, group_tools_ui, settings_search, groups_quick_ui, github_ui, ai_ui, look_ui, menu_editor, buttons_ui, texts_ui, admins, settings, inputs):
        root.include_router(mod.router)
    root.include_router(payreq_ui.create_router)
    root.include_router(stats_ui.log_router)
    root.include_router(github_ui.token_router)
    root.include_router(ai_ui.keys_router)
    return root
