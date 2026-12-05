from datetime import date

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Role, User
from . import test_workspace as fixtures
from .models import DailySchedule, WorkTask
from .workspace_services import WorkspaceService


class PlanOwnershipTests(TestCase):
    setUpTestData = classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)

    def setUp(self):
        self.admin = User.objects.create_user(
            username='ownership-admin', company=self.company,
            role=Role.objects.get(code='ADMIN'))
        self.replacement = User.objects.create_user(
            username='ownership-replacement', first_name='Новый', last_name='Планировщик',
            company=self.company, role=Role.objects.get(code='PLANNER'))
        self.replacement.assigned_objects.add(self.obj)
        self.unassigned = User.objects.create_user(
            username='ownership-unassigned', company=self.company,
            role=Role.objects.get(code='PLANNER'))
        self.workspace = WorkspaceService.create(
            self.planner, self.obj, 'Ответственный планировщик',
            fixtures.JAN, date(2026, 3, 31))
        self.version = self.workspace.baseline_version
        self.schedule = DailySchedule.objects.create(
            company=self.company, construction_object=self.obj,
            month=fixtures.JAN, revision=1, created_by=self.planner,
            planner=self.planner)

    def test_headers_show_creator_and_responsible_planner(self):
        self.client.force_login(self.admin)
        gpr = self.client.get(reverse('planning:workspace_edit', args=[self.version.pk]))
        smg = self.client.get(reverse('planning:daily_schedule_detail', args=[self.schedule.pk]))
        for response in [gpr, smg]:
            self.assertContains(response, 'Создал:')
            self.assertContains(response, 'Ответственный планировщик:')
            self.assertContains(response, str(self.planner))
            self.assertContains(response, 'Изменить планировщика')

    def test_admin_changes_planner_and_active_plan_tasks(self):
        gpr_task = WorkTask.objects.create(
            company=self.company, key=f'gpr-submit:{self.version.pk}:ownership',
            kind='SUBMISSION', title='Запустить согласование ГПР', status='OPEN',
            version=self.version, assigned_to=self.planner, created_by=self.admin)
        task = WorkTask.objects.create(
            company=self.company, key=f'smg-submit:{self.schedule.pk}:ownership',
            kind='SUBMISSION', title='Запустить согласование', status='OPEN',
            schedule=self.schedule, assigned_to=self.planner, created_by=self.admin)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(
            reverse('planning:gpr_planner_assign', args=[self.version.pk]),
            {'planner': self.replacement.pk}).status_code, 302)
        response = self.client.post(
            reverse('planning:smg_planner_assign', args=[self.schedule.pk]),
            {'planner': self.replacement.pk})
        self.assertEqual(response.status_code, 302)
        self.version.refresh_from_db();gpr_task.refresh_from_db()
        self.schedule.refresh_from_db(); task.refresh_from_db()
        self.assertEqual(self.version.planner, self.replacement)
        self.assertEqual(gpr_task.assigned_to, self.replacement)
        self.assertEqual(self.schedule.planner, self.replacement)
        self.assertEqual(task.assigned_to, self.replacement)

    def test_gpr_assignment_only_lists_planners_of_the_object(self):
        self.client.force_login(self.admin)
        url = reverse('planning:gpr_planner_assign', args=[self.version.pk])
        page = self.client.get(url)
        self.assertContains(page, self.replacement.full_name)
        self.assertNotContains(page, self.unassigned.username)
        self.assertEqual(self.client.post(url, {'planner': self.unassigned.pk}).status_code, 200)
        self.version.refresh_from_db()
        self.assertEqual(self.version.planner, self.planner)

        self.client.force_login(self.planner)
        self.assertEqual(self.client.get(url).status_code, 403)
