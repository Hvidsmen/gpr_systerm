from django import forms
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Company, Role, User
from apps.resources.models import Employee, Position
from .employee_widgets import RemoteEmployeeSelect
from .models import DISPATCHER_BULK_CLEANUP_REASON,Person


class EmployeeRemoteSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Remote employee search')
        cls.other = Company.objects.create(name='Other remote search')
        cls.user = User.objects.create_user(
            username='remote-search', company=cls.company,
            role=Role.objects.get(code='PERSONNEL_DISPATCHER'),
        )
        cls.position = Position.objects.create(company=cls.company, name='Машинист')
        Employee.objects.bulk_create([
            Employee(company=cls.company, last_name=f'Поиск{index:03}', first_name='Иван',
                     employee_number=f'R-{index:03}', position=cls.position)
            for index in range(105)
        ])
        cls.archived = Employee.objects.create(
            company=cls.company, last_name='Архивный', employee_number='OLD-1', is_active=False,
        )
        Employee.objects.create(company=cls.other, last_name='Чужой', employee_number='FOREIGN-1')

    def setUp(self):
        self.client.force_login(self.user)

    def test_searches_all_company_employees_in_pages_of_fifty(self):
        url = reverse('personnel:employee_search')
        first = self.client.get(url, {'q': 'Поиск', 'page': 1}).json()
        self.assertEqual(len(first['items']), 50)
        self.assertEqual(first['total'], 105)
        self.assertTrue(first['has_next'])
        exact = self.client.get(url, {'q': 'R-104'}).json()
        self.assertEqual([item['text'] for item in exact['items']], ['Поиск104 Иван · № R-104 · Машинист'])

    def test_company_scope_and_archived_switch(self):
        url = reverse('personnel:employee_search')
        self.assertEqual(self.client.get(url, {'q': 'FOREIGN-1'}).json()['items'], [])
        self.assertEqual(self.client.get(url, {'q': 'OLD-1'}).json()['items'], [])
        archived = self.client.get(url, {'q': 'OLD-1', 'active': '0'}).json()['items']
        self.assertEqual([item['id'] for item in archived], [self.archived.pk])

    def test_movement_search_uses_zup_name_and_position_and_explains_archived_employee(self):
        zup_only=Employee.objects.create(company=self.company,zup_full_name='Блинов Владимир Геннадьевич',
            zup_position_name='Слесарь по ремонту дорожно-строительной техники',zup_ref='a'*32,is_active=True)
        archived=Employee.objects.create(company=self.company,zup_full_name='Кравцов Игорь Игоревич',
            zup_position_name='Машинист',zup_ref='b'*32,is_active=False)
        url=reverse('personnel:employee_search')
        found=self.client.get(url,{'scope':'movement','kind':'ARRIVAL','q':'Блинов Слесарь'}).json()['items']
        self.assertEqual([item['id'] for item in found],[zup_only.pk]);self.assertIn('Слесарь по ремонту',found[0]['text'])
        inactive=self.client.get(url,{'scope':'movement','kind':'ARRIVAL','q':'Кравцов'}).json()['items']
        self.assertEqual([item['id'] for item in inactive],[archived.pk]);self.assertTrue(inactive[0]['disabled'])
        self.assertIn('архивный в ЗУП',inactive[0]['text'])

    def test_movement_search_filters_employees_by_selected_position(self):
        other_position=Position.objects.create(company=self.company,name='Электрогазосварщик')
        wanted=Employee.objects.create(company=self.company,last_name='Сварщиков',first_name='Иван',position=other_position)
        url=reverse('personnel:employee_search')
        result=self.client.get(url,{'scope':'movement','kind':'ARRIVAL','position':other_position.pk}).json()['items']
        self.assertEqual([item['id'] for item in result],[wanted.pk])

    def test_remote_widget_renders_selected_employee_not_full_catalogue(self):
        selected = Employee.objects.get(company=self.company, employee_number='R-104')

        class ExampleForm(forms.Form):
            employee = forms.ModelChoiceField(
                queryset=Employee.objects.filter(company=self.company),
                widget=RemoteEmployeeSelect,
            )

        html = str(ExampleForm(initial={'employee': selected.pk})['employee'])
        self.assertIn('Поиск104 Иван', html)
        self.assertNotIn('Поиск000', html)
        self.assertIn('data-remote-search-url', html)

    def test_assignment_scope_offers_removed_cards_for_explicit_restoration(self):
        bulk_employee=Employee.objects.get(company=self.company,employee_number='R-104')
        manual_employee=Employee.objects.get(company=self.company,employee_number='R-103')
        Person.objects.create(company=self.company,employee=bulk_employee,full_name=bulk_employee.display_name,
            dispatcher_removed_at=timezone.now(),dispatcher_removed_by=self.user,
            dispatcher_removal_reason=DISPATCHER_BULK_CLEANUP_REASON)
        Person.objects.create(company=self.company,employee=manual_employee,full_name=manual_employee.display_name,
            dispatcher_removed_at=timezone.now(),dispatcher_removed_by=self.user,
            dispatcher_removal_reason='Удалён вручную')
        url=reverse('personnel:employee_search')
        self.assertEqual(self.client.get(url,{'q':'R-104'}).json()['items'],[])
        available=self.client.get(url,{'q':'R-104','scope':'assignment'}).json()['items']
        self.assertEqual([item['id'] for item in available],[bulk_employee.pk])
        manual=self.client.get(url,{'q':'R-103','scope':'assignment'}).json()['items']
        self.assertEqual([item['id'] for item in manual],[manual_employee.pk])
        self.assertNotIn('восстановлен',manual[0]['text'])


    def test_arrival_search_includes_active_removed_employee_before_archived_namesake(self):
        active = Employee.objects.create(company=self.company, zup_full_name='БУКИН Владимир',
                                         employee_number='ARR-1')
        card = Person.objects.create(company=self.company, employee=active, full_name=active.display_name,
                                     dispatcher_removed_at=timezone.now(), dispatcher_removed_by=self.user,
                                     dispatcher_removal_reason=DISPATCHER_BULK_CLEANUP_REASON)
        other = Employee.objects.create(company=self.company, last_name='Чубукин', is_active=False)
        url = reverse('personnel:employee_search')
        for q in ['Букин', 'букин', 'БУКИН']:
            rows = self.client.get(url, dict(scope='movement', kind='ARRIVAL', q=q)).json()['items']
            self.assertEqual([r['id'] for r in rows], [active.pk, other.pk])
            self.assertFalse(rows[0].get('disabled'))
            self.assertIn('при фактическом заезде', rows[0]['text'])
            self.assertTrue(rows[1]['disabled'])
        self.assertEqual(self.client.get(url, dict(scope='movement', kind='ARRIVAL',
                                                   q='ARR-1')).json()['items'][0]['id'], active.pk)
        self.assertFalse(self.client.get(url, dict(scope='movement', kind='TRANSFER', q='Букин')).json()['items'])
        card.refresh_from_db()
        self.assertIsNotNone(card.dispatcher_removed_at)
