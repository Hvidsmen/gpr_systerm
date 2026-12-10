"""Fuel ledger policy, without granting permission to change transport."""
from django.core.exceptions import PermissionDenied
from core.permissions import object_scope_is_unrestricted, require_roles, role_codes
from . import transport

OPERATORS = transport.OPERATORS | {'FUEL_WAREHOUSE'}
READERS = transport.READERS | {'FUEL_WAREHOUSE'}


def camps_for(user):
    from apps.personnel.models import Camp
    camps=Camp.objects.filter(company=user.company)
    codes=role_codes(user)
    if 'MECHANIZATION_DISPATCHER' in codes and not object_scope_is_unrestricted(user,codes):
        objects=(user.assigned_objects.filter(company=user.company)|user.production_additional_objects.filter(company=user.company)).distinct()
        camps=camps.filter(object_links__construction_object__in=objects)
    elif not codes.isdisjoint({'ALL_FACT_DISPATCHER','PLANNER','FUEL_WAREHOUSE'}):
        camps=camps.filter(object_links__construction_object__in=user.assigned_objects.filter(company=user.company))
    return camps.distinct().order_by('name','pk')


def authorize(user, camp, write=True):
    require_roles(user, OPERATORS if write else READERS)
    if not camps_for(user).filter(pk=camp.pk).exists():
        raise PermissionDenied('Местонахождение не связано с доступными вам объектами.')
