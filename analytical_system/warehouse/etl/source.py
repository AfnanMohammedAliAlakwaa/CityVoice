"""Read only the source columns needed by this warehouse; no source ORM imports."""
from contextlib import contextmanager
from copy import deepcopy
from django.db import connections, transaction

SOURCE_ALIAS = "cityvoice_etl_source"
# Static queries reflect the user-provided models. No user-provided table names or SQL.
QUERIES = {
    "services": 'SELECT id, name_ar, is_active, updated_at FROM municipal_services_municipalservice',
    "categories": 'SELECT id, service_id, name_ar, is_active, updated_at FROM municipal_services_servicecategory',
    "districts": '''SELECT id, name_ar, is_active, updated_at,
        CASE WHEN boundary IS NULL THEN false ELSE
          ST_SRID(boundary)=4326 AND NOT ST_IsEmpty(boundary) AND ST_IsValid(boundary,0) END AS boundary_usable
        FROM locations_district''',
    "neighborhoods": '''SELECT id, district_id, name_ar, is_active, boundary_source, updated_at,
        CASE WHEN boundary IS NULL THEN false ELSE
          ST_SRID(boundary)=4326 AND NOT ST_IsEmpty(boundary) AND ST_IsValid(boundary,0) END AS boundary_usable
        FROM locations_neighborhood''',
    "asset_types": 'SELECT id, service_id, name_ar, is_active, updated_at FROM assets_assettype',
    "assets": 'SELECT id, asset_code, asset_type_id, name_ar, status, condition, updated_at FROM assets_municipalasset',
    "teams": 'SELECT id, name, service_id, is_active, updated_at FROM maintenance_maintenanceteam',
    "workers": '''SELECT id, username, first_name, last_name, is_active, role, worker_service_id FROM accounts_user
        WHERE role = 'field_worker' OR id IN (SELECT assigned_to_id FROM maintenance_workorder)
        OR id IN (SELECT previous_assigned_to_id FROM maintenance_workorderassignmenthistory)
        OR id IN (SELECT new_assigned_to_id FROM maintenance_workorderassignmenthistory)''',
    "complaints": '''SELECT c.id, c.reference_number, c.service_id, c.category_id, c.asset_id, c.neighborhood_id,
        c.priority, c.status, c.created_at, c.updated_at, c.photo,
        CASE WHEN ST_IsEmpty(c.location) THEN NULL ELSE ST_X(c.location) END AS longitude,
        CASE WHEN ST_IsEmpty(c.location) THEN NULL ELSE ST_Y(c.location) END AS latitude,
        ST_SRID(c.location) AS srid,
        ARRAY(SELECT d.id FROM locations_district d WHERE d.is_active AND
          CASE WHEN d.boundary IS NOT NULL AND ST_SRID(d.boundary)=4326
            AND ST_IsValid(d.boundary,0) AND NOT ST_IsEmpty(d.boundary)
            AND c.location IS NOT NULL AND ST_SRID(c.location)=4326 AND NOT ST_IsEmpty(c.location)
          THEN ST_Covers(d.boundary,c.location) ELSE false END ORDER BY d.id) AS covering_district_ids,
        ARRAY(SELECT n.id FROM locations_neighborhood n JOIN locations_district d ON n.district_id=d.id
          WHERE n.is_active AND d.is_active AND
          CASE WHEN n.boundary IS NOT NULL AND ST_SRID(n.boundary)=4326
            AND ST_IsValid(n.boundary,0) AND NOT ST_IsEmpty(n.boundary)
            AND c.location IS NOT NULL AND ST_SRID(c.location)=4326 AND NOT ST_IsEmpty(c.location)
          THEN ST_Covers(n.boundary,c.location) ELSE false END ORDER BY n.id) AS covering_neighborhood_ids
        FROM complaints_complaint c''',
    "history": 'SELECT id, complaint_id, action, changes, created_at FROM complaints_complainthistory',
    "feedback": 'SELECT id, complaint_id, rating, comment, created_at, updated_at FROM feedback_complaintfeedback',
    "orders": '''SELECT id, complaint_id, team_id, assigned_to_id, status, scheduled_for,
        accepted_at, started_at, completed_at, completion_result, asset_condition_after,
        completion_photo, created_at, updated_at FROM maintenance_workorder''',
    "assignments": 'SELECT id, work_order_id, previous_assigned_to_id, new_assigned_to_id, created_at FROM maintenance_workorderassignmenthistory',
    "queue": 'SELECT id, complaint_id, service_id, status, work_order_id, created_at, processed_at, updated_at FROM maintenance_workorderqueueentry',
}


def configure_source(config, destination="default"):
    target = connections[destination]
    if target.vendor != "postgresql" or not any(name in config.get("ENGINE", "") for name in ("postgresql", "postgis")):
        raise ValueError("ETL requires PostgreSQL for both databases.")
    if str(config.get("NAME", "")) == str(target.settings_dict.get("NAME", "")):
        raise ValueError("Source and warehouse database names must differ.")
    if not config.get("NAME"):
        raise ValueError("Missing source database name.")
    source = deepcopy(target.settings_dict)
    source.update(deepcopy(config))
    source["ENGINE"] = "django.db.backends.postgresql"
    source["ATOMIC_REQUESTS"] = False
    source["AUTOCOMMIT"] = True
    source["CONN_MAX_AGE"] = 0
    options = source.setdefault("OPTIONS", {})
    # Do not inherit destination-only pool settings.
    options.pop("pool", None)
    options["options"] = (options.get("options", "") + " -c default_transaction_read_only=on").strip()
    connections.databases[SOURCE_ALIAS] = source
    return SOURCE_ALIAS


@contextmanager
def source_snapshot(alias=SOURCE_ALIAS):
    with transaction.atomic(using=alias):
        with connections[alias].cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cursor.execute("SELECT transaction_timestamp()")
            cutoff = cursor.fetchone()[0]
            data = {}
            for name, query in QUERIES.items():
                cursor.execute(query)
                columns = [col[0] for col in cursor.description]
                data[name] = [dict(zip(columns, values)) for values in cursor.fetchall()]
            yield data, cutoff


@contextmanager
def warehouse_lock(alias="default"):
    """One publication at a time; PostgreSQL releases this session lock on disconnect."""
    key = 738130672105
    with connections[alias].cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
        acquired = cursor.fetchone()[0]
    if not acquired:
        raise ValueError("Another CityVoice ETL run is active.")
    try:
        yield
    finally:
        with connections[alias].cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [key])
