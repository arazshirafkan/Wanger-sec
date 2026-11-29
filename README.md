# Wanger Security (GroupGuard)

نسخهٔ اصلی برنامه در پوشهٔ `groupguard/` قرار دارد. فایل‌های ریشه برای سازگاری با تنظیمات فعلی Render حفظ شده‌اند.

## راه‌اندازی روی Render

این تنظیمات را نگه دار:

- **Root Directory:** خالی (ریشهٔ مخزن)
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `python main.py`
- **Health Check Path:** `/health`

فایل `requirements.txt` ریشه وابستگی‌های `groupguard/requirements.txt` را نصب می‌کند و `main.py` ریشه اجرای برنامهٔ داخل `groupguard/` را به عهده دارد.

در بخش Environment Variables مقادیر لازم را وارد کن:

- `API_ID`
- `API_HASH`
- `TG_SESSION`
- `OWNER_ID`

بقیهٔ تنظیمات در `.env.example` مستند شده‌اند. هیچ‌وقت مقدار واقعی `TG_SESSION` یا `API_HASH` را در GitHub قرار نده.

## ساختار

- `groupguard/`: کد اصلی، ماژول‌ها و تست‌های نسخهٔ جدید
- `main.py`: ورودی سازگار با تنظیم فعلی Render
- `requirements.txt`: وابستگی‌های ریشه که به فایل داخل groupguard ارجاع می‌دهد
- `.env.example`: نمونهٔ متغیرهای محیطی
- `.gitignore`: جلوگیری از ثبت فایل‌های حساس و محلی

## اجرای تست‌ها

از ریشهٔ مخزن:

```bash
python -m unittest discover -s groupguard/tests -v
```

یا از پوشهٔ `groupguard`:

```bash
python -m unittest discover -s tests -v
```

## cron-job.org

برای بیدار نگه‌داشتن سرویس Render رایگان، از آدرس زیر استفاده می‌شود:

```
https://YOUR-SERVICE.onrender.com/health
```

وضعیت اتصال تلگرام:

```
https://YOUR-SERVICE.onrender.com/status
```

`/health` برای سلامت سرویس HTTP پاسخ 200 می‌دهد؛ `/status` فقط در صورت اتصال تلگرام پاسخ 200 خواهد داد.

## هشدار امنیتی

- فایل واقعی `.env`، رشتهٔ `TG_SESSION` و فایل‌های `.session` را در مخزن قرار نده.
- یک نشست تلگرام را هم‌زمان روی دو پردازه اجرا نکن.
- ابتدا قابلیت‌های مدیریتی را در یک گروه آزمایشی بررسی کن.
