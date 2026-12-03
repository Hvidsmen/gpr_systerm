from types import SimpleNamespace
from django import template
from django.core.exceptions import PermissionDenied
from core.permissions import check_route

register = template.Library()


@register.filter
def may(user, route):
    if not user.is_authenticated or ':' not in route:
        return False
    namespace, name = route.split(':', 1)
    try:
        check_route(user, SimpleNamespace(namespace=namespace, url_name=name, kwargs={}), 'GET')
    except PermissionDenied:
        return False
    return True


@register.filter
def has_role(user, code):
    from core.permissions import role_codes
    return code in role_codes(user)


@register.filter
def only_roles(user, csv_codes):
    from core.permissions import role_codes
    codes = role_codes(user)
    return bool(codes) and codes.issubset({code.strip() for code in csv_codes.split(',') if code.strip()})


@register.filter
def can_delete_workspace(workspace, user):
    from apps.planning.deletion import workspace_reason
    if not workspace or not may(user, 'planning:workspace_delete'):
        return False
    return not workspace_reason(workspace, user)
