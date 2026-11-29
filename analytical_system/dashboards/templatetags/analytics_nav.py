from django import template

from dashboards.access import can_access, is_manager

register = template.Library()


@register.simple_tag(takes_context=True)
def analytics_navigation(context):
    user = context['request'].user
    routes = (
        ('dashboard', 'نظرة عامة', 'view_factcomplaint', 'overview'),
        ('analysis', 'التحليلات', 'view_factworkorder', 'analytics'),
        ('findings', 'النتائج والتوصيات', 'view_factassetcondition', 'findings'),
        ('warehouse', 'مستودع البيانات', 'view_etlrun', 'warehouse'),
    )
    manager = is_manager(user)
    links = [(route, title, icon) for route, title, scope, icon in routes
             if manager or can_access(user, scope)]
    if manager:
        links.append(('users', 'المستخدمون والصلاحيات', 'users'))
    return links
