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
