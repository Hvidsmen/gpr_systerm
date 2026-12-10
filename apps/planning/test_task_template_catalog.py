from django.test import TestCase
from django.urls import reverse

from apps.accounts.approval_assignments import add
from apps.accounts.approval_routes import ensure_template
from apps.accounts.models import Company, Role, User


class TaskTemplateCatalogueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Шаблоны заданий')
        cls.admin = User.objects.create_user(username='template-admin', company=cls.company,
            role=Role.objects.get(code='ADMIN'))
        cls.manager = User.objects.create_user(username='template-manager', company=cls.company,
            first_name='Мария', last_name='Руководитель', role=Role.objects.get(code='MANAGER'))
        ensure_template(cls.company, 'MOVEMENT', cls.admin)
        assignment = add(company=cls.company, process='MOVEMENT', stage_code='MANAGER',
            user=cls.manager, actor=cls.admin)
        assignment.is_default = True
        assignment.save(update_fields=['is_default', 'updated_at'])

    def setUp(self):
        self.client.force_login(self.admin)

    def test_catalogue_shows_system_rules_and_real_approval_pool(self):
        response = self.client.get(reverse('planning:task_template_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Системные задания')
        self.assertContains(response, 'Внесение факта за день')
        self.assertContains(response, 'Задания согласований')
        self.assertContains(response, 'Руководитель проекта или начальник участка')
        self.assertContains(response, self.manager.full_name)
        self.assertContains(response, 'по умолчанию')

    def test_catalogue_is_available_from_approval_center(self):
        response = self.client.get(reverse('accounts:approval_center'), {'tab': 'tasks'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Шаблоны заданий')
        self.assertContains(response, 'Проверка сметчиком')
