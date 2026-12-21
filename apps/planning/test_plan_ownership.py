from datetime import date

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import AccessGroup, Company, Role, User
from apps.projects.models import ConstructionObject
from . import test_workspace as fixtures
from .models import DailySchedule, WorkTask
from .plan_ownership import assign, default_planner, eligible_planners, eligible_planners_for, responsible_planner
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

    def test_admin_can_assign_company_wide_planner_to_gpr_and_smg(self):
        self.client.force_login(self.admin)
        for owner, route in ((self.version, 'gpr_planner_assign'), (self.schedule, 'smg_planner_assign')):
            with self.subTest(route=route):
                url = reverse('planning:' + route, args=[owner.pk])
                self.assertContains(self.client.get(url), self.unassigned.username)
                self.assertEqual(self.client.post(url, {'planner': self.unassigned.pk}).status_code, 302)
                owner.refresh_from_db()
                self.assertEqual(owner.planner, self.unassigned)
                self.assertEqual(responsible_planner(owner), self.unassigned)

    def test_group_planner_scope_and_explicit_priority_for_fallback(self):
        observer = AccessGroup.objects.create(
            name='Наблюдатели', company=self.company, role=Role.objects.get(code='OBSERVER'))
        planners = AccessGroup.objects.create(
            name='Планировщики', company=self.company, role=Role.objects.get(code='PLANNER'))
        self.unassigned.access_groups.set([observer, planners])
        self.unassigned.refresh_from_db()
        self.assertEqual(self.unassigned.role.code, 'OBSERVER')
        other = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, code='other', name='Другой объект')
        self.assertIn(self.unassigned, eligible_planners(self.version))
        self.assertEqual(default_planner(self.admin, other), self.unassigned)
        self.assertEqual(default_planner(self.admin, self.obj), self.planner)
        self.schedule.planner = None
        self.assertEqual(responsible_planner(self.schedule), self.planner)
        planners.production_additional_objects.add(self.obj)
        self.assertNotIn(self.unassigned, eligible_planners(self.version))
        self.assertNotIn(self.unassigned, eligible_planners_for(other))
        planners.assigned_objects.add(other)
        self.assertNotIn(self.unassigned, eligible_planners(self.schedule))
        self.assertIn(self.unassigned, eligible_planners_for(other))
        planners.assigned_objects.add(self.obj)
        self.assertEqual(list(eligible_planners(self.version)).count(self.unassigned), 1)

    def test_assignment_excludes_other_objects_companies_and_inactive_planners(self):
        other = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, code='other', name='Другой объект')
        self.unassigned.assigned_objects.add(other)
        foreign = User.objects.create_user(username='other-company-planner',
            company=Company.objects.create(name='Другая компания'), role=self.planner.role)
        inactive = User.objects.create_user(username='inactive-planner',
            company=self.company, role=self.planner.role, is_active=False)
        self.client.force_login(self.admin)
        url = reverse('planning:gpr_planner_assign', args=[self.version.pk])
        page = self.client.get(url)
        self.assertContains(page, self.replacement.full_name)
        for planner in (self.unassigned, foreign, inactive):
            with self.subTest(planner=planner.username):
                self.assertNotContains(page, planner.username)
                self.assertEqual(self.client.post(url, {'planner': planner.pk}).status_code, 200)
                with self.assertRaises(ValidationError):
                    assign(self.admin, self.schedule, planner)
        self.version.refresh_from_db()
        self.assertEqual(self.version.planner, self.planner)

        self.client.force_login(self.planner)
        self.assertEqual(self.client.get(url).status_code, 403)
