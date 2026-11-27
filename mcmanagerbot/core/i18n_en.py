"""English defaults of every user-facing text and button. Placeholders and HTML tags MUST match the Persian
originals (a test enforces this). Admin-panel strings are Persian only."""

TEXT_EN: dict[str, str] = {
    "start": "Hello <b>{name}</b> 👋\nWelcome to the PasarGuard ads bot.\nChoose an option from the menu below:",
    "help": ("❓ <b>Help</b>\n\n"
             "📢 <b>Buy an ad:</b> /ads — choose the duration, pay to the wallet and send the receipt.\n"
             "📥 <b>My orders:</b> /myorders — status of your orders and active ads.\n"
             "🏠 <b>Main menu:</b> /start\n"
             "✖️ <b>Cancel the current action:</b> /cancel\n\n"
             "After your payment is approved, your ad is published automatically and removed when its time is up."),
    "my_orders_title": "📥 <b>Your orders</b> (last 10):",
    "my_orders_empty": "You have no orders yet. Send /ads to get started.",
    "menu_title": "Choose an option:",
    "maintenance": "🛠 The bot is being updated. Please try again in a little while.",
    "banned": "⛔️ Your access to this bot has been restricted.",
    "coming_soon": "⏳ This section will be available soon.",
    "unknown": "I didn't understand that. Please use the menu buttons 👇",
    "ads_intro": ("📢 <b>PasarGuard Ads</b>\n\nChoose the ad duration or send a custom number of days.\n"
                  "💲 Price per day: <b>{per_day}</b>"),
    "ads_unavailable": "⚠️ Ad sales are temporarily unavailable. Please check back later.",
    "ads_too_many": "⚠️ You have {count} open orders. Please complete or cancel them first.",
    "ads_custom_prompt": "✏️ Send the number of days you want ({min_days} to {max_days}).",
    "ads_bad_days": "⚠️ Send a whole number between {min_days} and {max_days}.",
    "ads_invoice": ("🧾 <b>Order #{order_id}</b>\n\n⏱ Duration: <b>{days} days</b>\n"
                    "💰 Amount to pay: <b>{total}</b>{discount_line_html}\n\n"
                    "Send exactly the amount above to one of the addresses below:\n\n{wallets_html}\n\n"
                    "After paying, tap “✅ I have paid”."),
    "ads_ask_receipt": ("📎 Send your payment receipt.\n"
                        "You can send the <b>transaction hash (TXID)</b> as text or a <b>screenshot</b>."),
    "ads_receipt_bad": "⚠️ Please send only a text (TXID) or a photo of the receipt.",
    "ads_receipt_received": ("✅ Your receipt was received and sent for review. The result will be announced here.\n"
                             "Order: #{order_id}"),
    "ads_approved": ("🎉 Your payment was approved! (order #{order_id} — {days} days)\n\n"
                     "Now send or forward your <b>ad text/post or image</b> 👇"),
    "ads_rejected": ("❌ The receipt of order #{order_id} was not accepted.\nReason: {reason}\n\n"
                     "You can send a correct receipt again."),
    "ads_cancelled": "Order #{order_id} was cancelled.",
    "ads_order_gone": "This order can no longer be processed.",
    "ads_send_content": ("📝 Send or forward your ad (text, photo, video, file or album).\n"
                         "You can send several messages; when you are done tap “✅ Confirm and publish”.\n\n"
                         "⏱ Duration: {days} days"),
    "ads_content_received": "📨 <b>{count}</b> message(s) received.\nWould you like to add another one, or confirm?",
    "ads_content_bad": "⚠️ This type of message can't be used as an ad. Send text, photo, video, GIF or a file.",
    "ads_content_limit": "⚠️ An ad can have at most {max} messages. Tap “✅ Confirm and publish”.",
    "ads_content_empty": "⚠️ You haven't sent anything yet. Please send your ad first.",
    "ads_published": ("✅ <b>Your ad has been published!</b>\n⏱ Duration: {days} days\n📅 Ends: {end}\n\n"
                      "Order #{order_id}"),
    "ads_in_review": ("✅ Your ad was saved and sent to the administrators for review. "
                      "Once it is approved it will be published and we'll let you know here."),
    "ads_ad_rejected": ("✏️ The ad of order #{order_id} needs changes.\nReason: {reason}\n\n"
                        "Please send the corrected ad again 👇"),
    "ads_publish_failed": ("⚠️ Publishing your ad ran into a problem. The administrators are looking into it; "
                           "don't worry, your ad's duration is preserved."),
    "ads_reminder": ("⏰ Your ad (order #{order_id}) ends in about {hours} hour(s) ({end}).\n"
                     "You can renew it to keep it running."),
    "ads_expired": ("🏁 The time of your ad (order #{order_id}) is over and it was removed from the topic. "
                    "Thank you for trusting us 🙏"),
    "ads_removed": "ℹ️ Your ad (order #{order_id}) was removed from the topic by the administrators.",
    "ads_expired_unpaid": "⌛️ Order #{order_id} was cancelled because it wasn't paid within the allowed time.",
    "ads_missing": ("⚠️ The ad messages of order #{order_id} could not be found (they were probably deleted).\n"
                    "Please send your ad again 👇"),
    "ads_queued": ("📤 Your ad was saved and is in the publishing queue. The result will be announced here. "
                   "(order #{order_id})"),
    "ads_nudge": ("📝 The payment of order #{order_id} was approved but you haven't sent your ad yet.\n"
                  "Use the button below whenever you're ready 👇"),
    "ads_extended": ("ℹ️ The duration of your ad (order #{order_id}) was {change} by the administrators.\n"
                     "📅 New end: {end}"),
    "ads_cancel_confirm": ("⚠️ The receipt of order #{order_id} has been sent for review.\n"
                           "If you have already paid, don't cancel the order. Are you sure you want to cancel?"),
    "ads_exact_amount": ("ℹ️ The last few cents of the amount are unique to your order so your payment can be "
                         "recognised automatically; send exactly this amount."),
    "support_prompt": ("🆘 <b>Support</b>\n\nWrite your message (text, photo, file or voice).\n"
                       "It goes straight to our support team and the answer will be sent here."),
    "support_open": ("🎫 Your ticket #{ticket_id} is open.\n"
                     "Anything you send is added to this ticket."),
    "support_sent": ("✅ Your message reached support (ticket #{ticket_id}).\n"
                     "The answer will be sent here. If you have more details, send them now."),
    "support_wait": "⏳ Your earlier messages haven't been answered yet; please wait for the support reply.",
    "support_reply": "📩 <b>Support reply</b> — ticket #{ticket_id}",
    "support_closed": ("🔒 Ticket #{ticket_id} was closed.\n"
                       "If you have another question, tap “Support” in the main menu."),
    "support_rejected": "❌ Ticket #{ticket_id} was rejected and closed.\nReason: {reason}",
    "support_gone": "This ticket is closed. Use the main menu to send a new message.",
    "support_bad": "⚠️ This type of message can't be sent. Send text, photo, video, file or voice.",
    "service_prompt": ("🛎 <b>Service request</b>\n\n"
                       "Send your request with full details in <b>one message</b>."),
    "service_sent": ("✅ Your request was registered (number #{ticket_id}).\n"
                     "The administrators' answer will be sent here."),
    "service_reply": "📩 <b>Service request reply</b> — #{ticket_id}",
    "service_closed": "🔒 Request #{ticket_id} was closed. For a new request use the main menu.",
    "service_too_many": "⚠️ You have {count} open requests; please wait for their answers.",
    "admin_message": "📨 <b>Message from the administrators</b>",
    "ticket_reply_prompt": "✍️ Send your message for #{ticket_id} (text, photo, file or voice).",
    "service_off": "⏳ Service requests are currently turned off.",
}

BTN_EN: dict[str, str] = {
    "back": "🔙 Back",
    "home": "🏠 Main menu",
    "cancel": "✖️ Cancel",
    "admin_panel": "🛠 Admin panel",
    "pkg": "🗓 {days} days — {price}",
    "custom_days": "✏️ Custom duration",
    "pay_done": "✅ I have paid",
    "cancel_order": "✖️ Cancel order",
    "resend_receipt": "📤 Send a new receipt",
    "send_ad": "📝 Send my ad",
    "confirm_ad": "✅ Confirm and publish",
    "reset_ad": "🗑 Clear and start over",
    "renew": "🔁 Renew ad",
    "ticket_reply": "✍️ Reply",
    "ticket_close": "✅ Close ticket",
    "confirm_cancel": "✅ Yes, cancel it",
}

STATUS_EN = {
    "awaiting_payment": "⏳ Awaiting payment",
    "awaiting_receipt": "📎 Awaiting receipt",
    "pending_review": "🔎 Under review",
    "ad_review": "👀 Ad under review",
    "rejected": "❌ Rejected",
    "awaiting_ad": "📝 Send your ad",
    "ad_ready": "🕓 Ready to publish",
    "publishing": "📤 Publishing",
    "active": "🟢 Running",
    "finished": "🏁 Finished",
    "cancelled": "🚫 Cancelled",
    "expired_unpaid": "⌛️ Expired (unpaid)",
}

# Telegram command menu
COMMANDS_EN = {
    "start": "🏠 Main menu",
    "ads": "📢 Buy an ad in the PasarGuard topic",
    "myorders": "📥 My orders and ad status",
    "support": "🆘 Message support",
    "help": "❓ How to use the bot",
    "cancel": "✖️ Cancel the current action",
}
