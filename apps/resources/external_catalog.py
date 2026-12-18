"""Shared rules for adding contractor positions and planning equipment."""
from django.core.exceptions import ValidationError
from .position_catalog import position_key


def external_resource(company, model, name, available):
    """Call under the company lock with the active, selectable catalogue."""
    name = ' '.join(name.split())
    key = position_key(name)
    if not key or len(name) > 150 or '\x00' in name:
        raise ValidationError('Введите название ресурса до 150 символов.')
    matches = [r for r in available.values() if r.is_external and position_key(r.name) == key]
    if len(matches) > 1:
        raise ValidationError('Есть несколько внешних позиций с таким названием. Выберите из списка.')
    if matches:
        return matches[0]
    inactive = model.objects.filter(company=company, is_external=True, is_active=False)
    if any(position_key(existing) == key for existing in inactive.values_list('name', flat=True)):
        raise ValidationError('Такая внешняя позиция неактивна или на проверке. Проверьте справочник.')
    item = model.objects.create(company=company, name=name, is_external=True)
    available[item.pk] = item
    return item
