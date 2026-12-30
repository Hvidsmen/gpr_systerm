from datetime import timedelta
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import (ApprovalAssignment, ApprovalNotice, ApprovalRouteAssignee,
                                  ApprovalRouteInstance, Company, Role, User)
from apps.planning.models import WorkTask
from apps.projects.models import ConstructionObject, Project
from apps.resources.models import Employee, Position
from . import departure_workflow as workflow, housing, recruitment
from .models import BaseCity, Camp, CampObjectLink, CampStay, MovementReviewRequest, Person, TalentPoolCandidate


class MovementSubmissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Учебная перевахта')
        cls.admin = User.objects.create_user(username='tester', company=cls.company, role=Role.objects.get(code='ADMIN'))
        cls.manager = User.objects.create_user(username='approver', company=cls.company, role=Role.objects.get(code='MANAGER'))
        cls.day = timezone.localdate()
        cls.city = BaseCity.objects.create(company=cls.company, name='Красноярск')
        cls.position = Position.objects.create(company=cls.company, name='Инженер')
        cls.camp = Camp.objects.create(company=cls.company, name='ВЖГ КТП-1')
        project = Project.objects.create(company=cls.company, name='СМР')
        cls.obj = ConstructionObject.objects.create(company=cls.company, project=project, name='КТП-1 Нефтепровод')
        CampObjectLink.objects.create(company=cls.company, camp=cls.camp, construction_object=cls.obj)
        for code in ('MANAGER', 'PEREVAKHTA_SPECIALIST', 'AHO'):
            ApprovalAssignment.objects.create(company=cls.company, process='MOVEMENT', stage_code=code,
                user=cls.manager if code == 'MANAGER' else cls.admin, changed_by=cls.admin)

    def setUp(self):
        self.client.force_login(self.admin)

    def draft(self, name='Кандидат', batch=None):
        person = Person.objects.create(company=self.company, full_name=name)
        return MovementReviewRequest.objects.create(company=self.company, person=person,
            requested_by=self.admin, source='DISPATCHER', status='OPEN', kind='ARRIVAL',
            movement_date=self.day, to_camp=self.camp, approval_batch=batch)

    def confirm(self, row, **values):
        payload = dict(review_action='confirm', planning_position_name='Инженер', position_name='Инженер',
            employment_kind='NEW', base_city_choice=self.city.pk, phone='123', movement_date=str(self.day),
            planned_hub_departure_date=str(self.day), hub_transport='SHIFT_BUS',
            construction_object=self.obj.pk, camp=self.camp.pk)
        return self.client.post(reverse('personnel:movement_review_accept', args=[row.pk]), {**payload, **values})

    def assert_package(self, rows):
        task = WorkTask.objects.get(company=self.company, key__startswith='personnel-movement-')
        self.assertEqual(task.key, workflow.approval_task_key(rows[0]))
        self.assertIn('АХО', task.description)
        self.assertNotIn('Фельдшер', task.description)
        self.assertEqual(set(workflow.task_route_rows(task)), set(rows))
        instances = ApprovalRouteInstance.objects.filter(company=self.company, process='MOVEMENT')
        self.assertCountEqual(instances.values_list('document_id', 'round'), [(str(r.pk), 1) for r in rows])
        self.assertEqual(ApprovalRouteAssignee.objects.filter(stage__code='MANAGER', task_id=task.pk).count(), len(rows))
        self.assertEqual(ApprovalNotice.objects.filter(task_id=task.pk, intended_user=self.manager).count(), 1)
        for row in rows:
            row.refresh_from_db()
            self.assertIn(row.person.display_name, task.description)
            self.assertEqual(row.status, 'PENDING_APPROVAL')
            self.assertEqual(workflow.active_route_roles(row), {'MANAGER'})
            self.assertEqual(row.approval_route['_meta']['instance_id'], instances.get(document_id=str(row.pk)).pk)
        return task

    def test_pool_batch_submit_then_decide_one_and_reopen(self):
        ids = [TalentPoolCandidate.objects.create(company=self.company, full_name=name, stage='TRANSFERRED',
            position=self.position, construction_object=self.obj, camp=self.camp, created_by=self.admin).pk
            for name in ('Богдан', 'Виктор')]
        batch, rows = recruitment.bulk_prepare_pool_arrivals(self.admin, ids)
        url = reverse('personnel:recruitment_arrival_bulk_edit', args=[batch])
        data = {'construction_object':self.obj.pk, 'camp':self.camp.pk}
        for idx, row in enumerate(rows):
            fields = dict(planning_position_name='Инженер', position_name='Инженер', base_city='Красноярск',
                phone=f'7999000000{idx}', movement_date=str(self.day+timedelta(days=idx)),
                planned_hub_departure_date=str(self.day+timedelta(days=1)))
            data.update({f'row-{row.pk}-{key}':value for key,value in fields.items()})
        self.assertEqual(self.client.post(url, dict(data, action='save')).status_code, 302)
        self.assertFalse(ApprovalRouteInstance.objects.exists())
        self.assertEqual(self.client.post(url, dict(data, action='submit')).status_code, 302)
        task = self.assert_package(rows)
        self.assertEqual(rows[1].movement_date, self.day+timedelta(days=1))
        self.assertEqual(workflow.decide_many(self.manager, task, [rows[0].pk], True), 1)
        self.assertEqual(workflow.create_approval(rows[1]), task)
        rows[0].refresh_from_db()
        rows[1].refresh_from_db()
        self.assertEqual(workflow.active_route_roles(rows[0]), {'PEREVAKHTA_SPECIALIST'})
        self.assertEqual(workflow.active_route_roles(rows[1]), {'MANAGER'})
        self.assertEqual(ApprovalRouteInstance.objects.count(), 2)
        self.assertEqual(workflow.decide_many(self.manager, task, [rows[1].pk], True), 1)

    def employees(self, count):
        return [Employee.objects.create(company=self.company, last_name='Пробный', first_name=f'Тест {i}',
                employee_number=f'test-{i}', phone='123', position=self.position) for i in range(count)]

    def send_arrivals(self, employees):
        return self.client.post(reverse('personnel:movements'), {
            'workflow_action':'move', 'kind':'ARRIVAL', 'camp':self.camp.pk, 'date':str(self.day),
            'employees':[employee.pk for employee in employees], 'snapshot':housing.movement_snapshot(self.admin)})

    def test_dispatcher_groups_all_valid_rows(self):
        employees = self.employees(3)
        response = self.send_arrivals(employees)
        self.assertRedirects(response, reverse('personnel:my_movement_requests'), fetch_redirect_response=False)
        rows = list(MovementReviewRequest.objects.order_by('pk'))
        self.assertCountEqual([row.person.employee for row in rows], employees)
        self.assert_package(rows)

    def test_dispatcher_keeps_valid_rows_around_ineligible_employee(self):
        employees = self.employees(3)
        present = housing.person_for(employees[1])
        CampStay.objects.create(person=present, company=self.company, camp=self.camp,
            arrived_on=self.day, recorded_by=self.admin)
        response = self.send_arrivals(employees)
        self.assertContains(response, 'уже находится')
        rows = list(MovementReviewRequest.objects.order_by('pk'))
        self.assertCountEqual([row.person.employee for row in rows], [employees[0], employees[2]])
        self.assert_package(rows)

    def test_last_draft_starts_one_task_for_both_people(self):
        batch = uuid4()
        first, second = self.draft('Первый', batch), self.draft('Второй', batch)
        self.assertEqual(self.confirm(first).status_code, 302)
        self.assertFalse(WorkTask.objects.exists())
        self.assertFalse(ApprovalRouteInstance.objects.exists())
        self.assertEqual(self.confirm(second).status_code, 302)
        self.assert_package([first, second])

    def test_cancelling_last_draft_does_not_strand_confirmed_sibling(self):
        batch = uuid4()
        first, second = self.draft('Первый', batch), self.draft('Второй', batch)
        self.assertEqual(self.confirm(first).status_code, 302)
        workflow.cancel_request(self.admin, second, 'Отмена второго заезда')
        task = WorkTask.objects.get(key=workflow.approval_task_key(first))
        self.assertIn(first.person.display_name, task.description)
        self.assertNotIn(second.person.display_name, task.description)
        self.assertEqual(ApprovalRouteInstance.objects.get().document_id, str(first.pk))
        second.refresh_from_db()
        self.assertEqual(second.status, 'CANCELLED')

    def test_missing_approver_keeps_draft_then_selection_and_repeat_are_safe(self):
        ApprovalAssignment.objects.create(company=self.company, process='MOVEMENT', stage_code='MANAGER',
            user=self.admin, changed_by=self.admin)
        row = self.draft()
        response = self.confirm(row)
        self.assertContains(response, 'выберите согласующих')
        self.assertContains(response, 'name="approval_MANAGER"')
        row.refresh_from_db()
        self.assertEqual(row.status, 'OPEN')
        self.assertIsNone(row.reviewed_at)
        self.assertFalse(row.workflow_events.exists())
        self.assertFalse(ApprovalRouteInstance.objects.exists())
        self.assertFalse(WorkTask.objects.exists())
        self.assertEqual(self.confirm(row, approval_MANAGER=self.manager.pk).status_code, 302)
        self.assert_package([row])
        self.assertEqual(self.confirm(row, phone='999').status_code, 302)
        self.assert_package([row])
        self.assertEqual(row.phone, '123')
        self.assertEqual(row.workflow_events.count(), 1)

    def test_orphaned_pending_request_cannot_be_accepted_by_stale_form(self):
        row = self.draft()
        MovementReviewRequest.objects.filter(pk=row.pk).update(status='PENDING_APPROVAL')
        self.assertEqual(self.confirm(row).status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.status, 'PENDING_APPROVAL')
        self.assertIsNone(row.reviewed_at)
        self.assertFalse(row.workflow_events.exists())

    def test_out_of_scope_pool_keeps_draft_until_correct_assignment(self):
        elsewhere = Camp.objects.create(company=self.company, name='Другой участок')
        manager = ApprovalAssignment.objects.filter(company=self.company, process='MOVEMENT', stage_code='MANAGER')
        manager.update(camp=elsewhere)
        row = self.draft()
        response = self.confirm(row, approval_MANAGER=self.manager.pk)
        self.assertContains(response, 'Нет доступных согласующих для выбранного объекта')
        row.refresh_from_db()
        self.assertEqual(row.status, 'OPEN')
        self.assertFalse(ApprovalRouteInstance.objects.exists())
        self.assertFalse(WorkTask.objects.exists())
        manager.update(camp=self.camp)
        self.assertEqual(self.confirm(row).status_code, 302)
        self.assert_package([row])

    def test_custom_route_without_pools_does_not_fall_back_to_roles(self):
        from apps.accounts.approval_routes import ensure_template
        ApprovalAssignment.objects.filter(company=self.company, process='MOVEMENT').delete()
        template = ensure_template(self.company, 'MOVEMENT', self.admin)
        template.stages.filter(code='MANAGER').update(camp=self.camp)
        row = self.draft()
        self.assertContains(self.confirm(row), 'Нет доступных этапов согласования')
        row.refresh_from_db()
        self.assertEqual(row.status, 'OPEN')
        self.assertFalse(ApprovalRouteInstance.objects.exists())
        self.assertFalse(WorkTask.objects.exists())
