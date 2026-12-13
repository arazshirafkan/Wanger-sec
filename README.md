# Wanger Security (GroupGuard)

نسخهٔ فعال برنامه فقط در پوشهٔ `groupguard-v6/` قرار دارد. ورودی ریشه برای سازگاری با تنظیم فعلی Render حفظ شده است.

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

## ساختار فعال مخزن

- `groupguard-v6/`: کد اصلی، ماژول‌ها و مجموعه‌تست فعال
- `main.py`: ورودی سازگار با تنظیم فعلی Render
- `requirements.txt`: وابستگی‌های ریشه که به فایل داخل groupguard-v6 ارجاع می‌دهد
- `.env.example`: نمونهٔ متغیرهای محیطی
- `.gitignore`: جلوگیری از ثبت فایل‌های حساس و محلی

کد قدیمی `groupguard/`، تست‌های قدیمی ریشه و کپی‌های ریشه‌ای `health.py` و `store.py` در اجرای فعال استفاده نمی‌شدند و حذف شده‌اند تا دو نسخهٔ متفاوت از برنامه با هم اشتباه نشوند. تاریخچهٔ Git همچنان نسخه‌های قبلی را نگه می‌دارد.

## بررسی‌های خودکار امنیتی

GitHub Actions علاوه بر تست‌های Python، دو بررسی امنیتی اجرا می‌کند:

- `pip-audit` آسیب‌پذیری‌های شناخته‌شدهٔ وابستگی‌های نصب‌شده از فایل requirements را بررسی می‌کند.
- `Gitleaks` تاریخچهٔ کامل Git را برای کلیدها و توکن‌های احتمالی اسکن می‌کند. خروجی اسکن طوری تنظیم شده که مقدار احتمالی Secret را افشا نکند.

اگر هرکدام از این بررسی‌ها شکست بخورد، اجرای CI قرمز می‌شود و باید پیش از ادغام بررسی شود. این اسکن‌ها جایگزین باطل‌کردن Secret افشاشده نیستند.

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
