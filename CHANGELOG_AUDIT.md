# گزارش تغییرات نسخه اصلاح‌شده MCManagerBot (v3)

این نسخه شامل اصلاح باگ‌های امنیتی و منطقی، بهینه‌سازی کارایی، سخت‌سازی اسکریپت‌های سرور و قابلیت‌های جدید است و تمام نکات بازبینی نیز در آن برطرف شده است.

## باگ‌های بحرانی و منطقی رفع‌شده
1. **رفع کامل بایپس کپچا و محدودیت عضو جدید (`mcmanagerbot/group/greet.py`)**: حذف کش `join` در `forget_recent` هنگام خروج یا کیک کپچا تا عضویت مجدد زیر ۲ دقیقه کپچا را دور نزند؛ همچنین رفع محدودیت فوری کاربر در صورت خطای ارسال پیام کپچا و یکپارچه‌سازی ثبت ورود ربات بین `new_chat_members` و `my_chat_member` با قفل و `first_time` برای جلوگیری از ثبت/اعلان تکراری و Race Condition.
2. **رفع باگ `NULL` در بسته شدن خودکار گزارش‌های باگ (`mcmanagerbot/services/tickets.py`)**: اصلاح شرط SQL به `COALESCE(stage, '')` تا باگ‌های بدون مرحله نیز یادآوری و بسته شوند. همچنین `reopen()` اکنون `dup_of` و `reminded_at` را پاک می‌کند.
3. **جلوگیری از کرش `<blockquote>` تودرتو (`mcmanagerbot/core/htmlutil.py`، `mcmanagerbot/services/tickets.py`)**: افزودن `strip_blockquote()` برای پاک‌سازی تگ‌های نقل‌قول داخل پیام کاربر پیش از قرارگیری در کارت ادمین و صفحه گفتگو؛ افزودن `esc_attr()` برای Attributeهای HTML.
4. **رفع Race Condition ارسال آلبوم در تیکت‌ها (`mcmanagerbot/handlers/tickets.py`)**: افزودن قفل per-user (`asyncio.Lock`) و ثبت فوری `tid` در FSM تا ارسال آلبوم عکس چندین تیکت جداگانه نسازد.
5. **رفع بایپس ضداسپم پیوی توسط کاربران عضو‌نشده (`mcmanagerbot/middlewares.py`)**: انتقال `msg_rate_limit` و `throttle` به پیش از بررسی `force_join` و قفل تراکنش در `_register()`.
6. **رفع بایپس ضد فلود گروه با آلبوم (`mcmanagerbot/group/protect.py`)**: شمارش هر آلبوم (`media_group_id`) به‌عنوان ۱ پیام (با حفظ احترام به تنظیم `flood_mode` برای هویت کانال) و معافیت `@admin` از قفل `mention`.
7. **حفظ اخطارها هنگام خطای تلگرام و سازگاری با فروم (`mcmanagerbot/group/moderation.py`)**: انتقال `reset_warns` به بعد از موفقیت `punish()`، حالت ساکت واقعی برای `/swarn` و محافظت `/del`، `/purge` و `/pin` در برابر پیام سیستمی ساخت تاپیک فروم (`forum_topic_created`).
8. **رفع برش ناایمن HTML در لاگ ادمین (`mcmanagerbot/handlers/admin/stats_ui.py`)**: جایگزینی `[:3900]` با `join_fit(lines, 3900)`.
9. **خاموش‌شدن ایمن و اصلاحات هسته (`__main__.py`، `db.py`، `ui.py`، `core/utils.py`، `core/secret.py`، `services/scheduler.py`، `services/force_join.py`)**: `await asyncio.gather` روی تسک‌های پس‌زمینه، `rollback` ایمن در `migrate`، مدیریت `TelegramForbiddenError`/`RetryAfter` در `ui.show()`، استفاده از `math.isfinite` در `parse_number` (با حفظ رفتار ایمن ممیز اعشار فارسی)، پرچم `O_EXCL` برای `secret.key`، ثبت `last_backup_ts` فقط پس از تحویل موفق بکاپ، و Backoff کانال‌های خراب در `force_join`.
10. **حذف کلمه عادی «مادر» از بلک‌لیست پیش‌فرض (`mcmanagerbot/group/store.py`، `tests/test_groups.py`)**: جلوگیری از حذف اشتباه پیام‌های روزمره (با حفظ فحش ترکیبی و به‌روزرسانی کامل هر دو تست مربوطه).
11. **سخت‌سازی اسکریپت مدیریت سرور (`deploy/mcmanagerbot-cli.sh`)**: حذف `source` کردن `.env` در Bash، توقف سرویس پیش از بکاپ نهایی دیتابیس WAL در حذف، رفع خطای دسترسی `restore` فایل‌های `/root/` و بازگردانی دیتابیس در `rollback` آپدیت.

## بهینه‌سازی‌های کارایی
* **Connection Pooling در ماژول گیت‌هاب (`mcmanagerbot/github/api.py`، `poller.py`)**: نگه‌داری یک `aiohttp.ClientSession` پایدار و بستن تمیز آن هنگام Shutdown.
* **خروج سریع روی پاسخ `304 Not Modified`**: جلوگیری از کوئری‌های تکراری SQLite در `pulls`، `issues` و `releases` هنگام نبود تغییر.
* **صفحه‌بندی برانچ‌ها تا ۵۰۰ برانچ، پارس هر دو فرمت تاریخ انقضای توکن (`UTC` و `+0000`) و تسریع اعلان `push:pending` در ریپوهای Idle**.
* **محافظت از توازن HTML در `render_text` (`mcmanagerbot/github/events.py`)**.
* **کش‌های محدود `Recent` به‌جای `.clear()` سراسری** در `protect.py`، `greet.py`، `replies.py`، `misc.py` و `store.py`، ارزیابی تنبل قفل‌ها، خواندن غیرمسدودکننده بکاپ (`asyncio.to_thread`) و کش ادمین هدفمند در `punish()`.

## قابلیت‌های جدید اضافه‌شده
* **سلامت سیستم (`/health` و دکمه `🩺 سلامت سیستم` در `⚙️ سیستم`)**: نمایش آپتایم ربات، حجم دیتابیس، فضای آزاد دیسک سرور، تعداد گروه‌های فعال، سهمیه API گیت‌هاب و خطاهای عضویت اجباری (ویژه مالک).
* **خروجی CSV ایمن سازگار با اکسل فارسی (`📥 خروجی CSV` در `📊 آمار`)**: دریافت فایل CSV پرداخت‌ها و کاربران با رمزگذاری `UTF-8 BOM`، محافظت کامل در برابر **CSV/Formula Injection** (`=`, `+`, `-`, `@`, `\t`, `\r`) و ناوبری استاندارد بازگشت به صفحه `adm:csv` (ویژه مالک).
* **توقف زنده ارسال همگانی (`⛔️ توقف ارسال`) و خواندن صفحه‌بندی‌شده کاربران** در `broadcast_ui.py`.
