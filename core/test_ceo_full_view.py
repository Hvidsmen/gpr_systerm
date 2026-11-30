from types import SimpleNamespace

from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Company, Role, User
from apps.planning.models import WorkTask
from apps.planning.task_services import visible
from core.permissions import check_route, require_roles


class ChiefExecutiveFullViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='CEO company')
        cls.other_company = Company.objects.create(name='Other company')
        cls.ceo = User.objects.create_user(
            username='ceo-viewer', company=cls.company, role=Role.objects.get(code='CEO'))
        cls.admin = User.objects.create_user(
            username='company-admin', company=cls.company, role=Role.objects.get(code='ADMIN'))
        cls.other_admin = User.objects.create_user(
            username='other-admin', company=cls.other_company, role=Role.objects.get(code='ADMIN'))
        cls.company_task = WorkTask.objects.create(
            company=cls.company, key='ceo-view-company-task', kind='MANUAL', title='Company task',
            assigned_to=cls.admin, created_by=cls.admin)
        cls.other_task = WorkTask.objects.create(
            company=cls.other_company, key='ceo-view-other-task', kind='MANUAL', title='Other task',
            assigned_to=cls.other_admin, created_by=cls.other_admin)

    def setUp(self):
        self.client.force_login(self.ceo)

    def test_can_open_company_wide_read_sections(self):
        routes = (
            'accounts:user_list',
            'accounts:approval_settings',
            'personnel:recruitment_list',
            'personnel:movement_reviews',
            'personnel:base_city_list',
            'resources:employee_list',
            'planning:task_list',
        )
        for route in routes:
            with self.subTest(route=route):
                response = self.client.get(reverse(route))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'Полный просмотр')

        users = self.client.get(reverse('accounts:user_list'))
        self.assertNotContains(users, 'Добавить из AD')
        self.assertNotContains(users, 'Настроить доступ')

    def test_can_view_every_company_task_but_not_foreign_company_tasks(self):
        self.assertEqual(list(visible(self.ceo).values_list('pk', flat=True)), [self.company_task.pk])
        task_list = self.client.get(reverse('planning:task_list'))
        self.assertContains(task_list, self.company_task.title)
        self.assertNotContains(task_list, self.other_task.title)
        self.assertEqual(task_list.context['scope'], 'all')
        response = self.client.get(reverse('planning:task_detail', args=[self.company_task.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['executor'])
        self.assertFalse(response.context['author'])
        self.assertFalse(response.context['can_comment'])
        self.assertEqual(
            self.client.post(
                reverse('planning:task_detail', args=[self.company_task.pk]),
                {'action': 'comment', 'text': 'Must remain read-only'},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse('planning:task_detail', args=[self.other_task.pk])).status_code,
            404,
        )

    def test_extra_view_access_never_grants_write_access(self):
        post_routes = (
            ('accounts:user_create', {}),
            ('personnel:base_city_create', {'name': 'Томск'}),
            ('personnel:recruitment_create', {}),
        )
        for route, payload in post_routes:
            with self.subTest(route=route):
                self.assertEqual(self.client.post(reverse(route), payload).status_code, 403)

    def test_side_effect_get_routes_are_not_part_of_full_view_access(self):
        for namespace, name in (
            ('accounts', 'impersonation_start'),
            ('accounts', 'training_enter'),
        ):
            with self.subTest(route=f'{namespace}:{name}'), self.assertRaises(PermissionDenied):
                check_route(
                    self.ceo,
                    SimpleNamespace(namespace=namespace, url_name=name, kwargs={}),
                    'GET',
                )

    def test_request_method_context_is_reset_after_response(self):
        self.assertEqual(self.client.get(reverse('accounts:user_list')).status_code, 200)
        with self.assertRaises(PermissionDenied):
            require_roles(self.ceo, {'ADMIN'})

