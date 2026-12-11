from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from apps.resources.models import Employee
from .approval_availability import available_approvers
from .models import Company, OneCConnection, OneCDiagnosticRun, Role, User, ZupTimesheetEntry
from .one_c_timesheets import apply_timesheets, attendance_state, source_mapping


def timesheet_diagnostic():
    fields = [
        ('_Period', 'datetime'), ('_Active', 'binary'), ('_RecordKind', 'binary'),
        ('_Fld50001RRef', 'binary'), ('_Fld50002', 'datetime'),
        ('_Fld50003RRef', 'binary'), ('_Fld50004', 'numeric'), ('_Fld50005', 'numeric'),
    ]
    schema = [
        {'schema': 'dbo', 'table': '_InfoRg50000', 'column': column, 'type': kind}
        for column, kind in fields
    ]
    schema.extend([
        {'schema': 'dbo', 'table': '_Reference60000', 'column': '_IDRRef', 'type': 'binary'},
        {'schema': 'dbo', 'table': '_Reference60000', 'column': '_Code', 'type': 'nvarchar'},
        {'schema': 'dbo', 'table': '_Reference60000', 'column': '_Description', 'type': 'nvarchar'},
    ])
    return {
        'schema': schema,
        'metadata_labels': {
            'dbo._InfoRg50000': {
                'name': 'РегистрСведений.ДанныеТабельногоУчетаРабочегоВремениСотрудников',
                'columns': {
                    '_Fld50001RRef': 'Сотрудник', '_Fld50002': 'Дата',
                    '_Fld50003RRef': 'ВидИспользованияРабочегоВремени',
                    '_Fld50004': 'Часов', '_Fld50005': 'Дней',
                },
                'references': {
                    '_Fld50001RRef': ['dbo._Reference297'],
                    '_Fld50003RRef': ['dbo._Reference60000'],
                },
            },
            'dbo._Reference60000': {
                'name': 'Справочник.ВидыИспользованияРабочегоВремени', 'columns': {},
            },
        },
    }


class OneCTimesheetTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name='Табель ЗУП')
        self.connection = OneCConnection.objects.create(company=self.company, server='sql', database='zup')
        self.diagnostic = OneCDiagnosticRun.objects.create(
            connection=self.connection, server='sql', database='zup', status='DONE',
            report=timesheet_diagnostic(),
        )
        self.employee = Employee.objects.create(
            company=self.company, zup_ref='1' * 32, last_name='Иванов', first_name='Иван',
        )
        self.absent = Employee.objects.create(
            company=self.company, zup_ref='2' * 32, last_name='Петров', first_name='Пётр',
        )
        self.day = timezone.localdate() - timedelta(days=1)

    def test_source_is_resolved_from_named_metadata_without_fixed_table_number(self):
        mapping = source_mapping(self.connection)
        self.assertEqual(mapping['table'], 'dbo._InfoRg50000')
        self.assertEqual(mapping['employee_column'], '_Fld50001RRef')
        self.assertEqual(mapping['date_column'], '_Fld50002')
        self.assertEqual(mapping['kind_table'], 'dbo._Reference60000')
        self.assertEqual(mapping['hours_column'], '_Fld50004')

    def test_import_replaces_period_and_classifies_work_and_absence(self):
        old = ZupTimesheetEntry.objects.create(
            company=self.company, employee=self.employee, date=self.day,
            source_key='old', time_code='Я', hours=4, is_present=True,
        )
        run = OneCDiagnosticRun.objects.create(
            connection=self.connection, server='sql', database='zup', report={'timesheets_import': True},
        )
        report = {
            'timesheets_import': True, 'timesheets_version': 1,
            'from_date': self.day.isoformat(), 'to_date': self.day.isoformat(),
            'source_table': 'dbo._InfoRg50000', 'limited': False,
            'timesheets': [
                {'employee_ref': self.employee.zup_ref, 'date': self.day.isoformat(),
                 'kind_ref': 'a' * 32, 'time_code': 'Я', 'time_name': 'Явка',
                 'hours': '8', 'days': '1', 'direction': 1},
                {'employee_ref': self.absent.zup_ref, 'date': self.day.isoformat(),
                 'kind_ref': 'b' * 32, 'time_code': 'ОТ', 'time_name': 'Отпуск',
                 'hours': '8', 'days': '1', 'direction': 1},
            ],
        }
        result = apply_timesheets(run, report)
        self.assertFalse(ZupTimesheetEntry.objects.filter(pk=old.pk).exists())
        self.assertEqual(result['entries'], 2)
        self.assertTrue(ZupTimesheetEntry.objects.get(employee=self.employee).is_present)
        self.assertFalse(ZupTimesheetEntry.objects.get(employee=self.absent).is_present)
        run.report = {'timesheets_import': True, 'from_date': self.day.isoformat(),
                      'to_date': self.day.isoformat(), 'timesheets_result': result}
        run.status = 'DONE'; run.save(update_fields=['report', 'status'])
        state = attendance_state(self.company, self.day)
        self.assertTrue(state['loaded'])
        self.assertEqual(state['present'], {self.employee.pk})
        self.assertEqual(state['recorded'], {self.employee.pk, self.absent.pk})

    def test_empty_or_limited_import_does_not_delete_previous_data(self):
        saved = ZupTimesheetEntry.objects.create(
            company=self.company, employee=self.employee, date=self.day,
            source_key='saved', time_code='Я', hours=8, is_present=True,
        )
        run = OneCDiagnosticRun.objects.create(
            connection=self.connection, server='sql', database='zup', report={'timesheets_import': True},
        )
        base = {'timesheets_import': True, 'timesheets_version': 1,
                'from_date': self.day.isoformat(), 'to_date': self.day.isoformat(),
                'source_table': 'dbo._InfoRg50000'}
        with self.assertRaisesMessage(ValidationError, 'не вернула строк'):
            apply_timesheets(run, {**base, 'limited': False, 'timesheets': []})
        with self.assertRaisesMessage(ValidationError, 'превысил лимит'):
            apply_timesheets(run, {**base, 'limited': True, 'timesheets': [{}]})
        self.assertTrue(ZupTimesheetEntry.objects.filter(pk=saved.pk).exists())

    def test_approval_filter_fails_open_until_day_is_covered(self):
        role = Role.objects.get(code='MANAGER')
        first = User.objects.create_user(username='first-timesheet', company=self.company, role=role,
            timesheet_employee=self.employee)
        second = User.objects.create_user(username='second-timesheet', company=self.company, role=role,
            timesheet_employee=self.absent)
        self.assertEqual(available_approvers([first, second], self.company, day=self.day), [first, second])
        run = OneCDiagnosticRun.objects.create(
            connection=self.connection, server='sql', database='zup', status='DONE',
            report={'timesheets_import': True, 'from_date': self.day.isoformat(), 'to_date': self.day.isoformat()},
        )
        ZupTimesheetEntry.objects.create(company=self.company, employee=self.employee, date=self.day,
            source_key='work', time_code='Я', hours=8, is_present=True, import_run=run)
        self.assertEqual(available_approvers([first, second], self.company, day=self.day), [first])
