import json
import shutil
import subprocess
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless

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

    def test_linked_users_require_a_work_mark_for_auto_selection(self):
        role = Role.objects.get(code='MANAGER')
        first = User.objects.create_user(username='first-timesheet', company=self.company, role=role,
            timesheet_employee=self.employee)
        second = User.objects.create_user(username='second-timesheet', company=self.company, role=role,
            timesheet_employee=self.absent)
        self.assertEqual(available_approvers([first, second], self.company, day=self.day), [])
        run = OneCDiagnosticRun.objects.create(
            connection=self.connection, server='sql', database='zup', status='DONE',
            report={'timesheets_import': True, 'from_date': self.day.isoformat(), 'to_date': self.day.isoformat()},
        )
        ZupTimesheetEntry.objects.create(company=self.company, employee=self.employee, date=self.day,
            source_key='work', time_code='Я', hours=8, is_present=True, import_run=run)
        self.assertEqual(available_approvers([first, second], self.company, day=self.day), [first])

    def test_last_three_distinct_dates_ignore_weekends_and_respect_absence(self):
        from .approval_availability import recent_attendance
        def add(offset, code, present=False, name=''):
            return ZupTimesheetEntry.objects.create(company=self.company, employee=self.employee,
                date=self.day-timedelta(days=offset), source_key=code, time_code=code,
                time_name=name, is_present=present)
        def status():
            return recent_attendance(self.company, [self.employee.pk], self.day)[self.employee.pk]
        add(-1, 'Я', True)
        add(60, 'Я', True)
        self.assertFalse(status()[0])
        add(59, 'Я', True)
        self.assertTrue(status()[0])
        add(17, 'Я', True)
        add(17, 'Н', True)
        add(16, 'В')
        add(15, 'В')
        self.assertTrue(status()[0])
        self.assertIn((self.day-timedelta(days=17)).strftime('%d.%m.%Y'), status()[1])
        add(14, 'В')
        self.assertFalse(status()[0])
        add(13, 'Я', True)
        for offset, code, text in [(12, 'ОТ', 'отпуск'), (11, 'Б', 'больничный'), (10, 'МВ', 'межвахта')]:
            add(offset, code, code == 'МВ')
            self.assertFalse(status()[0])
            self.assertIn(text, status()[1])
        add(9, 'Я', True)
        self.assertTrue(status()[0])

    def test_real_register_wins_over_service_tables_and_obsolete_time_kind(self):
        report = self.diagnostic.report
        labels = report['metadata_labels']
        register = labels.pop('dbo._InfoRg50000')
        register['name'] = 'РегистрНакопления.ДанныеТабельногоУчетаРабочегоВремениСотрудников'
        register['columns']['_Fld50003RRef'] = 'ВидУчетаВремени'
        del register['columns']['_Fld50002']
        for field in report['schema']:
            if field['table'] == '_InfoRg50000':
                field['table'] = '_AccumRg11111'
        for suffix in ('DlK11112', 'BfK11113', 'St11114', 'ChngR11115'):
            key = '_AccumRg' + suffix
            report['schema'].extend([{**row, 'table': key} for row in report['schema']
                                     if row['table'] == '_AccumRg11111' and row['column'] != '_Active'])
            labels['dbo.' + key] = deepcopy(register)
        register['columns']['_Fld50008'] = 'ПереходящаяЧастьПредыдущейСмены'
        register['columns']['_Fld50007RRef'] = 'УдалитьВидВремениВытесняемый'
        labels['dbo._AccumRg11111'] = register
        labels['dbo._Reference60000']['columns'] = {'_Fld60100': 'БуквенныйКод', '_Fld60101': 'БуквенныйКодБюджетный'}
        report['schema'].extend([
            dict(schema='dbo', table='_AccumRg11111', column='_Fld50007RRef', type='binary'),
            dict(schema='dbo', table='_AccumRg11111', column='_Fld50008', type='binary'),
            dict(schema='dbo', table='_Reference60000', column='_Fld60100', type='nvarchar'),
            dict(schema='dbo', table='_Reference60000', column='_Fld60101', type='nvarchar'),
        ])
        mapping = source_mapping(self.connection, self.diagnostic)
        self.assertEqual(mapping['table'], 'dbo._AccumRg11111')
        self.assertEqual(mapping['active_column'], '_Active')
        self.assertEqual(mapping['date_column'], '_Period')
        self.assertEqual(mapping['kind_column'], '_Fld50003RRef')
        self.assertEqual(mapping['kind_code_column'], '_Fld60100')
        self.assertEqual(mapping['hours_column'], '_Fld50004')
        del labels['dbo._AccumRg11111']
        self.assertIsNone(source_mapping(self.connection, self.diagnostic))

    def test_empty_result_describes_checked_register_and_last_date(self):
        report = dict(timesheets_import=True, timesheets_version=1, timesheets=[],
                      from_date='2026-11-01', to_date='2026-12-14',
                      source_table='dbo._AccumRg1', date_column='_Period', last_date='10.10.2026')
        with self.assertRaises(ValidationError) as error:
            apply_timesheets(self.diagnostic, report)
        for text in ['01.11.2026', '14.12.2026', 'dbo._AccumRg1 (_Period)', '10.10.2026', 'Старые данные сохранены']:
            self.assertIn(text, error.exception.messages[0])
        with self.assertRaisesMessage(ValidationError, 'только неактивные записи'):
            apply_timesheets(self.diagnostic, dict(report, inactive_only=True))

    @skipUnless(shutil.which('pwsh'), 'Requires PowerShell')
    def test_windows_timesheet_query_with_simulated_sql_responses(self):
        script = (Path(__file__).resolve().parents[2] / 'ops/diagnose-1c.ps1').read_text(encoding='utf-8-sig')
        functions = script[script.index('function Write-Json'):script.index('function Query(')]
        block = script[script.index('        if($TimesheetsImport){\n'):script.index('        if($EmployeesImport){\n')]
        mapping = source_mapping(self.connection)
        harness = r"""
$ErrorActionPreference='Stop'
$TimesheetsImport=$true
$TimesheetsFromDate=[DateTime]::UtcNow.AddDays(-10).ToString('yyyy-MM-dd')
$TimesheetMappingPath='mapping.json'
$reportPath='report.json'
$statusPath='status.json'
function Query($connection, $sql, $params, $timeout) {
    if($sql.Contains('_YearOffset')){return @{date_offset=2000}}
    if($sql.Contains('MAX(')){return @{last_date=[datetime]'4025-01-15'}}
    if($sql.Contains('AS found')){
        if($case -eq 'inactive'){return @{found=1}}
        return
    }
    if(!$sql.Contains('t.[_Active]=0x01')){throw 'Missing activity check'}
    $offset=$params['@dateOffset']
    if($params['@storedFrom'].Year -ne ([datetime]$TimesheetsFromDate).Year+$offset){throw 'Wrong offset'}
    if($case -eq 'standard'){
        return @{hours=8}
    }
}
foreach($case in @('standard','inactive','empty')){
    & {
""" + block + """
    }
    Copy-Item $reportPath ($case+'.json')
}
"""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'mapping.json').write_text(json.dumps(mapping), encoding='utf-8')
            (root / 'check.ps1').write_text(functions + harness, encoding='utf-8-sig')
            result = subprocess.run(['pwsh', '-NoProfile', '-File', 'check.ps1'], cwd=root,
                                    capture_output=True, timeout=30, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            def read(name):
                return json.loads((root / (name + '.json')).read_text(encoding='utf-8-sig'))
            self.assertEqual(read('standard')['date_offset'], 2000)
            self.assertEqual(read('standard')['timesheets'], [{'hours': 8}])
            self.assertEqual(read('inactive')['timesheets'], [])
            self.assertTrue(read('inactive')['inactive_only'])
            self.assertFalse(read('empty')['inactive_only'])
            self.assertEqual(read('empty')['last_date'], '15.01.2025')
