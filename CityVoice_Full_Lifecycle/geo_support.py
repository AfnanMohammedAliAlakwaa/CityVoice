from pathlib import Path
import os,sys,random,hashlib

def normalize_name(value):
    import unicodedata
    value = unicodedata.normalize('NFKC', str(value))
    table = str.maketrans({'أ':'ا', 'إ':'ا', 'آ':'ا', 'ى':'ي', 'ـ':''})
    return ' '.join(''.join(c for c in value.translate(table)
                           if not unicodedata.combining(c)).split())

def setup_django(project_root):
    root = Path(project_root).resolve()
    app_root = root / 'operational_system'
    if not (app_root / 'manage.py').is_file():
        raise ValueError('ضعي مجلد الحزمة داخل CityVoice بجوار operational_system، أو حددي --project-root.')
    sys.path.insert(0, str(app_root))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'operational_config.settings')
    import django
    django.setup()

def usable_boundary(geometry):
    return (geometry is not None and not geometry.empty
            and geometry.srid == 4326 and geometry.valid)

def spatial_candidates(models, using, config, district_id=None):
    districts = list(models['District'].objects.using(using).filter(is_active=True).order_by('pk'))
    candidates = [d for d in districts if
                  (d.pk == district_id if district_id is not None else
                   normalize_name(d.name_ar) == normalize_name(config.get('district_name', 'معين')))]
    if len(candidates) != 1:
        raise ValueError('لا توجد مديرية نشطة واحدة مطابقة. راجعي --inspect أو حددي --district-id.')
    district = candidates[0]
    if not usable_boundary(district.boundary):
        raise ValueError('حدود المديرية غير متاحة أو غير صالحة أو ليست EPSG:4326. لا تُولّد نقاط تقريبية بدلًا منها.')
    valid, skipped = [], []
    for n in models['Neighborhood'].objects.using(using).filter(
            district_id=district.pk,is_active=True).order_by('pk'):
        if not usable_boundary(n.boundary):
            skipped.append({'id':n.pk,'name_ar':n.name_ar,'reason':'حدود مفقودة أو غير صالحة أو SRID مختلف'})
            continue
        intersection = n.boundary.intersection(district.boundary)
        if intersection.empty or intersection.area <= 0:
            skipped.append({'id':n.pk,'name_ar':n.name_ar,'reason':'لا يوجد تقاطع مساحي صالح مع المديرية'})
            continue
        valid.append((n, intersection))
    if not valid:
        raise ValueError('لا توجد حدود أحياء نشطة صالحة داخل المديرية؛ لا يمكن وضع نقاط اختبار آمنة مكانيًا.')
    return district, valid, skipped

def propose_point(row, neighborhood, region, district, models, using, used):
    from django.contrib.gis.geos import Point
    seed = int.from_bytes(hashlib.sha256(row['id'].encode()).digest()[:8], 'big')
    generator = random.Random(seed)
    xmin,ymin,xmax,ymax = region.extent
    probe = models['Complaint']()
    for _ in range(2000):
        point = Point(generator.uniform(xmin,xmax),generator.uniform(ymin,ymax),srid=4326)
        coords = (round(point.x,12),round(point.y,12))
        if coords in used or not region.contains(point) or not district.boundary.contains(point):
            continue
        # Follow Complaint.save's actual neighborhood selection rule for overlaps.
        if probe.detect_neighborhood_id(point, using=using) != neighborhood.pk:
            continue
        # Keep proposed test reports available for the employee to bind to an asset.
        if models['Asset'].objects.using(using).filter(location__equals=point).exists():
            continue
        used.add(coords)
        return point
    raise ValueError(f"تعذر اختيار نقطة داخل الحي {neighborhood.name_ar}. افحصي حدود الأحياء أو تداخلها.")
