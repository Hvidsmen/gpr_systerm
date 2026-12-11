"""Stable physical-machine identity, registration history and duplicate merging."""
from datetime import date, timedelta
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from core.permissions import EQUIPMENT_CATALOG_EDIT_ROLES, role_code
from apps.audit.models import AuditLog
from .models import Equipment, EquipmentPlateHistory


def _token(value):
    return re.sub(r'[^0-9a-zа-я]', '', (value or '').casefold().replace('ё', 'е'))


def _require_editor(user):
    if role_code(user) not in EQUIPMENT_CATALOG_EDIT_ROLES:
        raise PermissionDenied('Недостаточно прав для изменения идентичности техники.')


def _clean_reason(reason):
    value = ' '.join((reason or '').split())
    if not value:
        raise ValidationError('Укажите основание изменения.')
    return value


def _validate_day(day):
    if not day:
        raise ValidationError('Укажите дату изменения.')
    if day > timezone.localdate():
        raise ValidationError('Дата изменения не может быть в будущем.')


def _plate_collision(machine, plate):
    return Equipment.objects.filter(
        company=machine.company, merged_into__isnull=True, plate_number__iexact=plate,
    ).exclude(pk=machine.pk).first()


@transaction.atomic
def change_plate(user, equipment, new_plate, effective_date, reason):
    _require_editor(user)
    _validate_day(effective_date)
    reason = _clean_reason(reason)
    machine = Equipment.objects.select_for_update().get(pk=equipment.pk, company=user.company)
    if machine.merged_into_id:
        raise ValidationError('Номер нужно изменять в основной карточке объединённой машины.')
    new_plate = ' '.join((new_plate or '').split())[:50]
    if not new_plate:
        raise ValidationError('Укажите новый госномер.')
    if _token(new_plate) == _token(machine.plate_number):
        raise ValidationError('Новый госномер совпадает с текущим.')
    collision = _plate_collision(machine, new_plate)
    if collision:
        raise ValidationError(
            f'Номер уже указан у машины «{collision}». Сначала объедините карточки техники.'
        )
    future = machine.plate_history.filter(valid_from__gt=effective_date).exists()
    if future:
        raise ValidationError('В истории уже есть более поздняя смена номера. Сначала исправьте хронологию.')
    old_plate = machine.plate_number
    if old_plate:
        current = machine.plate_history.filter(
            plate_number=old_plate, valid_to__isnull=True,
        ).order_by('-valid_from', '-pk').first()
        if current:
            if current.valid_from and current.valid_from >= effective_date:
                raise ValidationError('Дата новой регистрации должна быть позже начала действия текущего номера.')
            current.valid_to = effective_date - timedelta(days=1)
            current.reason = current.reason or reason
            current.save(update_fields=['valid_to', 'reason', 'updated_at'])
        else:
            EquipmentPlateHistory.objects.create(
                company=machine.company, equipment=machine, plate_number=old_plate,
                valid_to=effective_date - timedelta(days=1), reason=reason, changed_by=user,
            )
    EquipmentPlateHistory.objects.create(
        company=machine.company, equipment=machine, plate_number=new_plate,
        valid_from=effective_date, reason=reason, changed_by=user,
    )
    machine.plate_number = new_plate
    machine.save(update_fields=['plate_number', 'updated_at'])
    AuditLog.objects.create(
        user=user, action='UPDATE', entity_type='resources.Equipment', entity_id=str(machine.pk),
        old_value={'plate_number': old_plate}, new_value={'plate_number': new_plate,
            'effective_date': effective_date.isoformat()}, comment=reason,
    )
    return machine


def _overlap(first_start, first_end, second_start, second_end):
    maximum = max(first_start, second_start)
    first_limit = first_end or date.max
    second_limit = second_end or date.max
    return maximum <= min(first_limit, second_limit)


def merge_conflicts(target, source):
    """Return conflicts that cannot be resolved without choosing which fact survives."""
    from apps.production.dispatch_models import EquipmentActivity
    from apps.production.equipment_operations_models import EquipmentAssignment, EquipmentStateChange
    from apps.production.transport_models import EquipmentCampStay, EquipmentDayRecord
    from apps.production.transport_details_models import EquipmentDayDetails

    issues = []
    target_manual = set(EquipmentActivity.objects.filter(
        equipment=target, source_kind='MANUAL').values_list('date', 'shift'))
    duplicate_manual = sorted(target_manual & set(EquipmentActivity.objects.filter(
        equipment=source, source_kind='MANUAL').values_list('date', 'shift')))
    if duplicate_manual:
        issues.append('ручной факт за ' + ', '.join(f'{day:%d.%m.%Y}, смена {shift}' for day, shift in duplicate_manual[:5]))
    target_states = set(EquipmentStateChange.objects.filter(
        equipment=target, is_cancelled=False).values_list('effective_date', 'shift'))
    duplicate_states = sorted(target_states & set(EquipmentStateChange.objects.filter(
        equipment=source, is_cancelled=False).values_list('effective_date', 'shift')))
    if duplicate_states:
        issues.append('состояние за ' + ', '.join(f'{day:%d.%m.%Y}, смена {shift}' for day, shift in duplicate_states[:5]))
    for model, label in ((EquipmentDayRecord, 'работа техники'), (EquipmentDayDetails, 'ремонтные сведения')):
        dates = sorted(set(model.objects.filter(equipment=target).values_list('date', flat=True)) &
            set(model.objects.filter(equipment=source).values_list('date', flat=True)))
        if dates:
            issues.append(label + ' за ' + ', '.join(f'{day:%d.%m.%Y}' for day in dates[:5]))
    target_assignments = list(EquipmentAssignment.objects.filter(
        equipment=target, cancelled_at__isnull=True).values('start_date', 'end_date', 'shift'))
    source_assignments = list(EquipmentAssignment.objects.filter(
        equipment=source, cancelled_at__isnull=True).values('start_date', 'end_date', 'shift'))
    if any(left['shift'] == right['shift'] and _overlap(left['start_date'], left['end_date'], right['start_date'], right['end_date'])
            for left in target_assignments for right in source_assignments):
        issues.append('пересекающиеся действующие назначения')
    target_stays = list(EquipmentCampStay.objects.filter(
        equipment=target, cancelled_at__isnull=True).values('arrived_on', 'departed_on'))
    source_stays = list(EquipmentCampStay.objects.filter(
        equipment=source, cancelled_at__isnull=True).values('arrived_on', 'departed_on'))
    if any(_overlap(left['arrived_on'], left['departed_on'], right['arrived_on'], right['departed_on'])
            for left in target_stays for right in source_stays):
        issues.append('пересекающиеся периоды нахождения')
    return issues


def _merge_plate_history(target, source, effective_date, reason, user):
    source_plate = source.plate_number
    target_plate = target.plate_number
    source_rows = source.plate_history.all()
    if source_plate and not source_rows.filter(plate_number=source_plate).exists():
        EquipmentPlateHistory.objects.create(
            company=target.company, equipment=source, plate_number=source_plate,
            reason=reason, changed_by=user,
        )
    source.plate_history.update(equipment=target)
    if source_plate and _token(source_plate) != _token(target_plate):
        for row in target.plate_history.filter(plate_number=source_plate, valid_to__isnull=True):
            if not row.valid_from or row.valid_from < effective_date:
                row.valid_to = effective_date - timedelta(days=1)
                row.reason = row.reason or reason
                row.save(update_fields=['valid_to', 'reason', 'updated_at'])
    if target_plate:
        current = target.plate_history.filter(plate_number=target_plate, valid_to__isnull=True).order_by('-pk').first()
        if current and current.valid_from is None and source_plate and _token(source_plate) != _token(target_plate):
            current.valid_from = effective_date
            current.reason = current.reason or reason
            current.changed_by = current.changed_by or user
            current.save(update_fields=['valid_from', 'reason', 'changed_by', 'updated_at'])
        elif not current:
            EquipmentPlateHistory.objects.create(
                company=target.company, equipment=target, plate_number=target_plate,
                valid_from=effective_date, reason=reason, changed_by=user,
            )


@transaction.atomic
def merge_equipment_units(user, target, source, effective_date, reason):
    _require_editor(user)
    _validate_day(effective_date)
    reason = _clean_reason(reason)
    locked = {row.pk: row for row in Equipment.objects.select_for_update().filter(
        company=user.company, pk__in=[target.pk, source.pk])}
    if len(locked) != 2 or target.pk == source.pk:
        raise ValidationError('Выберите две разные машины своей компании.')
    target, source = locked[target.pk], locked[source.pk]
    if target.merged_into_id or source.merged_into_id:
        raise ValidationError('Одна из выбранных карточек уже была объединена.')
    if target.vin and source.vin and _token(target.vin) != _token(source.vin):
        raise ValidationError('VIN / заводские номера различаются. Такие карточки нельзя объединить.')
    issues = merge_conflicts(target, source)
    if issues:
        raise ValidationError('Сначала устраните конфликты: ' + '; '.join(issues) + '.')

    from apps.accounts.models import UatVehicle
    from apps.production.dispatch_models import EmployeeActivity, EquipmentActivity
    from apps.production.equipment_operations_models import EquipmentAssignment, EquipmentStateChange
    from apps.production.models import EquipmentFact
    from apps.production.transport_models import (
        EquipmentCampStay, EquipmentDayRecord, EquipmentTransportControl, EquipmentTransportEvent,
    )
    from apps.production.transport_details_models import EquipmentDayDetails
    from .catalogue_review_models import CatalogueReviewRequest
    from .transport_import_models import TransportImportRow

    before = {'target': target.pk, 'source': source.pk, 'target_plate': target.plate_number,
        'source_plate': source.plate_number, 'vin': target.vin or source.vin}
    _merge_plate_history(target, source, effective_date, reason, user)
    target.operator_positions.add(*source.operator_positions.all())
    for model in (EquipmentFact, EquipmentActivity, EmployeeActivity, EquipmentAssignment,
            EquipmentStateChange, EquipmentCampStay, EquipmentTransportEvent,
            EquipmentDayRecord, EquipmentDayDetails):
        model.objects.filter(equipment=source).update(equipment=target)
    UatVehicle.objects.filter(equipment=source).update(equipment=target, match_status='MATCHED', match_basis='MANUAL')
    TransportImportRow.objects.filter(equipment=source).update(equipment=target)
    TransportImportRow.objects.filter(duplicate_of=source).update(duplicate_of=target)
    source_control = EquipmentTransportControl.objects.filter(equipment=source).first()
    if source_control:
        if EquipmentTransportControl.objects.filter(equipment=target).exists():
            source_control.delete()
        else:
            source_control.equipment = target
            source_control.save(update_fields=['equipment', 'updated_at'])
    source_review = CatalogueReviewRequest.objects.filter(machine=source).first()
    if source_review and not CatalogueReviewRequest.objects.filter(machine=target).exists():
        source_review.machine = target
        source_review.save(update_fields=['machine', 'updated_at'])

    changed = []
    for field in ('vin', 'inventory_number', 'brand_model', 'manufacture_year', 'site_name', 'operator_position'):
        target_value = getattr(target, field + '_id', None) if field == 'operator_position' else getattr(target, field)
        if not target_value:
            value = getattr(source, field + '_id', None) if field == 'operator_position' else getattr(source, field)
            if value:
                if field == 'operator_position':
                    target.operator_position_id = value
                else:
                    setattr(target, field, value)
                changed.append(field)
    if changed:
        target.save(update_fields=[*changed, 'updated_at'])
    source.plate_number = ''
    source.is_active = False
    source.merged_into = target
    source.merged_at = timezone.now()
    source.merged_by = user
    source.merge_reason = reason
    source.save(update_fields=['plate_number', 'is_active', 'merged_into', 'merged_at', 'merged_by', 'merge_reason', 'updated_at'])
    AuditLog.objects.create(
        user=user, action='UPDATE', entity_type='resources.Equipment', entity_id=str(target.pk),
        old_value=before, new_value={'merged_source': source.pk, 'plate_number': target.plate_number,
            'effective_date': effective_date.isoformat()}, comment=reason,
    )
    return target
