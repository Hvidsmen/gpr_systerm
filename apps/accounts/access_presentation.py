"""Shared access form configuration for AD and local accounts."""
from .models import AccessGroup


def configure_access(form, company, objects_name):
    groups = list(AccessGroup.objects.filter(company=company).select_related('role').prefetch_related('assigned_objects','production_additional_objects'))
    form.fields['access_groups'].queryset = AccessGroup.objects.filter(company=company)
    form.fields['access_groups'].label = 'Группа доступа (можно несколько)'
    form.fields['access_groups'].help_text = 'Выберите одну или несколько групп: их роли и объекты объединятся.'
    form.fields['role'].label = 'Роль'
    form.fields['role'].empty_label = 'Выберите роль'
    form.fields['role'].help_text = 'Определяет доступные разделы и действия.'
    form.fields[objects_name].label = 'Основные объекты · с ежедневными заданиями'
    form.fields[objects_name].help_text = 'По этим объектам диспетчер заполняет факт и получает ежедневные задания. Для других ограниченных ролей — область работы; местонахождения доступны по связям с объектами.'
    form.fields['production_additional_objects'].help_text = 'Для диспетчеров производства и всех направлений: можно просматривать и изменять факт, сотрудников, связи и акты, но ежедневные задания по этим объектам не создаются. Основные объекты уже доступны; повторять их не нужно.'
    form.group_options = {
        'groups': [{'id': group.pk, 'name': group.name, 'role': group.role_id, 'role_name': group.role.name, 'objects': [obj.pk for obj in group.assigned_objects.all()], 'production_additional_objects': [obj.pk for obj in group.production_additional_objects.all()]} for group in groups],
        'roles': {str(role.pk): role.code for role in form.fields['role'].queryset},
    }
    if form.is_bound:
        key = form.add_prefix('access_groups')
        selected = form.data.getlist(key) if hasattr(form.data, 'getlist') else form.data.get(key, [])
        if not isinstance(selected, (list, tuple)):
            selected = [selected]
    else:
        selected = form.initial.get('access_groups', [])
    selected_ids = {str(value.pk if hasattr(value, 'pk') else value) for value in selected}
    selected_groups = [group for group in groups if str(group.pk) in selected_ids]
    if selected_groups:
        role = sorted(selected_groups, key=lambda group: group.pk)[0].role_id
        object_ids = sorted({obj.pk for group in selected_groups for obj in group.assigned_objects.all()})
        additional_ids = sorted({obj.pk for group in selected_groups for obj in group.production_additional_objects.all()})
        for name, value in [('role', role), (objects_name, object_ids), ('production_additional_objects', additional_ids)]:
            form.fields[name].disabled = True
            form.initial[name] = value
