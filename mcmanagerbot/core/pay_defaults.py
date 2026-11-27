"""Texts and buttons of the free-payment flows. EVERY section has its own set, so each stage of each section can
be edited separately (and per language) from the admin panel:

    dn_*  💝 دونیت            (donate)
    sp_*  💳 پرداخت خدمات     (service payment)
    rq_*  🧾 درخواست پرداخت   (payment request an admin sends from a support ticket)
"""
from __future__ import annotations

from .buttons import BtnDef, register as register_btn
from .i18n_en import BTN_EN, TEXT_EN
from .texts import TextDef, register as register_text

PREFIX = {"donate": "dn", "service": "sp", "support": "rq"}

# per section: (group id, group title for the admin)
SECTIONS = {
    "dn": ("pay_dn", "💝 دونیت", "دونیت"),
    "sp": ("pay_sp", "💳 پرداخت خدمات", "پرداخت خدمات"),
    "rq": ("pay_rq", "🧾 درخواست پرداخت (از پشتیبانی)", "درخواست پرداخت"),
}

V_ID = {"req_id": "شماره‌ی درخواست"}
V_MM = {"min": "حداقل مبلغ", "max": "حداکثر مبلغ"}
V_REQ = {**V_ID, "amount": "مبلغ", "note_line_html": "سطر توضیح (در صورت وجود)", "wallets_html": "آدرس‌های پرداخت"}
V_REJ = {**V_ID, "reason": "دلیل رد"}

# stage -> (admin title, variables)
STAGES = {
    "intro": ("شروع (انتخاب مبلغ)", {"min": "حداقل مبلغ"}),
    "ask_note": ("درخواست توضیح پرداخت", {}),
    "bad_amount": ("مبلغ نامعتبر", V_MM),
    "request": ("فاکتور و آدرس پرداخت", V_REQ),
    "ask_receipt": ("درخواست رسید", {}),
    "receipt_bad": ("رسید نامعتبر", {}),
    "receipt_received": ("رسید دریافت شد", V_ID),
    "approved": ("پرداخت تایید شد", V_ID),
    "rejected": ("رسید رد شد", V_REJ),
    "cancelled": ("پرداخت لغو شد", V_ID),
    "expired": ("پرداخت منقضی شد", V_ID),
    "gone": ("درخواست در دسترس نیست", {}),
    "off": ("بخش غیرفعال است", {}),
    "too_many": ("پرداخت باز زیاد", {"count": "تعداد پرداخت باز"}),
}

_RECEIPT_FA = ("📎 رسید پرداخت را بفرستید.\nمی‌توانید <b>هش تراکنش (TXID)</b> را به‌صورت متن یا "
               "<b>اسکرین‌شات</b> بفرستید.")
_RECEIPT_EN = ("📎 Send your payment receipt.\n"
               "You can send the <b>transaction hash (TXID)</b> as text or a <b>screenshot</b>.")
_BAD_FA = "⚠️ فقط متن (TXID) یا عکس رسید را بفرستید."
_BAD_EN = "⚠️ Please send only a text (TXID) or a photo of the receipt."
_PAY_FA = ("دقیقاً مبلغ بالا را به {where} زیر واریز کنید:\n\n{{wallets_html}}\n\n"
           "پس از پرداخت، روی «✅ پرداخت کردم» بزنید.")
_PAY_EN = ("Send exactly the amount above to the {where} below:\n\n{{wallets_html}}\n\n"
           "After paying, tap “✅ I have paid”.")


def _common(p: str, name_fa: str, name_en: str, approved_fa: str, approved_en: str) -> dict[str, tuple[str, str]]:
    """Stages every section has. Returns stage -> (fa, en)."""
    return {
        "ask_receipt": (_RECEIPT_FA, _RECEIPT_EN),
        "receipt_bad": (_BAD_FA, _BAD_EN),
        "receipt_received": (
            f"✅ رسید {name_fa} شما دریافت شد و برای بررسی ارسال شد. نتیجه همین‌جا اعلام می‌شود.\nشماره: #{{req_id}}",
            f"✅ The receipt of your {name_en} was received and sent for review. "
            "The result will be announced here.\nNumber: #{req_id}"),
        "approved": (approved_fa, approved_en),
        "rejected": (
            f"❌ رسید {name_fa} #{{req_id}} تایید نشد.\nدلیل: {{reason}}\n\nمی‌توانید رسید صحیح را دوباره بفرستید.",
            f"❌ The receipt of your {name_en} #{{req_id}} was not accepted.\nReason: {{reason}}\n\n"
            "You can send a correct receipt again."),
        "cancelled": (f"{name_fa} #{{req_id}} لغو شد.", f"Your {name_en} #{{req_id}} was cancelled."),
        "expired": (f"⌛️ {name_fa} #{{req_id}} به‌دلیل پرداخت‌نشدن در مهلت مقرر لغو شد.",
                    f"⌛️ Your {name_en} #{{req_id}} was cancelled because it wasn't paid within the allowed time."),
        "gone": (f"این {name_fa} دیگر قابل انجام نیست.", f"This {name_en} can no longer be processed."),
    }


def _build() -> dict[str, dict[str, tuple[str, str]]]:
    out: dict[str, dict[str, tuple[str, str]]] = {}

    dn = _common("dn", "دونیت", "donation",
                 "💝 دونیت شما دریافت شد (#{req_id}). از حمایت شما بسیار سپاسگزاریم!",
                 "💝 Your donation was received (#{req_id}). Thank you so much for your support!")
    dn.update({
        "intro": ("💝 <b>دونیت</b>\n\nممنون که حمایت می‌کنید! یکی از مبلغ‌ها را انتخاب کنید یا مبلغ دلخواه خود را "
                  "(به دلار، حداقل {min}$) بفرستید.",
                  "💝 <b>Donate</b>\n\nThank you for supporting us! Pick an amount or send your own "
                  "(in USD, at least {min}$)."),
        "bad_amount": ("⚠️ یک مبلغ معتبر به دلار بفرستید (عدد، حداقل {min}$ و حداکثر {max}$).",
                       "⚠️ Send a valid amount in USD (a number, at least {min}$ and at most {max}$)."),
        "request": ("💝 <b>دونیت</b> — #{req_id}\n\n💰 مبلغ: <b>{amount}</b>\n\n" + _PAY_FA.format(where="آدرس"),
                    "💝 <b>Donation</b> — #{req_id}\n\n💰 Amount: <b>{amount}</b>\n\n" + _PAY_EN.format(where="address")),
        "off": ("⏳ دونیت فعلاً غیرفعال است.", "⏳ Donations are currently turned off."),
        "too_many": ("⚠️ شما {count} دونیت در انتظار دارید؛ لطفاً ابتدا آن‌ها را تکمیل یا لغو کنید.",
                     "⚠️ You have {count} pending donations; please complete or cancel them first."),
    })
    out["dn"] = dn

    sp = _common("sp", "پرداخت خدمات", "service payment",
                 "✅ پرداخت شما تایید شد (پرداخت خدمات #{req_id}). ممنون از شما 🙏",
                 "✅ Your payment was approved (service payment #{req_id}). Thank you 🙏")
    sp.update({
        "intro": ("💳 <b>پرداخت خدمات</b>\n\nمبلغ پرداخت را به دلار بفرستید (حداقل {min}$).",
                  "💳 <b>Service payment</b>\n\nSend the amount to pay in USD (at least {min}$)."),
        "ask_note": ("📝 توضیح کوتاه بنویسید: بابت چه خدمتی پرداخت می‌کنید؟\n(یا یک «-» بفرستید تا رد شود)",
                     "📝 Write a short note: what service are you paying for?\n(or send “-” to skip)"),
        "bad_amount": ("⚠️ یک مبلغ معتبر به دلار بفرستید (عدد، حداقل {min}$ و حداکثر {max}$).",
                       "⚠️ Send a valid amount in USD (a number, at least {min}$ and at most {max}$)."),
        "request": ("💳 <b>پرداخت خدمات</b> — #{req_id}\n\n💰 مبلغ: <b>{amount}</b>{note_line_html}\n\n"
                    + _PAY_FA.format(where="آدرس"),
                    "💳 <b>Service payment</b> — #{req_id}\n\n💰 Amount: <b>{amount}</b>{note_line_html}\n\n"
                    + _PAY_EN.format(where="address")),
        "off": ("⏳ پرداخت خدمات فعلاً غیرفعال است.", "⏳ Service payments are currently turned off."),
        "too_many": ("⚠️ شما {count} پرداخت خدمات در انتظار دارید؛ لطفاً ابتدا آن‌ها را تکمیل یا لغو کنید.",
                     "⚠️ You have {count} pending service payments; please complete or cancel them first."),
    })
    out["sp"] = sp

    rq = _common("rq", "درخواست پرداخت", "payment request",
                 "✅ پرداخت شما تایید شد (درخواست پرداخت #{req_id}). ممنون از شما 🙏",
                 "✅ Your payment was approved (payment request #{req_id}). Thank you 🙏")
    rq.update({
        "request": ("💳 <b>درخواست پرداخت</b> — #{req_id}\n\n💰 مبلغ: <b>{amount}</b>{note_line_html}\n\n"
                    + _PAY_FA.format(where="آدرس"),
                    "💳 <b>Payment request</b> — #{req_id}\n\n💰 Amount: <b>{amount}</b>{note_line_html}\n\n"
                    + _PAY_EN.format(where="address")),
    })
    out["rq"] = rq
    return out


def _register() -> None:
    built = _build()
    for p, stages in built.items():
        group, _, _ = SECTIONS[p]
        defs = []
        for stage, (fa, en) in stages.items():
            title, variables = STAGES[stage]
            key = f"{p}_{stage}"
            defs.append(TextDef(key, group, title, fa, variables))
            TEXT_EN[key] = en
        register_text(*defs)

    for p, (group, _, name) in SECTIONS.items():
        btns = [BtnDef(f"{p}_paid", group, f"دکمه‌ی «پرداخت کردم» — {name}", "✅ پرداخت کردم", "success"),
                BtnDef(f"{p}_cancel", group, f"دکمه‌ی «لغو» — {name}", "✖️ لغو", "danger"),
                BtnDef(f"{p}_resend", group, f"دکمه‌ی «ارسال رسید جدید» — {name}", "📤 ارسال رسید جدید", "primary")]
        BTN_EN.update({f"{p}_paid": "✅ I have paid", f"{p}_cancel": "✖️ Cancel", f"{p}_resend": "📤 Send a new receipt"})
        if p == "dn":
            btns.append(BtnDef("dn_amount", group, "مبلغ پیشنهادی دونیت (متغیر {amount})", "💲 {amount}"))
            BTN_EN["dn_amount"] = "💲 {amount}"
        register_btn(*btns)


_register()
