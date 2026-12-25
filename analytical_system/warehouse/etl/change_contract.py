"""Versioned operational CDC contract; payloads store identifiers only."""
CONTRACT_VERSION = 'cityvoice-cdc-1'
TABLES = {
 'services': ('municipal_services_municipalservice', 'id,name_ar,is_active,updated_at'),
 'categories': ('municipal_services_servicecategory','id,service_id,name_ar,is_active,updated_at'),
 'districts': ('locations_district','id,name_ar,is_active,updated_at,boundary'),
 'neighborhoods': ('locations_neighborhood','id,district_id,name_ar,is_active,boundary_source,updated_at,boundary'),
 'asset_types': ('assets_assettype','id,service_id,name_ar,is_active,updated_at'),
 'assets': ('assets_municipalasset','id,asset_code,asset_type_id,name_ar,status,condition,updated_at'),
 'teams': ('maintenance_maintenanceteam','id,name,service_id,is_active,updated_at'),
 'workers': ('accounts_user','id,username,first_name,last_name,is_active,role,worker_service_id'),
 'complaints': ('complaints_complaint','id,reference_number,service_id,category_id,asset_id,neighborhood_id,priority,status,created_at,updated_at,photo,location'),
 'history': ('complaints_complainthistory','id,complaint_id,action,changes,created_at'),
 'feedback': ('feedback_complaintfeedback','id,complaint_id,rating,comment,created_at,updated_at'),
 'orders': ('maintenance_workorder','id,complaint_id,team_id,assigned_to_id,status,scheduled_for,accepted_at,started_at,completed_at,completion_result,asset_condition_after,completion_photo,created_at,updated_at'),
 'assignments': ('maintenance_workorderassignmenthistory','id,work_order_id,previous_assigned_to_id,new_assigned_to_id,created_at'),
 'queue': ('maintenance_workorderqueueentry','id,complaint_id,service_id,status,work_order_id,created_at,processed_at,updated_at'),
}
LINK_FIELDS = ('complaint_id','work_order_id','service_id','category_id','asset_id','asset_type_id','district_id','neighborhood_id','team_id','assigned_to_id','previous_assigned_to_id','new_assigned_to_id')
