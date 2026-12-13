"""Synthetic quality demonstration: isolated in-memory SQLite, never the project databases."""
from pathlib import Path
import json
from copy import deepcopy
# This module explicitly configures an in-memory database, creates its schema, and exposes fixtures.
from verify_cityvoice_etl import dataset, at, Publisher, m
from warehouse.etl.report import publication_report, write_report


def main():
    data=dataset()
    data["districts"][0]["boundary_usable"]=True
    data["neighborhoods"][0]["boundary_usable"]=True
    for row in data["complaints"]:
        row.update(covering_district_ids=[3],covering_neighborhood_ids=[4])
    data["complaints"][0]["priority"]=" HIGH "
    data["complaints"][1]["covering_district_ids"]=[]
    data["feedback"][0].update(rating="٤",comment="X"*1001)
    data["feedback"].append(dict(data["feedback"][0],id=84,complaint_id=19,rating=9))
    data["history"][0]["changes"]="{malformed history"
    data["queue"][1]["processed_at"]=at(50)
    data["complaints"].extend([
        dict(data["complaints"][1],id=29,reference_number="DEMO-BAD-POINT",latitude=95),
        dict(data["complaints"][1],id=39,reference_number="DEMO-BAD-PRIORITY",priority="important-ish"),
    ])
    data["complaints"].append(deepcopy(data["complaints"][0]))
    before=deepcopy(data)
    run=Publisher(data,at(180)).publish()
    facts={r.source_id:r for r in m.FactComplaint.objects.filter(is_current_source_record=True)}
    evidence=[
        {"scenario":"explicit normalization", "expected":"HIGH -> high", "passed":facts[9].priority_id=="high"},
        {"scenario":"valid rating + invalid comment", "expected":"rating 4 retained, no truncated comment", "passed":facts[9].feedback_rating==4 and facts[9].feedback_comment==""},
        {"scenario":"invalid feedback child", "expected":"parent 19 loaded, rating null", "passed":facts[19].feedback_rating is None},
        {"scenario":"invalid queue child", "expected":"parent 19 loaded, waiting/count unknown", "passed":facts[19].is_waiting_for_team is None and facts[19].queue_request_count is None},
        {"scenario":"outside district", "expected":"outside point retained, not relocated", "passed":facts[19].spatial_quality_status=="outside"},
        {"scenario":"invalid point + required code", "expected":"29 and 39 quarantined", "passed":29 not in facts and 39 not in facts},
        {"scenario":"malformed history", "expected":"no guessed first-resolution date or asset observation", "passed":facts[9].first_resolved_at is None and m.FactAssetCondition.objects.count()==0},
        {"scenario":"identical duplicate", "expected":"exactly two current complaints", "passed":len(facts)==2},
        {"scenario":"source immutability", "expected":"input fixture unchanged", "passed":before==data},
    ]
    assert all(item["passed"] for item in evidence),evidence
    report=publication_report(run)
    report["dataset"]="SYNTHETIC DEMONSTRATION — isolated SQLite; not your operational records or a live PostGIS test"
    report["scenario_evidence"]=evidence
    path=Path(__file__).resolve().parent/"etl_reports"/"demo_quality_report.json"
    write_report(report,path)
    print(json.dumps({"mode":"isolated_synthetic_demo","passed_scenarios":len(evidence),
                      "json_report":str(path),"html_report":str(path.with_suffix('.html'))},ensure_ascii=False))


if __name__=="__main__": main()
