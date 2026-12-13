CityVoice — تحديث ETL وجودة البيانات 2.0
========================================
هذه ترقية للنسخة التي طبّقتِ فيها warehouse migrations 0001 إلى 0006 وشغّلتِ ETL بنجاح.
تحافظ على 3 Fact و11 Dimension. أُضيف جدول إداري واحد فقط لملاحظات الجودة: dw_etl_data_quality_issue.
قواعد المعالجة مطبقة في الكود، ومعها اختبارات قابلة لإعادة التشغيل وعرض تجريبي وتقارير جودة.

التثبيت خطوة بخطوة
-----------------
1) أغلقي أي تشغيل ETL جارٍ، وفكّي ضغط الحزمة خارج المشروع.
2) افتحي مجلد CityVoice الذي يحتوي analytical_system وoperational_system وrun_cityvoice_etl.py.
3) انسخي محتويات الحزمة إلى هذا المجلد وادمجي المجلدات، مع استبدال الملفات المطابقة.
   مثال الوجهة الصحيحة:
   C:\Users\USERWD\CityVoice\analytical_system\warehouse\etl\quality.py
   C:\Users\USERWD\CityVoice\analytical_system\warehouse\models.py
   C:\Users\USERWD\CityVoice\analytical_system\warehouse\migrations\0007_data_quality_contract.py
   C:\Users\USERWD\CityVoice\run_cityvoice_etl.py
   C:\Users\USERWD\CityVoice\verify_cityvoice_etl.py
   C:\Users\USERWD\CityVoice\demo_cityvoice_etl_quality.py
   الحزمة لا تحتوي migrations 0001–0006: احتفظي بالموجودة عندك. لا تحذفي مجلد warehouse أو migrations.
4) من Terminal داخل C:\Users\USERWD\CityVoice والبيئة (.venv) مفعّلة، شغلي واحدًا بعد الآخر:

python .\analytical_system\manage.py check
python .\analytical_system\manage.py migrate warehouse --database default
python .\analytical_system\manage.py makemigrations warehouse --check --dry-run

المتوقع: لا أخطاء، Applying warehouse.0007_data_quality_contract... OK، ثم No changes detected.

5) شغّلي الاختبارات المعزولة:

python .\verify_cityvoice_etl.py

المتوقع: Ran 102 tests ثم OK.
هذه الاختبارات تنشئ SQLite في الذاكرة فقط؛ لا تقرأ بيانات مشروعك ولا تغيّر قواعد PostgreSQL.
تتطلب Django الموجود أصلًا في البيئة الافتراضية. لا تثبتي نسخًا أخرى لتشغيلها.

6) افحصي الاتصال واستعلامات PostGIS الفعلية على جهازك:

python .\run_cityvoice_etl.py --check

المتوقع: Connection/schema check succeeded; no warehouse data changed.

7) استخرجي تقرير الفحص قبل التحميل:

python .\run_cityvoice_etl.py --validate --report .\etl_reports\preflight.json

هذا يقرأ المصدر ويفحص القواعد والتحويلات دون نشر بيانات أو إنشاء سجل تشغيل في المستودع.
افتحي etl_reports\preflight.html لمعرفة التصحيحات والتحذيرات والعزل المتوقع.
وضع --validate لا ينفذ upsert أو قيود قاعدة الوجهة، لذا لا يغني عن نجاح التحميل الفعلي.

8) حمّلي اللقطة مع تقرير النتيجة الفعلية:

python .\run_cityvoice_etl.py --report .\etl_reports\latest_quality.json

افتحي etl_reports\latest_quality.html. كلمة succeeded تعني اكتمال عملية النشر؛ راجعي كذلك التحذيرات والمرفوضات.
قد يُحمَّل بلاغ صحيح مع تحذير، وقد يُعزل سجل مخالف وتبقى بقية السجلات الصحيحة محملة.
إذا فشلت العملية بشكل عام، تُستعاد اللقطة السابقة ولا يُنشر نصف تحميل.
عند وجود خطأ في migration أو --check، أرسلي الناتج قبل المتابعة.

9) بعد نجاح التحميل اختاري Refresh في Power BI، وتراجع زميلاتك حقول الجودة والفلاتر الموضحة في دليل التحليل.
الأسماء والاتصال يقرآن من إعدادات مشروع كل زميلة؛ لا يوجد اسم قاعدة أو كلمة مرور ثابتان في المشغّل.

عرض إثبات للمناقشة — بيانات اصطناعية فقط
---------------------------------------
python .\demo_cityvoice_etl_quality.py

المتوقع: passed_scenarios: 9، وتقرير etl_reports\demo_quality_report.html.
يُظهر تصحيح HIGH و٤، وعزل تقييم خاطئ مع إبقاء البلاغ، وإلغاء تعليق طويل دون قصّه، وحالة انتظار غير معروفة عند تلف سجلها،
وموقعًا خارج المديرية دون نقله، ورفض أولوية مجهولة وإحداثيات غير صالحة، وعدم اختلاق تاريخ حل من سجل تالف، وعدم التكرار.
العرض يستخدم SQLite معزولة وبيانات اختبار؛ لا يضيف بلاغات تجريبية إلى نظامكم.
داخل etl_quality_docs\examples نسخ من مخرجات هذا العرض، وعليها علامة بيانات تجريبية.

إعادة تصدير تقرير تشغيل ناجح دون تحميل جديد
-----------------------------------------
python .\analytical_system\manage.py export_etl_quality_report --report .\etl_reports\saved_audit.json

لرقم تشغيل محدد أضيفي --run-id ثم رقمه. التقرير يأخذ الملاحظات الإدارية المخزنة في المستودع فقط.

ما تغير؟
--------
- قاموس صريح لتوحيد الأكواد المعروفة والمسافات وحالة الحروف وبعض الأرقام العربية؛ لا يوجد تصحيح تشابه أو تخمين هوية.
- فحص المعرفات والأنواع والتكرار والعلاقات والخدمات والحالات وتواريخ الأحداث والتسلسل الزمني.
- عزل السجل الفرعي الفاسد وإظهار اكتمال المؤشرات؛ NULL ليست صفرًا.
- فحص نقاط البلاغات وحدود المديرية والأحياء باستخدام PostGIS، مع بيان الحدود الرسمية والتقريبية.
- سجلات تشغيل/رفض/ملاحظات جودة وتقارير JSON وHTML، ومطابقة أعداد الصفوف الحالية مع الصفوف المنشورة.
- إبقاء المصدر للقراءة فقط، ولقطة Repeatable Read، وقفل تشغيل متزامن، ونشر ذري، وتحديث دون تكرار.

حدود الدليل والاختبار
--------------------
نجحت الاختبارات المعزولة على Django 5.2.19 وSQLite، ويشمل ذلك الترقية من 0006 إلى 0007 دون فقد سجل موجود.
لم تُشغَّل هذه النسخة الجديدة هنا على PostgreSQL/PostGIS الخاص بك. خطوة --check والتحقق المحلي والتقرير المنشور تثبت التكامل هناك.
اختبارات المكان هنا تختبر قرارات المعالجة بمدخلات تغطية اصطناعية؛ تنفيذ ST_Covers على مضلعاتكم الفعلية يتم عند --check/التشغيل المحلي.
القواعد موثقة وفق النماذج التي أرسلتِها، ولا تعني عبارة "شامل" إصلاح أي خطأ محتمل أو استعادة تاريخ غير مسجل أصلًا.
الحزمة لا تنفذ SCD2 أو تحميلًا تزايديًا أو جدولة تلقائية؛ التحميل لقطة كاملة مع upsert، والأبعاد Type 1.
المصدر المادي لكل Fact ودقة المؤشرات وفلاتر Power BI موضحة في etl_quality_docs\DATA_QUALITY_AR.md.
