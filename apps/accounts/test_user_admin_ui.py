from datetime import datetime

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from .test_user_filters import UserFilterTests
from .forms import CompanyUserAccessForm, CompanyUserCreateForm
from .models import User, Role
from apps.projects.models import Project, ConstructionObject
from apps.resources.models import Employee


class UserAdminUITests(TestCase):
    setUp = UserFilterTests.setUp

    def test_authenticated_request_records_recent_activity(self):
        self.admin.last_seen_at = None
        self.admin.save(update_fields=['last_seen_at'])
        before = timezone.now()
        self.client.get(self.url)
        self.admin.refresh_from_db()
        self.assertIsNotNone(self.admin.last_seen_at)
        self.assertGreaterEqual(self.admin.last_seen_at, before)

    def test_user_list_shows_last_login_in_table_and_groups(self):
        self.user.last_login = timezone.make_aware(
            datetime(2026, 11, 19, 7, 45),
            timezone.get_current_timezone(),
        )
        self.user.save(update_fields=['last_login'])
        User.objects.create_user(
            username='never-logged-in',
            company=self.company,
            role=self.role,
        )

        for params in ({}, {'view': 'tree'}):
            with self.subTest(params=params):
                page = self.client.get(self.url, params)
                self.assertContains(page, 'Последний вход')
                self.assertContains(page, '19.11.2026 07:45')
                self.assertContains(page, 'Не входил')

    def test_ad_is_primary_and_local_form_shows_access_preview(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'Пользователи и доступ')
        self.assertContains(page, 'Добавить из AD')
        self.assertContains(page, 'Настроить доступ')
        page = self.client.get(reverse('accounts:user_create'))
        self.assertContains(page,'Доступ после сохранения')
        self.assertContains(page,'access-group-options')
        self.assertContains(page,'Новый локальный пользователь')
        page = self.client.get(reverse('accounts:user_access',args=[self.user.pk]))
        self.assertTrue(page.context['form'].fields['role'].disabled)
        self.assertTrue(page.context['form'].fields['assigned_objects'].disabled)

    def test_timesheet_employee_choices_are_limited_to_user_company(self):
        own = Employee.objects.create(company=self.company, first_name='Свой', last_name='Сотрудник')
        other_company = type(self.company).objects.create(name='Другая компания')
        foreign = Employee.objects.create(company=other_company, first_name='Чужой', last_name='Сотрудник')
        page = self.client.get(reverse('accounts:user_access', args=[self.user.pk]))
        choices = page.context['form'].fields['timesheet_employee'].queryset
        self.assertIn(own, choices)
        self.assertNotIn(foreign, choices)

    def test_group_overrides_forged_rights_and_invalid_submission_preserves_input(self):
        obj = ConstructionObject.objects.create(company=self.company, project=Project.objects.create(company=self.company,name='P'),name='Один объект')
        self.group.assigned_objects.add(obj)
        payload={'username':'new-group-local','first_name':'Анна','last_name':'Иванова','email':'bad-email','access_group':self.group.pk,'role':Role.objects.get(code='ADMIN').pk,'is_active':'on','password1':'Useful-password-123!','password2':'Useful-password-123!'}
        page=self.client.post(reverse('accounts:user_create'),payload)
        self.assertEqual(page.status_code,200)
        self.assertContains(page,'Анна')
        self.assertEqual(page.context['form']['access_groups'].value(),[str(self.group.pk)])
        self.assertFalse(User.objects.filter(username='new-group-local').exists())
        payload['email']='anna@example.org'
        self.assertEqual(self.client.post(reverse('accounts:user_create'),payload).status_code,302)
        user=User.objects.get(username='new-group-local')
        self.assertEqual(user.role,self.role)
        self.assertEqual(list(user.assigned_objects.all()),[obj])
        self.assertTrue(user.check_password(payload['password1']))
