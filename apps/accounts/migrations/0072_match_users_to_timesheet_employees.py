from collections import defaultdict
import unicodedata

from django.db import migrations


def normalize(value):
    value = unicodedata.normalize('NFKC', value or '').casefold().replace('ё', 'е')
    return ' '.join(value.split())


def match_users(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    Employee = apps.get_model('resources', 'Employee')
    alias = schema_editor.connection.alias

    for company_id in User.objects.using(alias).exclude(company_id=None).values_list('company_id', flat=True).distinct():
        users = list(User.objects.using(alias).filter(
            company_id=company_id, archived_at__isnull=True,
        ).order_by('pk'))
        employees = list(Employee.objects.using(alias).filter(
            company_id=company_id, is_active=True,
        ).order_by('pk'))
        users_by_name = defaultdict(list)
        employees_by_name = defaultdict(list)
        linked_employee_ids = set(User.objects.using(alias).filter(
            company_id=company_id, timesheet_employee_id__isnull=False,
        ).values_list('timesheet_employee_id', flat=True))

        for user in users:
            name = ' '.join(part.strip() for part in (user.last_name, user.first_name) if part and part.strip())
            key = normalize(name)
            if key:
                users_by_name[key].append(user)
        for employee in employees:
            name = employee.zup_full_name or ' '.join(
                part.strip() for part in (employee.last_name, employee.first_name, employee.middle_name)
                if part and part.strip()
            )
            key = normalize(name)
            if key:
                employees_by_name[key].append(employee)

        for user in users:
            if user.timesheet_employee_id or not user.last_name.strip() or not user.first_name.strip():
                continue
            key = normalize(f'{user.last_name} {user.first_name}')
            matches = employees_by_name.get(key, [])
            if len(users_by_name[key]) != 1 or len(matches) != 1:
                continue
            employee = matches[0]
            if employee.pk in linked_employee_ids:
                continue
            User.objects.using(alias).filter(
                pk=user.pk, timesheet_employee_id=None,
            ).update(timesheet_employee_id=employee.pk)
            linked_employee_ids.add(employee.pk)


class Migration(migrations.Migration):
    dependencies = [('accounts', '0071_recruitment_requester_role')]
    operations = [migrations.RunPython(match_users, migrations.RunPython.noop)]
