from __future__ import annotations

from aiogram import Router

from . import (admins, archive_ui, tickets_ui, backup_ui, broadcast_ui, buttons_ui, categories, destinations_ui, inputs, menu_editor, orders_ui, panel, pricing_ui, settings,
               payreq_ui, stats_ui, texts_ui, users_ui, wallets_ui)


def build_admin_router() -> Router:
    root = Router(name="admin")
    for mod in (panel, categories, orders_ui, payreq_ui, tickets_ui, archive_ui, stats_ui, users_ui, broadcast_ui, backup_ui, pricing_ui, wallets_ui, destinations_ui, menu_editor, buttons_ui, texts_ui, admins,
                settings, inputs):
        root.include_router(mod.router)
    root.include_router(payreq_ui.create_router)
    root.include_router(stats_ui.log_router)
    root.include_router(destinations_ui.group_router)
    root.include_router(archive_ui.group_router)
    return root
