# راهنمای نگهداری دائمی حافظه FOXY AI

## چرا حافظه پاک می‌شد؟
در پلن رایگان Render، فایل‌سیستم سرویس موقت است و فایل SQLite ممکن است با Deploy، restart یا spin-down پاک شود. مستندات Render: https://render.com/docs/free

## راه‌حل این نسخه
این نسخه وقتی متغیر `DATABASE_URL` تنظیم شده باشد، همه داده‌های ذخیره‌سازی را در PostgreSQL خارجی نگه می‌دارد. برای پروژه کوچک می‌توانی Neon Free را بررسی کنی: 1 GB ذخیره‌سازی و 100 CU-hour در ماه برای هر پروژه؛ compute بعد از 5 دقیقه بی‌کاری scale-to-zero می‌شود ولی داده در storage می‌ماند. محدودیت‌ها را پیش از استفاده در صفحه رسمی بررسی کن: https://neon.com/pricing و https://neon.com/docs/introduction/plans

## راه‌اندازی
1. در سرویس PostgreSQL یک پروژه بساز.
2. از بخش Connect رشته اتصال PostgreSQL را کپی کن. آدرس pooled (دارای `-pooler`) را برای سرویس Render انتخاب کن و `sslmode=require` را نگه دار.
3. در Render → سرویس FOXY AI → Environment متغیر `DATABASE_URL` را بساز و رشته اتصال کامل را به‌عنوان Value قرار بده.
4. Save Changes را بزن تا Deploy جدید اجرا شود.
5. در ربات دستور `/dbstatus` را بفرست؛ باید تأیید کند PostgreSQL متصل است.
6. `/remember persistence-test` را اجرا کن، یک Deploy جدید بده و بعد از بالا آمدن ربات `/memory` را بزن. یادداشت باید باقی مانده باشد.

## تنظیمات Render همین پروژه
Build Command (اگر ریشه مخزن فقط ZIP را نگه می‌دارد):
```bash
python -c 'import zipfile; zipfile.ZipFile("FOXY_AI_SOROUSH_BOT_CHANNELS (1).zip").extractall(".")' && python -m pip install -r FOXY_AI_BOT/requirements.txt
```
Start Command:
```bash
cd FOXY_AI_BOT && python -m uvicorn web_app:app --host 0.0.0.0 --port $PORT
```

اگر محتویات پوشه `FOXY_AI_BOT` را مستقیم در ریشه GitHub آپلود کرده‌ای، به‌جای دستورات بالا از `pip install -r requirements.txt` و `uvicorn web_app:app --host 0.0.0.0 --port $PORT` استفاده کن.

## هنگام آپدیت‌های آینده
فقط فایل‌های کد را در GitHub جایگزین کن و همان متغیر `DATABASE_URL` را در Render نگه دار. دیتابیس بیرون از مخزن و خارج از فایل‌سیستم موقت Render است؛ بنابراین آپدیت کد آن را پاک نمی‌کند. دیتابیس را حذف یا Reset نکن.

## امنیت
- رشته `DATABASE_URL` شامل رمز دیتابیس است. آن را در GitHub یا چت نفرست.
- از کانال امن و محدود برای نگهداری connection string استفاده کن.
- اطلاعات خیلی حساس کاربران را در حافظه ربات ذخیره نکن.
- طرح رایگان ممکن است محدودیت مصرف داشته باشد و بدون نسخه پشتیبان مستقل، حذف تصادفی دیتابیس قابل برگشت نباشد.

## داده‌های قبلی
انتقال خودکار از SQLite قبلی انجام نمی‌شود. این قابلیت فقط پس از اتصال PostgreSQL، داده‌های جدید را پایدار نگه می‌دارد. اگر فایل SQLite پشتیبان داری، آن را جداگانه نگه دار تا بتوان داده‌های قبلی را وارد کرد.
