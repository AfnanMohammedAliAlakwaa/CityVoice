"""Pure transformations of a consistent source snapshot; no database writes."""
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

PRIORITIES = {"low": "منخفضة", "medium": "متوسطة", "high": "عالية", "urgent": "عاجلة"}
COMPLAINT_STATUSES = {
    "submitted": "مُقدَّم", "under_review": "قيد المراجعة", "assigned": "تم الإسناد",
    "in_progress": "قيد التنفيذ", "resolved": "تم الحل", "closed": "مغلق", "rejected": "مرفوض",
}
ORDER_STATUSES = {
    "assigned": "تم الإسناد", "accepted": "تم قبول المهمة", "in_progress": "قيد التنفيذ",
    "completed": "مكتمل", "cancelled": "ملغي",
}
RESULTS = {"repaired", "partially_repaired", "not_repaired"}
CONDITIONS = {"good", "fair", "poor", "critical"}


class SourceDataError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise SourceDataError(message)


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(isinstance(value, datetime) and value.utcoffset() is not None, "missing_or_naive_timestamp")
    return value


def minutes(start, end):
    if start is None or end is None:
        return None
    seconds = Decimal(str((timestamp(end) - timestamp(start)).total_seconds()))
    require(seconds >= 0, "negative_duration")
    return (seconds / Decimal(60)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def latest(*values):
    return max((timestamp(v) for v in values if v is not None), default=None)


def grouped(rows, key):
    result = defaultdict(list)
    for row in rows:
        result[row[key]].append(row)
    for values in result.values():
        values.sort(key=lambda r: (timestamp(r["created_at"]), r["id"]))
    return result


def change(event, field, side="new", valid=None):
    data = event.get("changes") or {}
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (ValueError, TypeError):
            return None
    if not isinstance(data, dict) or not isinstance(data.get(field), dict):
        return None
    values = data[field]
    value = values.get(f"{side}_value", values.get(side))
    if valid:
        if isinstance(value,str) and value in valid:
            return value
        # Source history may store exact display labels instead of the codes.
        return next((code for code, label in valid.items() if value == label), None)
    return value


def queue_metrics(rows, complaint):
    active = []
    ended = {"assigned": [], "cancelled": []}
    for row in rows:
        require(row["service_id"] == complaint["service_id"], "queue_service_mismatch")
        start = timestamp(row["created_at"])
        require(start >= timestamp(complaint["created_at"]), "queue_before_complaint")
        status = row["status"]
        require(status in {"waiting", "assigned", "cancelled"}, "unknown_queue_status")
        if status == "waiting":
            require(row.get("processed_at") is None and row.get("work_order_id") is None, "invalid_waiting_request")
            active.append(row)
        else:
            require(row.get("processed_at") is not None, "missing_queue_processed_at")
            require((row.get("work_order_id") is not None) == (status == "assigned"), "invalid_queue_order_binding")
            ended[status].append(minutes(start, row["processed_at"]))
    require(len(active) <= 1, "multiple_active_queue_requests")
    return {
        "is_waiting_for_team": bool(active),
        "active_queue_source_id": active[0]["id"] if active else None,
        "active_queue_entered_at": active[0]["created_at"] if active else None,
        "queue_request_count": len(rows),
        "queue_assigned_count": len(ended["assigned"]),
        "queue_cancelled_count": len(ended["cancelled"]),
        "queue_assigned_wait_minutes": sum(ended["assigned"], Decimal(0)) if ended["assigned"] else None,
        "queue_cancelled_wait_minutes": sum(ended["cancelled"], Decimal(0)) if ended["cancelled"] else None,
        "queue_source_updated_at": latest(*(r["updated_at"] for r in rows)),
    }


def complaint_values(row, history, queue, feedback, order):
    submitted = timestamp(row["created_at"])
    require(row["status"] in COMPLAINT_STATUSES, "unknown_complaint_status")
    require(row["priority"] in PRIORITIES, "unknown_priority")
    require(row.get("reference_number") and len(row["reference_number"]) <= 25, "invalid_reference")
    require(row.get("srid") == 4326, "invalid_location_srid")
    require(row.get("latitude") is not None and row.get("longitude") is not None, "missing_coordinates")
    lat, lon = Decimal(str(row["latitude"])), Decimal(str(row["longitude"]))
    require(lat.is_finite() and lon.is_finite() and -90 <= lat <= 90 and -180 <= lon <= 180, "invalid_coordinates")
    review = next((e for e in history if e["action"] == "reviewed"), None)
    reviewed_at = timestamp(review["created_at"]) if review else None
    resolved = [timestamp(e["created_at"]) for e in history if change(e, "status", valid=COMPLAINT_STATUSES) == "resolved"]
    closed = [timestamp(e["created_at"]) for e in history if change(e, "status", valid=COMPLAINT_STATUSES) == "closed"]
    # Documented source WorkOrder.save resolves a complaint on a repaired completion.
    if order and order["status"] == "completed" and order.get("completion_result") == "repaired" and order.get("completed_at"):
        resolved.append(timestamp(order["completed_at"]))
    resolved_at, closed_at = min(resolved, default=None), min(closed, default=None)
    for end in (reviewed_at, resolved_at, closed_at):
        minutes(submitted, end)
    # No explicit stored system suggestion exists in the supplied source model.
    confirmed = change(review, "priority", valid=PRIORITIES) if review else None
    values = {
        "reference_number": row["reference_number"], "priority_id": row["priority"],
        "status_id": row["status"], "submitted_at": submitted,
        "latitude": lat.quantize(Decimal("0.0000001")), "longitude": lon.quantize(Decimal("0.0000001")),
        "has_photo": bool(row.get("photo")), "first_reviewed_at": reviewed_at,
        "first_response_minutes": minutes(submitted, reviewed_at),
        "first_resolved_at": resolved_at, "first_resolution_minutes": minutes(submitted, resolved_at),
        "first_closed_at": closed_at, "suggested_priority_id": None,
        "confirmed_priority_id": confirmed, "priority_changed": None,
        "source_updated_at": timestamp(row["updated_at"]),
        "feedback_source_id": None, "feedback_rating": None, "feedback_comment": "",
        "feedback_created_at": None, "feedback_source_updated_at": None,
    }
    if feedback:
        rating = feedback["rating"]
        require(isinstance(rating, int) and 1 <= rating <= 5, "invalid_feedback_rating")
        comment = feedback.get("comment") or ""
        require(len(comment) <= 1000, "feedback_comment_too_long")
        minutes(submitted, feedback["created_at"])
        # A later reopening does not invalidate an already stored feedback record.
        values.update(feedback_source_id=feedback["id"], feedback_rating=rating,
                      feedback_comment=comment, feedback_created_at=timestamp(feedback["created_at"]),
                      feedback_source_updated_at=timestamp(feedback["updated_at"]))
    values.update(queue_metrics(queue, row))
    values.update(queue_metrics_complete=not row.get("_queue_incomplete",False),
                  history_metrics_complete=not row.get("_history_incomplete",False),
                  feedback_quality_status=("invalid" if row.get("_feedback_incomplete") else "warning" if row.get("_feedback_warning") else "valid" if feedback else "absent"),
                  spatial_quality_status=row.get("_spatial_status","unchecked"))
    if row.get("_queue_incomplete"):
        for field in ("is_waiting_for_team","active_queue_source_id","active_queue_entered_at",
                      "queue_request_count","queue_assigned_count","queue_cancelled_count",
                      "queue_assigned_wait_minutes","queue_cancelled_wait_minutes","queue_source_updated_at"):
            values[field]=None
    if row.get("_history_incomplete"):
        for field in ("first_reviewed_at","first_response_minutes","first_resolved_at","first_resolution_minutes",
                      "first_closed_at","confirmed_priority_id"):
            values[field]=None
    return values


def order_values(row, complaint, history):
    require(row["status"] in ORDER_STATUSES, "unknown_work_order_status")
    created = timestamp(row["created_at"])
    accepted = timestamp(row["accepted_at"]) if row.get("accepted_at") else None
    started = timestamp(row["started_at"]) if row.get("started_at") else None
    completed = timestamp(row["completed_at"]) if row.get("completed_at") else None
    for end in (accepted, started, completed):
        minutes(created, end)
    minutes(accepted, started)
    minutes(started, completed)
    result, condition = row.get("completion_result") or None, row.get("asset_condition_after") or None
    require(result is None or result in RESULTS, "unknown_completion_result")
    require(condition is None or condition in CONDITIONS, "unknown_completion_condition")
    require(row["status"] != "completed" or completed is not None, "completed_without_timestamp")
    for event in history:
        when = timestamp(event["created_at"])
        require(when >= created and (accepted is None or when <= accepted), "reassignment_outside_assignment_phase")
    last_assignment = timestamp(history[-1]["created_at"]) if history else created
    values = {
        "source_complaint_id": complaint["id"], "complaint_reference": complaint["reference_number"],
        "priority_id": complaint["priority"], "status_id": row["status"],
        "created_at": created, "scheduled_for": row.get("scheduled_for"),
        "accepted_at": accepted, "started_at": started, "completed_at": completed,
        "completion_result_id": result, "asset_condition_after_id": condition,
        "has_completion_photo": bool(row.get("completion_photo")), "reassignment_count": len(history),
        "complaint_source_updated_at": complaint["updated_at"],
        "assignment_wait_minutes": minutes(complaint["created_at"], created),
        "acceptance_wait_minutes": minutes(created, accepted),
        "last_assignment_at": last_assignment,
        "acceptance_after_last_assignment_minutes": minutes(last_assignment, accepted),
        "execution_minutes": minutes(started, completed),
        "work_order_cycle_minutes": minutes(created, completed), "source_updated_at": row["updated_at"],
        "reassignment_metrics_complete": not row.get("_assignments_incomplete",False),
    }
    if row.get("_assignments_incomplete"):
        values.update(reassignment_count=None,last_assignment_at=None,acceptance_after_last_assignment_minutes=None)
    if row["status"]!="completed":
        # An inconsistent recorded completion cannot contribute a completed-cycle duration.
        values.update(work_order_cycle_minutes=None,execution_minutes=None)
    return values


def historical_asset_id(complaint, history, when):
    """Undo later recorded asset changes; never use the asset's current condition as history."""
    asset_id = complaint.get("asset_id")
    for event in reversed(history):
        if timestamp(event["created_at"]) <= timestamp(when):
            continue
        data = event.get("changes") or {}
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                continue
        if isinstance(data, dict) and "asset" in data:
            entry = data["asset"]
            if not isinstance(entry, dict) or "old_value" not in entry:
                raise SourceDataError("historical_asset_not_identifiable")
            asset_id = entry["old_value"]
    require(asset_id is None or (type(asset_id) is int and asset_id > 0), "invalid_historical_asset_id")
    return asset_id
