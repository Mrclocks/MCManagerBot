"""English defaults of every user-facing text and button. Placeholders and HTML tags MUST match the Persian
originals (a test enforces this). Admin-panel strings are Persian only. Section modules (tickets, payments,
forced join) add their own entries at import time."""

TEXT_EN: dict[str, str] = {
    "start": ("Hello <b>{name}</b> 👋\nWelcome to the <b>MrClock</b> support bot.\n\n"
              "💡 <b>Feature request:</b> an idea or a new feature you would like\n"
              "🐞 <b>Bug report:</b> a problem you ran into\n"
              "✉️ <b>Personal message:</b> talk to MrClock directly\n"
              "💝 <b>Donate:</b> support the project\n\n"
              "Choose an option below:"),
    "help": ("❓ <b>Help</b>\n\n"
             "💡 <b>Feature request:</b> /feature\n"
             "🐞 <b>Bug report:</b> /bug\n"
             "✉️ <b>Personal message:</b> /pm\n"
             "💝 <b>Donate:</b> /donate\n"
             "📨 <b>My messages:</b> /mytickets — status of your requests and conversations\n"
             "🏠 <b>Main menu:</b> /start\n"
             "✖️ <b>Cancel the current action:</b> /cancel\n\n"
             "For every request pick a category first (bot, migration or template) so your message reaches "
             "the right place."),
    "menu_title": "Choose an option:",
    "maintenance": "🛠 The bot is being updated. Please try again in a little while.",
    "banned": "⛔️ Your access to this bot has been restricted.",
    "unknown": "I didn't understand that. Please use the menu buttons 👇",
    "my_tickets_title": "📨 <b>Your messages and requests</b> (last 10):",
    "my_tickets_empty": "You haven't sent anything yet. Pick one of the sections in the main menu.",
}

BTN_EN: dict[str, str] = {
    "back": "🔙 Back",
    "home": "🏠 Main menu",
    "cancel": "✖️ Cancel",
    "admin_panel": "🛠 Admin panel{count}",
}

# Telegram command menu
COMMANDS_EN = {
    "start": "🏠 Main menu",
    "feature": "💡 Request a feature",
    "bug": "🐞 Report a bug",
    "pm": "✉️ Send a personal message",
    "donate": "💝 Donate",
    "mytickets": "📨 My messages and their status",
    "help": "❓ How to use the bot",
    "language": "🌐 Change language",
    "cancel": "✖️ Cancel the current action",
}
