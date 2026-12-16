from datetime import date

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Company, Role, User, ZupTimesheetEntry
from apps.resources.models import Employee


class PersonnelTimesheetTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name='Персонал')
        self.url = reverse('personnel:timesheets')
        self.login('ADMIN')

    def login(self, code):
        user = User.objects.create_user(username=code, company=self.company, role=Role.objects.get(code=code))
        self.client.force_login(user)

    def test_calendar_search_and_totals(self):
        person = Employee.objects.create(company=self.company, employee_number='075', last_name='Иванов',
                                         first_name='Пётр', is_active=False)
        for day, code, hours in [(28, 'Я', 8), (28, 'Н', 2), (29, 'В', 0)]:
            ZupTimesheetEntry.objects.create(company=self.company, employee=person, date=date(2024, 2, day),
                source_key=code, time_code=code, hours=hours, is_present=bool(hours))
        response = self.client.get(self.url)
        self.assertContains(response, ' Табели</a>', count=1)
        self.assertContains(response, 'Иванов Пётр')
        self.assertEqual(response.context['month'], '2024-02')
        row, = response.context['rows']
        self.assertEqual(len(row['cells']), 29)
        self.assertEqual(len(row['cells'][27]), 2)
        self.assertEqual((row['worked'], row['hours']), (1, 10))
        for query in ('075', 'иванов пётр'):
            self.assertContains(self.client.get(self.url, {'q': query}), 'Иванов Пётр')
        for params in ({'q': '099'}, {'month': '2024-03'}):
            self.assertNotContains(self.client.get(self.url, params), 'Иванов Пётр')

    def test_other_company_does_not_affect_calendar(self):
        other = Company.objects.create(name='Другая')
        employee = Employee.objects.create(company=other, last_name='Петров', first_name='Иван')
        ZupTimesheetEntry.objects.create(company=other, employee=employee, date=date(2025, 1, 1), source_key='Я')
        page = self.client.get(self.url)
        self.assertContains(page, 'ещё не загружены')
        self.assertNotContains(page, 'Петров Иван')
        self.assertIsNone(page.context['latest'])

    def test_personnel_read_only_and_unrelated_role_denied(self):
        self.login('PERSONNEL_DISPATCHER')
        page = self.client.get(self.url)
        self.assertContains(page, ' Табели</a>')
        self.assertNotContains(page, reverse('accounts:one_c_jobs'))
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.login('MANAGER')
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_search_distinguishes_missing_month_from_missing_employee(self):
        person = Employee.objects.create(company=self.company, last_name='Фролова',
                                         first_name='Анна', zup_ref='1' * 32)
        ZupTimesheetEntry.objects.create(company=self.company, employee=person,
            date=date(2026, 11, 30), source_key='Я')
        page = self.client.get(self.url, {'month': '2026-12', 'q': 'фролова'})
        self.assertContains(page, 'Фролова Анна')
        self.assertContains(page, 'За месяц нет записей')
        self.assertContains(page, '30.11.2026')
        self.assertContains(page, 'month=2026-11')
        self.assertEqual(page.context['missing_count'], 1)
        self.assertNotContains(page, 'Карточка не связана')
        other = self.client.get(self.url, {'q': 'Несуществующая'})
        self.assertContains(other, 'В справочнике сотрудников совпадений нет')

    def test_missing_filter_excludes_archived_unlinked_other_companies_and_absence_marks(self):
        for index, name in enumerate(['БезЗаписей', 'ВОтпуске', 'Архивная', 'Чужая', 'БезСвязи'], 1):
            person = Employee.objects.create(
                company=Company.objects.create(name='Чужая') if index == 4 else self.company,
                last_name=name, zup_ref=str(index) * 32 if index != 5 else '', is_active=index != 3)
            if index == 2:
                ZupTimesheetEntry.objects.create(company=self.company, employee=person,
                    date=date(2026, 12, 1), source_key='ОТ', is_present=False)
        page = self.client.get(self.url, {'month': '2026-12', 'missing': '1'})
        self.assertEqual([row['person'].last_name for row in page.context['rows']], ['БезЗаписей'])
        self.assertEqual(page.context['missing_count'], 1)
        self.assertContains(self.client.get(self.url, {'q': 'БезСвязи'}), 'Карточка не связана с ЗУП')
        self.assertEqual(self.client.get(self.url, {'q': 'Чужая'}).context['page'].paginator.count, 0)

    def test_unmatched_warning_is_scoped_to_import_interval(self):
        from apps.accounts.models import OneCConnection, OneCDiagnosticRun
        connection = OneCConnection.objects.create(company=self.company, server='sql', database='zup')
        OneCDiagnosticRun.objects.create(connection=connection, server='sql', database='zup',
            status='DONE', report={'timesheets_import': True, 'from_date': '2026-11-02',
            'to_date': '2026-12-16', 'timesheets_result': {'from_date': '2026-11-02',
            'to_date': '2026-12-16', 'unmatched_employees': 7}})
        self.assertContains(self.client.get(self.url, {'month': '2026-12'}), 'портала (7)')
        self.assertNotContains(self.client.get(self.url, {'month': '2026-10'}), 'портала (7)')

    def test_search_distinguishes_unloaded_day_no_row_and_work_for_approvers(self):
        from apps.accounts.models import OneCConnection, OneCDiagnosticRun
        from apps.accounts.approval_availability import timesheet_day

        day = timesheet_day()
        person = Employee.objects.create(company=self.company, last_name='Фролова', zup_ref='3' * 32)
        params = {'q': 'Фролова'}
        self.assertContains(self.client.get(self.url, params), 'загрузка за день не подтверждена')
        connection = OneCConnection.objects.create(company=self.company, server='sql', database='zup')
        OneCDiagnosticRun.objects.create(connection=connection, server='sql', database='zup',
            status='DONE', report={'timesheets_import': True, 'from_date': day.isoformat(),
                                   'to_date': day.isoformat()})
        page = self.client.get(self.url, params)
        self.assertContains(page, '— нет записи.')
        self.assertContains(page, 'Нет связи с учётной записью портала')
        User.objects.filter(company=self.company, username='ADMIN').update(timesheet_employee=person)
        ZupTimesheetEntry.objects.create(company=self.company, employee=person, date=day,
                                         source_key='Я', is_present=True)
        page = self.client.get(self.url, params)
        self.assertContains(page, 'есть отметка о работе')
        self.assertNotContains(page, 'Нет связи с учётной записью портала')
