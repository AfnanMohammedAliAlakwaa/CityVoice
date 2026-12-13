"""Synthetic CityVoice lifecycle import. Defaults to read-only planning (--check)."""
from pathlib import Path
from datetime import datetime,timezone
import argparse,hashlib,json,sys
from PIL import Image
from geo_support import setup_django
from lifecycle_rules import PROFILES,hash_json,stamp
from planner import models,make_plan
from seed_backend import import_plan,existing_markers,audit_import

HERE=Path(__file__).resolve().parent

def dump(path,value):
    path=Path(path);temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=lambda x:x.isoformat()),encoding='utf-8')
    temp.replace(path)

def catalog_files(folder=HERE):
    catalog=json.loads((folder/'lifecycle_catalog.json').read_text(encoding='utf-8-sig'))
    if catalog.get('schema_version')!=3 or catalog.get('synthetic_dataset') is not True:
        raise ValueError('حزمة غير صالحة لبيانات دورة البلاغ التجريبية.')
    seen=set()
    for row in catalog['complaints']:
        if row['id'] in seen: raise ValueError('رمز صورة مكرر.')
        seen.add(row['id'])
        if not row['include']: continue
        if row['profile'] not in PROFILES: raise ValueError('حالة محاكاة غير معروفة.')
        if not row['description'].strip() or row['priority'] not in {'low','medium','high','urgent'}: raise ValueError('وصف أو أولوية غير صالحين.')
        if row.get('feedback') and (row['profile'] not in {'resolved_rated','closed_rated'} or not 1<=row['feedback']['rating']<=5): raise ValueError('تقييم غير صالح.')
        if row.get('completion_result') and (not row.get('completion_photo') or not row.get('completion_notes') or not row.get('asset_condition_after')): raise ValueError('بيانات إنجاز ناقصة.')
        for field,hash_field in [('photo','photo_sha256'),('completion_photo','completion_photo_sha256')]:
            if not row.get(field): continue
            relative=Path(row[field]);path=(folder/relative).resolve()
            if relative.is_absolute() or not path.is_relative_to(folder.resolve()) or not path.is_file(): raise ValueError('صورة مفقودة أو مسار غير مسموح: '+row['id'])
            if path.stat().st_size>5*1024*1024: raise ValueError('صورة تتجاوز حد 5MB: '+row['id'])
            if hashlib.sha256(path.read_bytes()).hexdigest()!=row.get(hash_field): raise ValueError('صورة تغيرت بعد الفحص: '+row['id'])
            with Image.open(path) as im:
                if im.format!='JPEG': raise ValueError('صور الحزمة يجب أن تكون JPG.')
                im.verify()
    return catalog

def check_source(root):
    expected=json.loads((HERE/'required_source_hashes.json').read_text(encoding='utf-8'))
    for name,digest in expected.items():
        p=Path(root)/'operational_system'/name
        if not p.is_file() or hashlib.sha256(p.read_text(encoding='utf-8-sig').encode('utf-8')).hexdigest()!=digest:
            raise ValueError('تغير كود تشغيلي مؤثر منذ مراجعته: '+name+'. يلزم مراجعته قبل الإدخال.')

def render_review(rows,summary,path,title):
    import html
    e=lambda x:html.escape(str(x))
    labels={'submitted':'مقدم','review':'قيد المراجعة','waiting':'انتظار توفر فريق','rejected':'مرفوض',
       'assigned':'مسند','accepted':'مقبول من القائد','in_progress':'قيد التنفيذ',
       'repaired_unrated':'محلول بلا تقييم','resolved_rated':'محلول ومقيّم','closed_rated':'مغلق ومقيّم',
       'partially_repaired':'إصلاح جزئي — عاد للمراجعة','not_repaired':'تعذر الإصلاح — عاد للمراجعة','cancelled':'إسناد ملغى — عاد للمراجعة'}
    cards=[]
    for row in rows:
        if not row['include']: continue
        profile=row.get('effective_profile',row['profile'])
        before=e(row['photo']);after=e(row.get('completion_photo') or '')
        pictures=f'<figure><figcaption>قبل</figcaption><img loading="lazy" src="{before}" alt="{e(row["title"])}"></figure>'
        if after: pictures+=f'<figure><figcaption>نتيجة الزيارة — محاكاة</figcaption><img loading="lazy" src="{after}" alt="نتيجة المعالجة"></figure>'
        times=''.join(f'<li>{e(k)}: <span dir="ltr">{e(v)}</span></li>' for k,v in row.get('times',{}).items())
        feedback=row.get('feedback')
        extra=(f'<p>تقييم المواطن: {feedback["rating"]}/5 — {e(feedback["comment"])}</p>' if feedback else '')
        extra+=(f'<p>فريق المعالجة: {e(row["team_name"])}؛ معرّف القائد {row["leader_id"]}</p>' if row.get('team_name') else '')
        loc=row.get('location') or {}
        if loc: extra+=f'<p>موقع اختبار: {e(loc.get("neighborhood_name"))}؛ الأصل: {e(loc.get("asset_code") or "غير مرتبط")}</p>'
        cards.append(f'<article data-service="{row["service_code"]}" data-profile="{profile}"><h2>{row["id"]} — {e(row["title"])}</h2><b>{labels[profile]}</b><p>{e(row["description"])}</p><p>التصنيف الفعلي: {e(row["category_name_ar"])}</p><div class="pair">{pictures}</div><p>{e(row.get("completion_notes",""))}</p>{extra}<details><summary>سجل التواريخ والتفاصيل</summary><ul>{times}</ul><p>{e(row["source_filename"])}</p></details></article>')
    options=''.join(f'<option value="{k}">{v}</option>' for k,v in labels.items())
    page='''<!doctype html><html dir="rtl" lang="ar"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CityVoice — مراجعة دورة البلاغ</title><style>body{font:16px/1.8 system-ui;background:#eef3f0;color:#183e32;margin:24px}header,article{background:white;padding:22px;border-radius:12px;margin:18px auto;max-width:1150px}h1{font-size:27px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:12px}figure{margin:0}img{width:100%;height:350px;object-fit:contain;background:#eef1ef}nav{padding:14px;background:#fff;position:sticky;top:0;display:flex;gap:10px;flex-wrap:wrap}input,select{font:inherit;padding:8px;max-width:100%}article[hidden]{display:none}.notice{background:#fff1d1;padding:12px}pre{white-space:pre-wrap;font-size:13px;direction:ltr;text-align:left}@media(max-width:700px){.pair{grid-template-columns:1fr}body{margin:8px}nav{position:static}}</style><header><h1>'''+e(title)+'''</h1><p class="notice">هذه بيانات وصور محاكاة للاختبار، وليست إثباتًا لأعمال أو مواقع فعلية. صور الإنجاز الجزئي والمتعذر تُبقي العطل المتبقي ظاهرًا. الحالات النهائية والفرق تُعتمد من ملف import_plan.json بعد الفحص المحلي.</p><details><summary>ملخص الحزمة أو خطة الإدخال</summary><pre>'''+e(json.dumps(summary,ensure_ascii=False,indent=2))+'''</pre></details></header><nav><select id="service"><option value="">كل الخدمات</option value="lighting"><option value="lighting">الإنارة</option><option value="water">المياه والصرف</option><option value="roads">الطرق</option><option value="waste">النفايات</option></select><select id="profile"><option value="">كل المراحل</option>'''+options+'''</select><input id="q" placeholder="بحث بالرمز أو الوصف"><span id="count"></span></nav>'''+''.join(cards)+'''<script>const cards=[...document.querySelectorAll('article')];function filter(){let n=0;for(const c of cards){c.hidden=!!((service.value&&c.dataset.service!==service.value)||(profile.value&&c.dataset.profile!==profile.value)||(q.value&&!c.textContent.toLowerCase().includes(q.value.toLowerCase())));if(!c.hidden)n++;}document.getElementById('count').textContent=n+' بلاغ';}const service=document.getElementById('service'),profile=document.getElementById('profile'),q=document.getElementById('q');[service,profile,q].forEach(x=>x.addEventListener('input',filter));filter();</script></html>'''
    page=page.replace('<option value="">كل الخدمات</option value="lighting">','<option value="">كل الخدمات</option>')
    Path(path).write_text(page,encoding='utf-8')

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group()
    for flag in ['check','apply','audit','validate-files']: modes.add_argument('--'+flag,action='store_true')
    parser.add_argument('--project-root',default=str(HERE.parent))
    args=parser.parse_args(argv)
    if hasattr(sys.stdout,'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    catalog=catalog_files()
    if args.validate_files:
        result={'status':'files_valid','database_changed':False,'summary':catalog['summary']}
        print(json.dumps(result,ensure_ascii=False,indent=2));return
    check_source(args.project_root);setup_django(args.project_root);m=models()
    current=existing_markers(m,catalog['batch_id'])
    if current and not args.audit:
        selected={r['id'] for r in catalog['complaints'] if r['include']}
        if set(current)!=selected or any(x['changes'].get('catalog_sha256')!=hash_json(catalog) for x in current.values()):
            raise ValueError('دفعة موجودة جزئيًا أو مختلفة. لن تُضاف بلاغات مكررة.')
        print(json.dumps({'status':'already_imported','complaints':len(current),'database_changed':False},ensure_ascii=False));return
    if m['History'].objects.filter(changes__demo_seed=catalog['source_batch_id']).exists():
        raise ValueError('وُجدت دفعة البلاغات المقدمة من الحزمة السابقة. أرسلي هذه النتيجة لإعداد ترقية الدفعة بدل تكرارها.')
    if args.apply or args.audit:
        path=HERE/'import_plan.json'
        if not path.is_file(): raise ValueError('شغلي --check أولًا لإنتاج خطة الإدخال.')
        plan=json.loads(path.read_text(encoding='utf-8'))
        if hash_json(catalog)!=plan['catalog_sha256']: raise ValueError('الحزمة تغيرت بعد الفحص. أعيدي --check.')
        result=audit_import(plan,m) if args.audit else import_plan(plan,catalog,m,HERE)
        report=HERE/('audit_result.json' if args.audit else 'import_result.json')
    else:
        plan=make_plan(catalog,m)
        dump(HERE/'import_plan.json',plan)
        render_review(plan['rows'],plan['summary'],HERE/'review_plan.html','خطة الإدخال بعد فحص الفرق والمواقع')
        result={k:v for k,v in plan.items() if k not in ['rows','existing_asset_baselines','existing_order_baselines']}
        result['review']='CityVoice_Full_Lifecycle/review_plan.html';report=None
    if report:
        try: dump(report,result)
        except OSError as error: result['report_warning']=str(error)
    print(json.dumps(result,ensure_ascii=False,indent=2,default=str))

if __name__=='__main__':
    try: main()
    except Exception as error:
        print(json.dumps({'status':'stopped','error':str(error),'next':'راجعي الخطأ قبل إعادة الإدخال؛ يمكن تشغيل --audit إذا كانت نتيجة محاولة حفظ سابقة غير معروفة.'},ensure_ascii=False,indent=2))
        sys.exit(1)
