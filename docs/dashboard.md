# لوحة التحكم

متابعة الرفع والتحكم فيه: ما يُنشر بعد قليل، وما عندنا وما ينقصنا، والأفلام ومشاهداتها، وما هو متوقف.
FastAPI + Jinja2 خلف تسجيل الدخول، على <https://abuhafs.7erfa-system.com>. الخدمة: `abuhafs-dashboard`.

## الصفحات

| المسار | المحتوى |
|---|---|
| `/` | التنبيهات، النشر القادم، المتبقي، الأفلام، المنشور يوميًّا (14 يومًا)، المساحة |
| `/queue` | مواعيد الـ 24 ساعة القادمة، ثم كل قائمة وما فيها بالترتيب وأزرارها |
| `/films` | أفلام الموشن: `?state=waiting,published,skipped,failed` و`q` و`page`، 24 في الصفحة، ومشغّل واحد |
| `/new-films` | الأفلام الجديدة المنتهية، الأحدث أولًا، 24 في الصفحة؛ للعرض فقط، وليست في أي قائمة نشر |
| `/actions` | آخر 100 إجراء: من، ومتى، وزر التراجع |
| `/inventory` | كل السلاسل مع بحث وتصفية بالحالة (`?state=ready`)، وفيديوهات الموقع التي ليست في أي قائمة |
| `/inventory/{slug}` | دروس السلسلة بحالتها ورابطها |
| `/catalog` | يحوّل إلى `/inventory`؛ و`/api/catalog` باقٍ كما هو |
| `/series` `/series/{name}` `/video/{id}` | تحوّل إلى `/inventory` (كانت تقرأ `pending.json` المتوقف) |
| `/media` `/logs` | المكتبة والسجلات |

## الملفات

```
src/overview.py                دوال الحساب: الحالات، ترتيب القوائم، المواعيد، التنبيهات
src/actions.py                 ما تكتبه الأزرار، والتراجع عنه
src/controls.py                ما تقرؤه السكربتات من الأزرار (sqlite فقط)
src/dashboard_app.py           المسارات فقط
scripts/dashboard_snapshot.py  يجمع كل ساعة ما لا يصح جمعه أثناء فتح الصفحة
data/dashboard/snapshot.json   ناتجه (الصلاحية 0640)
data/dashboard/pc.json         اختياري: {"at", "films_ready", "films_made", "gb", "target"}
templates/                     _layout.html و_macros.html مشتركان بين كل الصفحات
static/dash.css, dash.js, inventory.js
```

الصفحات تفتح قاعدة البيانات للقراءة فقط (`mode=ro`)، ولا يكتب فيها إلا `src/actions.py` من طلب POST. لا يعمل `du` ولا MySQL ولا قراءة السجلات داخل الطلب.

## الأزرار

كل زر نموذج POST يعمل بلا JavaScript، ومعه سطر في `dashboard_actions` وزر «تراجع».

| الزر | ما يُكتب |
|---|---|
| إيقاف، تشغيل | `queue_controls`: `paused:catalog`، `paused:lane:<أول سلسلة>`، `paused:motion`، `paused:downloads` |
| أفلام في اليوم | `queue_controls`: `motion_per_day` = 1 أو 2 أو 3 |
| إلى المقدمة | `priority` = أعلى أولوية منتظرة + 1 |
| استبعاد | الدرس: `process_status` و`download_status` = `skipped`. الفيلم: `status` = `skipped` |
| إعادة النشر | الفاشل فقط يرجع `pending` |
| إضافة | صف جديد في `catalog_videos` لفيديو على الموقع فقط |

- للمدير فقط (`users.is_admin`)، ومن الموقع نفسه: مضيف `Origin` يجب أن يساوي `Host`. لذلك يلزم في nginx: `proxy_set_header Host $host;`، وبدونه يرجع كل زر 403.
- العنصر يُبحث عنه داخل المعاملة في القائمة المذكورة معه، وإلا 404.
- التراجع يعيد القيم السابقة كما كانت، ويُرفض (409) إذا تغيّر الصف بعد الإجراء.
- الجدولان وعمود `catalog_videos.priority` ينشئها أول زر يُضغط. قبله تعمل السكربتات بترتيبها القديم.
- تعذّر قراءة الإيقاف يعني «غير متوقفة»: خلل اللوحة لا يوقف النشر.
- قائمة متوقفة في crontab (`#PAUSED`) لا تُشغَّل من اللوحة.
- قائمة الأرشيف تكمل سلاسلها بترتيب سطر crontab، فلا يتقدم فيها إلا درس من السلسلة الحالية.
- لا يُضاف فيديو بلا قسم على الموقع، ولا في سلسلة أرشيف، ولا درس موجود عندنا برقم آخر («موجود في السلسلة»).
- استبعاد درس أثناء رفعه لا يمنعه: السكربت يكتب `uploaded` في النهاية، ويُرفض التراجع.

## مواعيد الأفلام

```cron
0 20 * * * ... scripts/shorts_dispatcher.py --min-priority 1 --limit 1 --slot 1 ...
0 14 * * * ... scripts/shorts_dispatcher.py --min-priority 1 --limit 1 --slot 2 ...
0 17 * * * ... scripts/shorts_dispatcher.py --min-priority 1 --limit 1 --slot 3 ...
```

الموعد الذي رقمه أكبر من «أفلام في اليوم» يخرج دون نشر. سطر بلا `--slot` يعمل دائمًا.
ملفات الأفلام تُعرض برقم الفيلم فقط، ومن داخل `ABUHAFS_SHORTS_DIR` (الافتراضي: `catalog_shorts` بجوار المشروع).

## الأفلام الجديدة

الصفحة تعرض ما في `/opt/abuhafs/films_ready` (`ABUHAFS_NEW_FILMS_DIR`، والافتراضي `films_ready` بجوار المشروع). لا تكتب شيئًا، ولا تضيف إلى أي قائمة.
خط الأفلام يضع لكل فيلم `<id>.mp4` ثم `<id>.jpg` ثم `<id>.json`، كلٌّ منها باسم مؤقت ثم `rename`، والـ json آخرها:

```json
{"id": "-gfFBJmOTXY_0", "title": "...", "kind": "series", "source": "...", "seconds": 18.0, "finished_at": "2026-12-24T09:53:14+00:00"}
```

- `kind`: ‏`series` أو `hadith`. `source`: مصدر الحديث أو اسم السلسلة. `finished_at` بتوقيت UTC، والعرض بتوقيت القاهرة.
- `id` من `[A-Za-z0-9_-]` وحتى 64 حرفًا، وقد يبدأ بـ `-`، ويساوي اسم الملف. لا يُؤخذ أي مسار من الـ json، ولا يُتبع رابط يخرج من المجلد.
- الـ json التالف لا يظهر، ويُكتب نوع الخطأ في سجل الخدمة. والذي بلا فيديو لا يظهر.
- الفيلم المعاد يحل محل القديم بالـ `id` نفسه، ويصعد إلى أول الصفحة بوقت انتهائه الجديد.
- الخدمة تعمل بـ root، فالقراءة فقط مضبوطة في systemd لا في صلاحيات المجلد:

```ini
# /etc/systemd/system/abuhafs-dashboard.service.d/films-ready.conf
[Service]
ReadOnlyPaths=-/opt/abuhafs/films_ready
```

لا تنقل المجلد ولا تستبدله وهو يعمل: الخدمة تبقى على القديم حتى يُعاد تشغيلها.

## اللقطة الدورية

```cron
7 * * * * cd /opt/abuhafs/youtube-auto-uploader && venv/bin/python scripts/dashboard_snapshot.py >> logs/dashboard_snapshot.log 2>&1
```

- تعمل بالمستخدم صاحب crontab القوائم، ويحتاج دخول MySQL إلى `abuhafs_info`.
- الملف بصلاحية 0640. راجع `systemctl show abuhafs-dashboard -p User -p Group`؛ إن كانت الخدمة بمستخدم آخر فأنشئ المجلد مرة واحدة ليرث كل ملف جديد مجموعتها:
  `install -d -m 2750 -g <مجموعة الخدمة> data/dashboard`
- المشاهدات من YouTube (`youtube_data_api_key` في `config.json`، 50 فيديو في الطلب): الأفلام المنشورة ودروس آخر 60 يومًا. السكربت وحده يطلبها، والمفتاح لا يُحفظ ولا يُطبع.
- أطوال الأفلام تُقرأ من الملفات وتبقى بعد حذفها.
- إذا فشل مصدر بقيت آخر قيمة له، وسُجّل نوع الخطأ في `errors` وظهر تنبيه في الرئيسية.
- لا يُحفظ من crontab إلا: متوقف أم لا، حقول الموعد الخمسة، اسم السكربت، سلاسل القائمة، `--limit`، `--min-priority`، `--slot`. سطر الأمر نفسه ونص الأخطاء لا يُحفظان لأنهما قد يحملان مفاتيح.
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
| فيديو أو فيلم فشل نشره | `process_status='failed'`، وللفيلم `status='failed'` |
| قوائم فارغة | قائمة أرشيف أو موشن تعمل ولا شيء فيها |
| الدروس الجاهزة قليلة | أقل من 3 (`LOW_READY`) |
| المساحة الفارغة | أقل من 20 ج.ب (`LOW_DISK`) |
| البيانات قديمة | أكثر من 3 ساعات (`STALE_AFTER`) |
| فيلم بلا ملف | ملف الفيلم غير موجود |

## التشغيل محليًّا

ضع نسخة من قاعدة البيانات في `data/abuhafs.db`، ثم:

```bash
python scripts/dashboard_snapshot.py --logs DIR --crontab crontab.txt --site site_videos.tsv --root DIR
uvicorn src.dashboard_app:app --port 8000
pytest tests/test_overview.py tests/test_actions.py tests/test_controls.py
```

إنشاء مستخدم للدخول: `docs/auth-and-database.md`.
