from datetime import date
from decimal import Decimal

from django.db import migrations


SOURCE_DATABASE = 'YDS_PORTAL_TEST'
TARGET_DATABASE = 'YDS_PORTAL'


def restore_rows(apps, rows):
    ProjectWork = apps.get_model('works', 'ProjectWork')
    WorkPrice = apps.get_model('works', 'WorkPrice')
    restored = 0
    for row in rows:
        (work_id, company_id, section_id, complex_object_id,
         name, kind, unit, source_price) = row
        amount = Decimal(str(source_price))
        if amount <= 0:
            continue
        work = ProjectWork.objects.filter(
            pk=work_id,
            company_id=company_id,
            section_id=section_id,
            complex_object_id=complex_object_id,
            name=name,
            kind=kind,
            unit=unit,
            unit_price=0,
        ).first()
        if work is None:
            continue
        if not WorkPrice.objects.filter(work_id=work.pk, price=amount).exists():
            WorkPrice.objects.create(
                company_id=work.company_id,
                work_id=work.pk,
                price=amount,
                effective_from=date.min,
                reason='Восстановление цены из неизменённой тестовой базы YDS_PORTAL_TEST',
            )
        ProjectWork.objects.filter(pk=work.pk).update(unit_price=amount)
        restored += 1
    return restored


def restore_from_test_database(apps, schema_editor):
    connection = schema_editor.connection
    settings = connection.settings_dict
    if connection.vendor not in {'microsoft', 'mssql'} or str(settings.get('NAME', '')).casefold() != TARGET_DATABASE.casefold():
        return
    import pyodbc
    from config.mssql import integrated_connection_string

    options = settings.get('OPTIONS') or {}
    source = pyodbc.connect(integrated_connection_string(
        settings.get('HOST') or 'MSK-DB2',
        SOURCE_DATABASE,
        options.get('driver') or 'ODBC Driver 17 for SQL Server',
        True,
    ), timeout=30)
    try:
        cursor = source.cursor()
        cursor.execute('''
            SELECT id, company_id, section_id, complex_object_id,
                   name, kind, unit, unit_price
            FROM dbo.works_projectwork
            WHERE unit_price > 0
            ORDER BY id
        ''')
        restored = restore_rows(apps, cursor.fetchall())
    finally:
        source.close()
    print(f'Restored catalogue prices from {SOURCE_DATABASE}: {restored}', flush=True)


class Migration(migrations.Migration):
    dependencies = [('planning', '0066_restore_confirmed_uza_price')]
    operations = [migrations.RunPython(restore_from_test_database, migrations.RunPython.noop)]
