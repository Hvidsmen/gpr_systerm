from datetime import timedelta
from uuid import uuid4

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import AccessGroup, Role, User
from core.fact_edit_window import FACT_EDIT_LAG_DAYS
from core.models import OpenFactPeriod
from core.permissions import role_codes

from . import test_dispatch as fixtures
from .dispatch_models import ProductionEditLock, WorkFactClaim
from .models import DailyFact, EquipmentFact, FactSectionDay, LaborFact


class PlannerFactSetup:
    @classmethod
    def setUpTestData(cls):
        fixtures.DispatcherTests.setUpTestData.__func__(cls)

    def login(self, *codes):
        # AccessGroup primary role follows creation order, including for AD users.
        username = '-'.join(codes)
        groups = []
        for code in codes:
            group = AccessGroup.objects.create(
                name=f'{username}-{code}', company=self.company, role=Role.objects.get(code=code),
            )
            if code == 'PLANNER' or len(codes) == 1:
                group.assigned_objects.add(self.obj)
            groups.append(group)
        user = User.objects.create_user(username=username, company=self.company)
        user.access_groups.set(groups)
        user.refresh_from_db()
        self.assertEqual(user.role.code, codes[0])
        self.assertEqual(role_codes(user), set(codes))
        self.users['writer'] = user
        self.client.force_login(user)
        return user

    def params(self, section='works', *, obj=None, day=None):
        return {'construction_object': (obj or self.obj).pk, 'date': str(day or self.day), 'section': section}

    def post_json(self, route, **data):
        return self.client.post(reverse('production:' + route), data, content_type='application/json')


class PlannerObserverFactTests(PlannerFactSetup, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.obj.is_external = True
        cls.obj.save(update_fields=['is_external'])

    def resource_payload(self, section='labor', *, page=None, **scope):
        params = self.params(section, **scope)
        if page is None:
            page = self.client.get(self.url, params)
        self.assertEqual(page.status_code, 200)
        resource = self.brigade if section == 'labor' else self.type
        return {
            **params, 'revision': page.context['revision'], 'action': 'confirm',
            'form-TOTAL_FORMS': 1, 'form-INITIAL_FORMS': 0, 'form-0-resource': resource.pk,
            'form-0-count': 5 if section == 'labor' else 2,
        }

    def check_external_entry(self, *codes):
        writer = self.login(*codes)
        for section in ('works', 'labor', 'mechanization'):
            page = self.client.get(self.url, self.params(section))
            self.assertContains(page, 'Ввод доступен')
            self.assertContains(page, 'Загрузить факт из Excel')
            if section == 'works':
                self.assertContains(page, 'data-readonly="0"')
                data = fixtures.DispatcherTests.payload(self, 'writer', section)
                data.update({'works-0-actual_quantity': '3', 'action': 'confirm'})
            else:
                self.assertContains(page, 'Сохранить и подтвердить')
                data = self.resource_payload(section, page=page)
            self.assertEqual(self.client.post(self.url, data).status_code, 302, section)
        scope = {'construction_object': self.obj, 'date': self.day}
        work = DailyFact.objects.get(project_work=self.work, date=self.day, reported_by=writer)
        self.assertEqual(work.actual_quantity, 3)
        self.assertEqual(LaborFact.objects.get(**scope, brigade=self.brigade).actual_workers, 5)
        self.assertEqual(EquipmentFact.objects.get(**scope, equipment_type=self.type).actual_count, 2)
        confirmed = FactSectionDay.objects.filter(**scope, confirmed_by=writer, confirmed_at__isnull=False)
        self.assertCountEqual(confirmed.values_list('section', flat=True), ['works', 'labor', 'mechanization'])

    def test_planner_with_observer_can_enter_external_facts(self):
        self.check_external_entry('PLANNER', 'OBSERVER')

    def test_observer_with_planner_can_enter_external_facts(self):
        self.check_external_entry('OBSERVER', 'PLANNER')

    def test_edit_lock_claim_and_save_while_acting_as_planner(self):
        writer = self.login('PLANNER', 'OBSERVER')
        self.obj.parent = self.other
        self.obj.save(update_fields=['parent'])
        writer.access_groups.get(role__code='PLANNER').assigned_objects.clear()
        self.client.force_login(self.users['ADMIN'])
        self.assertEqual(self.client.post(reverse('accounts:impersonation_start', args=[writer.pk])).status_code, 302)
        page = self.client.get(self.url, self.params())
        self.assertContains(page, 'Ввод доступен')
        self.assertContains(page, 'Загрузить факт из Excel')
        self.assertContains(page, 'data-readonly="0"')
        self.assertContains(self.client.get(self.url, self.params(obj=self.other)), 'Ввод доступен')
        scope = dict(self.params(), session=str(uuid4()), actor_id=writer.pk, company_id=self.company.pk)
        poll = self.post_json('production_live', **scope)
        self.assertEqual(poll.status_code, 200)
        self.assertTrue(poll.json()['edit_lock']['mine'])
        claim = self.post_json('work_claims', **scope, key=f'work:{self.work.pk}', action='take')
        self.assertEqual(claim.status_code, 200)
        row = {'kind': 'works', 'prefix': 'works-0', 'values': {
            'project_work': self.work.pk, 'work_claim_token': scope['session'], 'actual_quantity': '8',
        }}
        saved = self.post_json('production_batch_save', **scope, rows=[row], batch_id=str(uuid4()))
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(DailyFact.objects.get(reported_by=writer, project_work=self.work).actual_quantity, 8)

    def test_live_endpoints_recheck_assignment_and_do_not_grant_personnel_editing(self):
        writer = self.login('PLANNER', 'OBSERVER')
        scope = dict(self.params(), session=str(uuid4()))
        employee = f'employee:{self.employee.pk}:1'
        for action in ({'action': 'take', 'key': employee}, {'action': 'take_many', 'keys': [employee]}):
            self.assertEqual(self.post_json('work_claims', **scope, **action).status_code, 403)
        self.assertEqual(self.post_json('production_links', **scope).status_code, 403)
        self.assertEqual(self.post_json('production_batch_save', **scope, rows=[{'kind': 'labor'}]).status_code, 400)
        self.assertContains(self.client.get(self.url, self.params()), 'Ввод доступен')
        writer.access_groups.get(role__code='PLANNER').assigned_objects.set([self.other])
        for route in ('production_live', 'work_claims', 'production_batch_save'):
            with self.subTest(route=route):
                result = self.post_json(route, **scope, key=f'work:{self.work.pk}', action='take', rows=[])
                self.assertEqual(result.status_code, 403)
        self.assertFalse(ProductionEditLock.objects.exists())
        self.assertFalse(WorkFactClaim.objects.exists())
        self.assertFalse(DailyFact.objects.exists())

    def test_single_role_can_only_read_even_when_assigned(self):
        for code in ('PLANNER', 'OBSERVER'):
            with self.subTest(code=code):
                self.login(code)
                page = self.client.get(self.url, self.params())
                self.assertContains(page, 'Только просмотр')
                self.assertNotContains(page, 'Загрузить факт из Excel')
                self.assertEqual(self.client.post(self.url, self.resource_payload()).status_code, 403)
        self.assertFalse(LaborFact.objects.exists())

    def test_unassigned_external_object_is_read_only_even_if_visible_to_observer(self):
        self.other.is_external = True
        self.other.save(update_fields=['is_external'])
        self.login('PLANNER', 'OBSERVER')
        page = self.client.get(self.url, self.params(obj=self.other))
        self.assertContains(page, 'Только просмотр')
        self.assertContains(page, 'попросите администратора назначить Вам этот объект')
        self.assertNotContains(page, 'Ввод и повторные исправления доступны')
        self.assertEqual(self.client.post(self.url, self.resource_payload(obj=self.other)).status_code, 403)
        self.assertFalse(LaborFact.objects.exists())

    def test_empty_lists_cover_company_and_extra_assignment_narrows_fact_scope(self):
        user = self.login('OBSERVER', 'PLANNER')
        group = user.access_groups.get(role__code='PLANNER')
        group.assigned_objects.clear()
        self.assertContains(self.client.get(self.url, self.params()), 'Ввод доступен')
        self.assertContains(self.client.get(self.url, self.params(obj=self.other)), 'Ввод доступен')
        data = self.resource_payload()
        group.production_additional_objects.add(self.other)
        self.assertContains(self.client.get(self.url, self.params()), 'Только просмотр')
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.assertContains(self.client.get(self.url, self.params(obj=self.other)), 'Ввод доступен')
        group.production_additional_objects.clear()
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(LaborFact.objects.get(construction_object=self.obj).actual_workers, 5)

    def test_additional_internal_assignment_is_editable(self):
        self.obj.is_external = False
        self.obj.save(update_fields=['is_external'])
        writer = self.login('OBSERVER', 'PLANNER')
        group = writer.access_groups.get(role__code='PLANNER')
        group.assigned_objects.remove(self.obj)
        group.production_additional_objects.add(self.obj)
        page = self.client.get(self.url, self.params())
        self.assertContains(page, 'Ввод доступен')
        self.assertNotContains(page, 'Загрузить факт из Excel')
        for section in ('works', 'labor', 'mechanization'):
            self.assertContains(page, f'?construction_object={self.obj.pk}&amp;date={self.day}&amp;section={section}')
        data = fixtures.DispatcherTests.payload(self, 'writer', 'works')
        data['works-0-actual_quantity'] = '3'
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(DailyFact.objects.get(project_work=self.work, reported_by=writer).actual_quantity, 3)

    def test_edit_window_and_reopening(self):
        self.login('PLANNER', 'OBSERVER')
        today = timezone.localdate()
        for day in (today, today - timedelta(days=FACT_EDIT_LAG_DAYS)):
            self.assertContains(self.client.get(self.url, self.params(day=day)), 'Ввод доступен')
        closed = today - timedelta(days=FACT_EDIT_LAG_DAYS + 1)
        for day in (closed, today + timedelta(days=1)):
            self.assertContains(self.client.get(self.url, self.params(day=day)), 'Только просмотр')
            self.assertEqual(self.client.post(self.url, self.resource_payload(day=day)).status_code, 403)
        self.assertFalse(LaborFact.objects.exists())
        OpenFactPeriod.objects.create(company=self.company, date_from=closed, date_to=closed)
        self.assertContains(self.client.get(self.url, self.params(day=closed)), 'Ввод доступен')
        self.assertEqual(self.client.post(self.url, self.resource_payload(day=closed)).status_code, 302)
        self.assertEqual(LaborFact.objects.get(date=closed).actual_workers, 5)
