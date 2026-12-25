"""Sanitized local quality report; never includes source credentials or citizen comments."""
from html import escape
import json
from pathlib import Path
from .quality import RULESET_VERSION, RULES, Quality
from .transform import complaint_values, order_values, grouped, SourceDataError


def validate_snapshot(source, cutoff, scope_district_id=None):
    """Read-only rules/transform validation. Publication constraints are checked on real load."""
    quality=Quality(cutoff,scope_district_id)
    data=quality.prepare(source)
    complaints={r["id"]:r for r in data["complaints"]}
    histories=grouped(data["history"],"complaint_id")
    queues=grouped(data["queue"],"complaint_id")
    assignments=grouped(data["assignments"],"work_order_id")
    feedback={r["complaint_id"]:r for r in data["feedback"]}
    orders={}
    parsed_counts={"FactComplaint":0,"FactWorkOrder":0}
    for row in data["orders"]:
        try:
            order_values(row,complaints[row["complaint_id"]],assignments[row["id"]])
            orders[row["complaint_id"]]=row
            parsed_counts["FactWorkOrder"]+=1
        except (ValueError,KeyError,TypeError) as error:
            quality.issue("orders",row,"WAREHOUSE_REJECTION",action="quarantine",severity="error",
                          details={"reason_code":str(error).split(":")[0][:60]})
    for row in data["complaints"]:
        try:
            complaint_values(row,histories[row["id"]],queues[row["id"]],feedback.get(row["id"]),orders.get(row["id"]))
            parsed_counts["FactComplaint"]+=1
        except (ValueError,KeyError,TypeError) as error:
            quality.issue("complaints",row,"WAREHOUSE_REJECTION",action="quarantine",severity="error",
                          details={"reason_code":str(error).split(":")[0][:60]})
    return {"mode":"validation_only_no_writes", "snapshot_at":cutoff.isoformat(),
            "data_quality":quality.summary(), "transform_accepted_counts":parsed_counts,
            "issues":quality.issues, "rejected_records":quality.rejected,
            "limitations":["No destination upsert/constraints tested in validation-only mode.",
                           "PostGIS scope results depend on available valid source boundaries."]}


def publication_report(run):
    return {"mode":"published", "etl_run":run.pk,"status":run.status,
            "snapshot_at":run.source_cutoff_at.isoformat(), "rows_rejected":run.rows_rejected,
            "loaded_counts":run.watermarks_after.get("loaded_counts",{}),
            "load_mode":run.watermarks_after.get("mode","full_snapshot_upsert"),
            "source_event_count":run.watermarks_after.get("source_event_count",0),
            "warehouse_current_counts":run.watermarks_after.get("warehouse_current_counts",{}),
            "source_ack_status":run.watermarks_after.get("source_ack_status","legacy_full_snapshot"),
            "data_quality":run.watermarks_after.get("data_quality",{}),
            "issues":list(run.quality_issues.values("source_entity","source_record_id","rule_code",
                      "field_name","severity","action","message","details")),
            "rejected_records":list(run.rejected_records.values("source_entity","source_record_id","reason_code","reason"))}


def write_report(report, filename):
    path=Path(filename).expanduser().resolve()
    if path.suffix.lower()!=".json":
        raise ValueError("Quality report path must end in .json")
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
    issues=report.get("issues",[])
    def cell(value): return "<td>"+escape(str(value))+"</td>"
    rows="".join("<tr>"+"".join(cell(i.get(k,"")) for k in ("severity","source_entity","source_record_id","field_name","rule_code","action","message"))+"</tr>" for i in issues)
    summary=json.dumps({k:v for k,v in report.items() if k not in {"issues","rejected_records"}},ensure_ascii=False,indent=2,default=str)
    banner=""
    if report.get("dataset"):
        banner='<p style="background:#fff1c7;padding:16px"><strong>بيانات تجريبية معزولة — ليست بياناتكم الفعلية ولا اختبارًا حيًا لـPostGIS.</strong></p>'
    html='''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<title>CityVoice | تقرير جودة البيانات</title>
<style>body{font:16px system-ui;margin:32px;color:#143e32}table{border-collapse:collapse;width:100%;font-size:13px}td,th{padding:9px;border:1px solid #cbd9d2;text-align:start}th{background:#e9f4ee}pre{direction:ltr;text-align:left;background:#f3f6f5;padding:16px;white-space:pre-wrap}h1{color:#14613f}</style>
<h1>CityVoice — تقرير جودة ETL</h1>'''+banner+'''
<p>التقرير يسجل القواعد والتصحيحات والتحذيرات والعزل. القيم غير المعروفة لا تُخمن، ولا يُعد غياب الملاحظة دليلًا على اكتمال التاريخ.</p>
<p>الموقع خارج النطاق يبقى محفوظًا بعلامة outside. تُستخدم حدود صالحة وST_Covers؛ الحدود المولّدة تقريبية. حالة unchecked تعني أن الفحص المكاني غير متاح.</p>
<p>هذا التقرير لا يحتوي كلمات مرور أو تعليقات المواطنين. في وضع validation_only لم تُنشر بيانات، أما published فيعرض تشغيلًا منشورًا مع فحوص قيود المستودع.</p>
<h2>الملخص</h2><pre>'''+escape(summary)+'''</pre><h2>ملاحظات الجودة</h2>
<table><thead><tr><th>الشدة</th><th>المصدر</th><th>المعرف</th><th>الحقل</th><th>القاعدة</th><th>الإجراء</th><th>التفسير</th></tr></thead><tbody>'''+rows+'''</tbody></table></html>'''
    path.with_suffix(".html").write_text(html,encoding="utf-8")
    return path
