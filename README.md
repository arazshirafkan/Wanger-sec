# Wanger Security (GroupGuard)

نسخهٔ اصلی برنامه در پوشهٔ `groupguard-v6/` قرار دارد. فایل‌های ریشه برای سازگاری با تنظیمات فعلی Render حفظ شده‌اند.

## راه‌اندازی روی Render

این تنظیمات را نگه دار:

- **Root Directory:** خالی (ریشهٔ مخزن)
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `python main.py`
- **Health Check Path:** `/health`

فایل `requirements.txt` ریشه وابستگی‌های `groupguard-v6/requirements.txt` را نصب می‌کند و `main.py` ریشه اجرای برنامهٔ داخل `groupguard-v6/` را به عهده دارد.

در بخش Environment Variables مقادیر لازم را وارد کن:

- `API_ID`
- `API_HASH`
- `TG_SESSION`
- `OWNER_ID`

بقیهٔ تنظیمات در `.env.example` مستند شده‌اند. هیچ‌وقت مقدار واقعی `TG_SESSION` یا `API_HASH` را در GitHub قرار نده.

## ساختار

- `groupguard-v6/`: کد اصلی، ماژول‌ها و تست‌های نسخهٔ جدید
- `main.py`: ورودی سازگار با تنظیم فعلی Render
- `requirements.txt`: وابستگی‌های ریشه که به فایل داخل groupguard-v6 ارجاع می‌دهد
- `.env.example`: نمونهٔ متغیرهای محیطی
- `.gitignore`: جلوگیری از ثبت فایل‌های حساس و محلی

## بررسی‌های خودکار امنیتی

GitHub Actions علاوه بر تست‌های Python، دو بررسی امنیتی اجرا می‌کند:

- `pip-audit` آسیب‌پذیری‌های شناخته‌شدهٔ وابستگی‌های نصب‌شده از فایل requirements را بررسی می‌کند.
- `Gitleaks` تاریخچهٔ کامل Git را برای کلیدها و توکن‌های احتمالی اسکن می‌کند. خروجی اسکن طوری تنظیم شده که مقدار احتمالی Secret را افشا نکند.

اگر هرکدام از این بررسی‌ها شکست بخورد، اجرای CI قرمز می‌شود و باید پیش از ادغام بررسی شود. این اسکن‌ها جایگزین چرخاندن/باطل‌کردن Secret افشاشده نیستند.

## اجرای تست‌ها

از ریشهٔ مخزن:

```bash
python groupguard-v6/run_tests.py
```

یا از پوشهٔ `groupguard-v6`:

```bash
python run_tests.py
```

## cron-job.org

برای بیدار نگه‌داشتن سرویس Render رایگان، از آدرس زیر استفاده می‌شود:

```
https://YOUR-SERVICE.onrender.com/ping
```

وضعیت اتصال تلگرام:

```
https://YOUR-SERVICE.onrender.com/status
```

`/ping` نقطهٔ اختصاصی cron-job.org است و با پاسخ HTTP 200 و بدنهٔ صفر بایتی جواب می‌دهد. `/health` نیز برای Health Check خود Render همین پاسخ خالی را می‌دهد. `/status` فقط برای عیب‌یابی انسانی است و هنگام قطع بودن تلگرام پاسخ 503 می‌دهد؛ آن را به cron-job.org نده.

## هشدار امنیتی

- فایل واقعی `.env`، رشتهٔ `TG_SESSION` و فایل‌های `.session` را در مخزن قرار نده.
- یک نشست تلگرام را هم‌زمان روی دو پردازه اجرا نکن.
- ابتدا قابلیت‌های مدیریتی را در یک گروه آزمایشی بررسی کن.
