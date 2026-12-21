from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from . import test_dispatch as fixtures
from .test_planner_observer_fact import PlannerFactSetup
from .dispatch_models import EmployeeFactClaim, EmployeeWorkLink
from .models import (
    ActuationDocument, ActuationReason, DailyFact, EmployeeActivity, EquipmentActivity, EquipmentFact, FactSectionDay,
    LaborFact,
)


class PlannerInternalFactTests(PlannerFactSetup, TestCase):
    def test_internal_work_employee_and_assignment(self):
        user = self.login('PLANNER', 'OBSERVER')
        scope = dict(self.params(), session=str(uuid4()), actor_id=user.pk, company_id=self.company.pk)
        page = self.client.get(self.url, self.params())
        self.assertContains(page, 'data-readonly="0"')
        self.assertNotContains(page, 'Загрузить факт из Excel')
        search = self.client.get(reverse('production:production_employee_search'), {
            **self.params(), 'q': self.employee.last_name, 'shift': 1,
        })
        self.assertEqual(search.status_code, 200)
        self.assertIn(self.employee.pk, [row['id'] for row in search.json()['items']])
        key = f'employee:{self.employee.pk}:1'
        claim = self.post_json('work_claims', **scope, action='take_many', keys=[key])
        self.assertEqual(claim.status_code, 200, claim.content)
        rows = [
            {'kind': 'works', 'prefix': 'works-0', 'values': {
                'project_work': self.work.pk, 'actual_quantity': '5',
            }},
            {'kind': 'labor', 'prefix': 'labor-0', 'values': {
                'employee': self.employee.pk, 'shift': '1', 'work_mode': 'pending',
                'person_claim_token': scope['session'],
            }},
        ]
        saved = self.post_json('production_batch_save', **scope, batch_id=str(uuid4()), rows=rows)
        self.assertEqual(saved.status_code, 200, saved.content)
        fact = DailyFact.objects.get(project_work=self.work, date=self.day, reported_by=user)
        self.assertEqual(fact.actual_quantity, 5)
        person = EmployeeActivity.objects.get(employee=self.employee, construction_object=self.obj,
                                              date=self.day, reported_by=user)
        linked = self.post_json('production_links', **scope, protocol='queued-v1', commands=[{
            'id': str(uuid4()), 'action': 'add', 'activity': person.pk, 'fact': fact.pk,
        }])
        self.assertEqual(linked.status_code, 200, linked.content)
        self.assertTrue(linked.json()['results'][0]['ok'], linked.content)
        self.assertTrue(person.work_links.filter(work=self.work).exists())
        # A saved person must still be editable after the first batch releases the claim.
        again = self.post_json('work_claims', **scope, action='take', key=key)
        self.assertEqual(again.status_code, 200, again.content)

    def test_internal_personnel_form_and_aggregate(self):
        user = self.login('PLANNER', 'OBSERVER')
        data = fixtures.DispatcherTests.payload(self, 'writer', 'labor')
        data.update({'labor-0-employee': self.employee.pk, 'labor-0-work': self.work.pk, 'action': 'confirm'})
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        scope = {'construction_object': self.obj, 'date': self.day}
        self.assertTrue(EmployeeActivity.objects.filter(**scope, employee=self.employee, reported_by=user).exists())
        self.assertEqual(LaborFact.objects.get(**scope).actual_workers, 1)
        self.assertTrue(FactSectionDay.objects.filter(**scope, section='labor', confirmed_by=user).exists())

    def test_daily_crews_are_available_without_catalogue_editing(self):
        self.login('PLANNER', 'OBSERVER')
        scope = dict(self.params(), session=str(uuid4()))
        crew = self.post_json('production_crews', **scope, action='create', name='Монтажники', shift=1)
        self.assertEqual(crew.status_code, 200, crew.content)
        self.assertEqual(crew.json()['crews'][0]['name'], 'Монтажники')
        self.assertEqual(self.post_json('dispatcher_work_item_create', **scope).status_code, 403)

    def test_internal_machine_and_aggregate(self):
        user = self.login('OBSERVER', 'PLANNER')
        page = self.client.get(self.url, self.params('mechanization'))
        self.assertContains(page, 'Ввод доступен')
        payload = fixtures.DispatcherTests.payload(self, 'writer', 'mechanization')
        payload.update({
            'equipment-0-equipment': self.machine.pk, 'equipment-0-state': 'WORKING',
            'equipment-0-work': self.work.pk, 'equipment-0-activity': 'Дополнительная техника',
            'action': 'confirm',
        })
        self.assertEqual(self.client.post(self.url, payload).status_code, 302)
        scope = {'construction_object': self.obj, 'date': self.day}
        self.assertTrue(EquipmentActivity.objects.filter(**scope, equipment=self.machine, work=self.work).exists())
        self.assertEqual(EquipmentFact.objects.get(**scope, equipment_type=self.type).actual_count, 1)
        self.assertTrue(FactSectionDay.objects.filter(**scope, section='mechanization', confirmed_by=user).exists())

    def test_actuation_reason_proposal_requires_assignment_and_does_not_grant_approval(self):
        user = self.login('OBSERVER', 'PLANNER')
        url = reverse('production:actuation_reason_propose')
        response = self.client.post(url, dict(self.params(), name='Закрыт зимник'))
        self.assertEqual(response.status_code, 200, response.content)
        reason = ActuationReason.objects.get(pk=response.json()['reason']['id'], created_by=user)
        self.assertEqual(reason.status, 'PENDING')
        self.assertIsNotNone(reason.task_id)
        review = reverse('production:actuation_reason_review', args=[reason.pk])
        self.assertEqual(self.client.post(review, {'action': 'approve', 'revision': 0}).status_code, 403)
        denied = self.client.post(url, dict(self.params(obj=self.other), name='Закрыта переправа'))
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(ActuationReason.objects.filter(company=self.company, name='Закрыта переправа').exists())

    def test_actuation_file_requires_claim_and_rechecks_assignment(self):
        user = self.login('PLANNER', 'OBSERVER')
        scope = dict(self.params(), session=str(uuid4()))
        fact = DailyFact.objects.create(
            company=self.company, project_work=self.work, date=self.day, actual_quantity=0,
            actuation_type='DAY', actuation_reason='Сильный ветер', reported_by=user,
        )

        def upload():
            document = SimpleUploadedFile('акт.pdf', b'%PDF-test', content_type='application/pdf')
            return self.client.post(reverse('production:actuation_documents'), {
                **scope, 'facts': [fact.pk], 'batch': str(uuid4()), 'files': [document],
            })

        with TemporaryDirectory() as folder, self.settings(ACTUATION_FILES_ROOT=Path(folder)):
            self.assertEqual(upload().status_code, 400)
            self.assertFalse(ActuationDocument.objects.exists())
            claim = self.post_json('work_claims', **scope, action='take', key=f'work:{self.work.pk}')
            self.assertEqual(claim.status_code, 200, claim.content)
            response = upload()
            self.assertEqual(response.status_code, 200, response.content)
            record = ActuationDocument.objects.get(fact=fact, uploaded_by=user)
            self.assertEqual(Path(record.file.path).read_bytes(), b'%PDF-test')
            user.access_groups.get(role__code='PLANNER').assigned_objects.set([self.other])
            self.assertEqual(upload().status_code, 403)
            remove = reverse('production:actuation_document_remove', args=[record.pk])
            self.assertEqual(self.client.post(remove, scope).status_code, 403)
            record.refresh_from_db()
            self.assertIsNone(record.removed_at)
            self.assertEqual(ActuationDocument.objects.count(), 1)

    def test_unassigned_internal_remains_read_only(self):
        user = self.login('PLANNER', 'OBSERVER')
        equipment = fixtures.DispatcherTests.payload(self, 'writer', 'mechanization')
        equipment.update({'equipment-0-equipment': self.machine.pk, 'equipment-0-state': 'IDLE'})
        user.access_groups.get(role__code='PLANNER').assigned_objects.set([self.other])
        scope = dict(self.params(), session=str(uuid4()))
        self.assertContains(self.client.get(self.url, self.params()), 'Только просмотр')
        self.assertEqual(self.client.post(self.url, equipment).status_code, 403)
        for route in ('production_crews', 'production_employee_search'):
            self.assertEqual(self.client.get(reverse('production:' + route), self.params()).status_code, 403)
        for route, data in (
            ('work_claims', {'action': 'take', 'key': f'employee:{self.employee.pk}:1'}),
            ('production_batch_save', {'batch_id': str(uuid4()), 'rows': []}),
            ('production_links', {'action': 'add'}),
            ('production_crews', {'action': 'create', 'shift': 1}),
            ('production_copy_previous', {'kind': 'people'}),
        ):
            with self.subTest(route=route):
                self.assertEqual(self.post_json(route, **scope, **data).status_code, 403)
        self.assertFalse(EquipmentActivity.objects.exists())
        self.assertFalse(EmployeeFactClaim.objects.exists())
        self.assertFalse(EmployeeWorkLink.objects.exists())
