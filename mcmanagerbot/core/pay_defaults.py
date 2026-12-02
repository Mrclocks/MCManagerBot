"""Texts and buttons of the payment flows. EVERY section has its own set, so each stage of each section can be
edited separately from the admin panel:

    dn_*  💝 دونیت            (donate)
    rq_*  🧾 درخواست پرداخت   (payment request an admin sends under a conversation)
"""
from __future__ import annotations

from .buttons import BtnDef, register as register_btn
from .texts import TextDef, register as register_text

PREFIX = {"donate": "dn", "support": "rq"}

# per section: (group id, group title for the admin)
SECTIONS = {
    "dn": ("pay_dn", "💝 دونیت", "دونیت"),
    "rq": ("pay_rq", "🧾 درخواست پرداخت (از گفتگو)", "درخواست پرداخت"),
}

V_ID = {"req_id": "شماره‌ی درخواست"}
V_MM = {"min": "حداقل مبلغ", "max": "حداکثر مبلغ"}
V_REQ = {**V_ID, "amount": "مبلغ", "note_line_html": "سطر توضیح (در صورت وجود)", "wallets_html": "آدرس‌های پرداخت"}
V_REJ = {**V_ID, "reason": "دلیل رد"}

# stage -> (admin title, variables)
STAGES = {
    "intro": ("شروع (انتخاب مبلغ)", {"min": "حداقل مبلغ"}),
    "ask_amount": ("درخواست مبلغ دلخواه", V_MM),
    "bad_amount": ("مبلغ نامعتبر", V_MM),
    "request": ("فاکتور و آدرس پرداخت", V_REQ),
    "notify": ("اعلان درخواست پرداخت در گفتگو (دکمه‌ی «پرداخت» زیرش می‌آید)",
               {"ticket_id": "شماره‌ی گفتگو", **V_ID, "amount": "مبلغ", "note_line_html": "سطر توضیح (در صورت وجود)"}),
    "ask_receipt": ("درخواست رسید", {}),
    "receipt_bad": ("رسید نامعتبر", {}),
    "receipt_received": ("رسید دریافت شد", V_ID),
    "approved": ("پرداخت تایید شد (پیام تشکر)", {**V_ID, "amount": "مبلغ تاییدشده"}),
    "rejected": ("رسید رد شد", V_REJ),
    "cancelled": ("پرداخت لغو شد", V_ID),
    "expired": ("پرداخت منقضی شد", V_ID),
    "gone": ("درخواست در دسترس نیست", {}),
    "off": ("بخش غیرفعال است", {}),
    "too_many": ("پرداخت باز زیاد", {"count": "تعداد پرداخت باز"}),
}

_RECEIPT = ("📎 رسید پرداخت را بفرستید.\nمی‌توانید <b>هش تراکنش (TXID)</b> را به‌صورت متن یا "
            "<b>اسکرین‌شات</b> بفرستید.")
_BAD = "⚠️ فقط متن (TXID) یا عکس رسید را بفرستید."
_PAY = ("دقیقاً مبلغ بالا را به آدرس زیر واریز کنید:\n\n{wallets_html}\n\n"
        "پس از پرداخت، روی «✅ پرداخت کردم» بزنید.")


def _common(name: str, approved: str) -> dict[str, str]:
    """Stages every section has: stage -> default text."""
    return {
        "ask_receipt": _RECEIPT,
        "receipt_bad": _BAD,
        "receipt_received": f"✅ رسید {name} شما دریافت شد و برای بررسی ارسال شد. نتیجه همین‌جا اعلام می‌شود.\n"
                            "شماره: #{req_id}",
        "approved": approved,
        "rejected": f"❌ رسید {name} #{{req_id}} تایید نشد.\nدلیل: {{reason}}\n\nمی‌توانید رسید صحیح را دوباره بفرستید.",
        "cancelled": f"{name} #{{req_id}} لغو شد.",
        "expired": f"⌛️ {name} #{{req_id}} به‌دلیل پرداخت‌نشدن در مهلت مقرر لغو شد.",
        "gone": f"این {name} دیگر قابل انجام نیست.",
    }


def _build() -> dict[str, dict[str, str]]:
    dn = _common("دونیت", "💝 <b>ممنون از حمایت شما!</b>\n\nدونیت <b>{amount}</b> شما تایید شد (#{req_id}) "
                          "و به پروژه‌های MrClock کمک می‌کند. 🙏")
    dn.update({
        "intro": "💝 <b>دونیت</b>\n\nممنون که از پروژه‌های MrClock حمایت می‌کنید! یکی از مبلغ‌ها را انتخاب کنید یا "
                 "روی «✍️ مبلغ دلخواه» بزنید و مبلغ خود را (به دلار، حداقل {min}$) بفرستید.",
        "ask_amount": "✍️ مبلغ دلخواه خود را به <b>دلار</b> بفرستید (عدد، حداقل {min}$ و حداکثر {max}$).",
        "bad_amount": "⚠️ یک مبلغ معتبر به دلار بفرستید (عدد، حداقل {min}$ و حداکثر {max}$).",
        "request": "💝 <b>دونیت</b> — #{req_id}\n\n💰 مبلغ: <b>{amount}</b>\n\n" + _PAY,
        "off": "⏳ دونیت فعلاً غیرفعال است.",
        "too_many": "⚠️ شما {count} دونیت در انتظار دارید؛ لطفاً ابتدا آن‌ها را تکمیل یا لغو کنید.",
    })
    rq = _common("درخواست پرداخت", "✅ پرداخت شما تایید شد (درخواست پرداخت #{req_id}). ممنون از شما 🙏")
    rq["request"] = "💳 <b>درخواست پرداخت</b> — #{req_id}\n\n💰 مبلغ: <b>{amount}</b>{note_line_html}\n\n" + _PAY
    rq["notify"] = "💳 <b>درخواست پرداخت</b> برای گفتگوی #{ticket_id}\n💰 مبلغ: <b>{amount}</b>{note_line_html}"
    return {"dn": dn, "rq": rq}


def _register() -> None:
    for p, stages in _build().items():
        group, _, _ = SECTIONS[p]
        register_text(*[TextDef(f"{p}_{stage}", group, STAGES[stage][0], text, STAGES[stage][1])
                        for stage, text in stages.items()])

    for p, (group, _, name) in SECTIONS.items():
        btns = [BtnDef(f"{p}_paid", group, f"دکمه‌ی «پرداخت کردم» — {name}", "✅ پرداخت کردم", "success"),
                BtnDef(f"{p}_cancel", group, f"دکمه‌ی «لغو» — {name}", "✖️ لغو", "danger"),
                BtnDef(f"{p}_resend", group, f"دکمه‌ی «ارسال رسید جدید» — {name}", "📤 ارسال رسید جدید", "primary")]
        if p == "rq":
            btns.append(BtnDef("rq_pay", group, "دکمه‌ی «پرداخت» زیر اعلان و صفحه‌ی گفتگو", "💳 پرداخت {amount}",
                               "primary", variables={"amount": "مبلغ (مثل $10)", "req_id": "شماره‌ی درخواست"}))
        if p == "dn":
            btns.append(BtnDef("dn_amount", group, "مبلغ پیشنهادی دونیت", "💲 {amount}",
                               variables={"amount": "مبلغ (مثل $5)"}))
            btns.append(BtnDef("dn_continue", group, "ادامه‌ی دونیتِ پرداخت‌نشده (در صفحه‌ی دونیت)",
                               "⏳ ادامه‌ی دونیت #{req_id} · {amount}", "primary",
                               variables={"req_id": "شماره‌ی دونیت", "amount": "مبلغ"}))
            btns.append(BtnDef("dn_custom", group, "دکمه‌ی «مبلغ دلخواه»", "✍️ مبلغ دلخواه", "primary"))
        register_btn(*btns)


_register()
