# لوحة التحكم

صفحات للقراءة فقط عن الرفع: ما يُنشر بعد قليل، وما عندنا وما ينقصنا، والمساحة، وما هو متوقف.
FastAPI + Jinja2 خلف تسجيل الدخول، على <https://abuhafs.7erfa-system.com>. الخدمة: `abuhafs-dashboard`.

## الصفحات

| المسار | المحتوى |
|---|---|
| `/` | التنبيهات، أعداد الدروس، النشر القادم، المنشور يوميًّا (14 يومًا)، المساحة |
| `/queue` | مواعيد الـ 24 ساعة القادمة، ثم كل قائمة وما فيها بالترتيب |
| `/inventory` | كل السلاسل مع بحث وتصفية بالحالة (`?state=ready`)، وفيديوهات الموقع التي ليست في أي قائمة |
| `/inventory/{slug}` | دروس السلسلة بحالتها ورابطها |
| `/catalog` | يحوّل إلى `/inventory`؛ و`/api/catalog` باقٍ كما هو |
| `/series` `/video/{id}` `/media` `/logs` | الصفحات القديمة، لم تتغير |

## الملفات

```
src/overview.py                دوال الحساب: الحالات، ترتيب القوائم، المواعيد، التنبيهات
src/dashboard_app.py           المسارات فقط
scripts/dashboard_snapshot.py  يجمع كل ساعة ما لا يصح جمعه أثناء فتح الصفحة
data/dashboard/snapshot.json   ناتجه (الصلاحية 0640)
data/dashboard/pc.json         اختياري: {"at", "films_ready", "films_made", "gb", "target"}
templates/_layout.html, overview.html, queue.html, inventory.html, inventory_series.html
static/dash.css, static/inventory.js
```

قاعدة البيانات تُفتح للقراءة فقط (`mode=ro`). لا يعمل `du` ولا MySQL ولا قراءة السجلات داخل الطلب.

## اللقطة الدورية

```cron
7 * * * * cd /opt/abuhafs/youtube-auto-uploader && venv/bin/python scripts/dashboard_snapshot.py >> logs/dashboard_snapshot.log 2>&1
```

- تعمل بالمستخدم صاحب crontab القوائم، ويحتاج دخول MySQL إلى `abuhafs_info`.
- الملف بصلاحية 0640. راجع `systemctl show abuhafs-dashboard -p User -p Group`؛ إن كانت الخدمة بمستخدم آخر فأنشئ المجلد مرة واحدة ليرث كل ملف جديد مجموعتها:
  `install -d -m 2750 -g <مجموعة الخدمة> data/dashboard`
- إذا فشل مصدر بقيت آخر قيمة له، وسُجّل نوع الخطأ في `errors` وظهر تنبيه في الرئيسية.
- لا يُحفظ من crontab إلا: متوقف أم لا، حقول الموعد الخمسة، اسم السكربت، سلاسل القائمة، `--limit`، `--min-priority`. سطر الأمر نفسه ونص الأخطاء لا يُحفظان لأنهما قد يحملان مفاتيح.
- السجلات وcrontab بتوقيت UTC، والعرض بتوقيت القاهرة.

## الحالات

كل صف في `catalog_videos` له حالة واحدة، ومجموعها يساوي عدد الصفوف.

| الحالة | الشرط |
|---|---|
| منشور | `process_status='uploaded'` |
| مستبعد | `process_status='skipped'` |
| جاهز للنشر | غير ذلك و`download_status='downloaded'` |
| في الأرشيف | غير ذلك و`download_status='local'` |
| على القناة المصدر فقط | الباقي |

الدرس الذي فشل نشره يُعد «جاهزًا» لأن ملفه موجود، لكن لا تأخذه أي قائمة حتى ترجع حالته إلى `pending`، ولذلك يظهر في التنبيهات.

## القوائم

تُقرأ من crontab: السطر الذي يبدأ بـ `#PAUSED` قائمة متوقفة، والسطر المعلَّق بـ `#` فقط يُهمل.
ترتيب العناصر هو ترتيب السكربتات نفسها، و`tests/test_overview.py` يشغّل `local_feed.py` واستعلامات السكربتات ويقارن.
إذا تغيّر الاختيار في `catalog_full_worker.py` أو `local_feed.py` أو `shorts_dispatcher.py` فعدّل `overview.queue_rows`.

المواعيد لا تتوقع ما سيُحمَّل لاحقًا: الموعد الذي لا يوجد له ملف جاهز الآن يظهر «لا يوجد جاهز» ولو كان التحميل سيملؤه قبل وقته.

## التنبيهات

| التنبيه | الحد |
|---|---|
| فيديو واقف في التحميل | 3 مرات فشل متتالية (`STUCK_AFTER`) |
| فيديو فشل نشره | `process_status='failed'` |
| قوائم فارغة | قائمة أرشيف أو موشن تعمل ولا شيء فيها |
| الدروس الجاهزة قليلة | أقل من 3 (`LOW_READY`) |
| المساحة الفارغة | أقل من 20 ج.ب (`LOW_DISK`) |
| البيانات قديمة | أكثر من 3 ساعات (`STALE_AFTER`) |
| مقطع بلا ملف | ملف مقطع الموشن غير موجود |

## التشغيل محليًّا

ضع نسخة من قاعدة البيانات في `data/abuhafs.db`، ثم:

```bash
python scripts/dashboard_snapshot.py --logs DIR --crontab crontab.txt --site site_videos.tsv --root DIR
uvicorn src.dashboard_app:app --port 8000
pytest tests/test_overview.py
```

إنشاء مستخدم للدخول: `docs/auth-and-database.md`.
