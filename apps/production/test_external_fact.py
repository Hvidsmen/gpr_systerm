from datetime import timedelta

from django.test import TestCase
from django.urls import reverse

from apps.projects.forms import ConstructionObjectForm
from apps.resources.equipment_levels import gpr_types
from apps.resources.models import Brigade, EquipmentType
from apps.resources.position_catalog import planning_brigades, position_index
from . import test_dispatch as fixtures
from .models import LaborFact, EquipmentFact, EmployeeActivity, EquipmentActivity, FactSectionDay


class ExternalFactTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.DispatcherTests.setUpTestData.__func__(cls)
        form = ConstructionObjectForm({'name': cls.obj.name, 'is_external': 'on'}, instance=cls.obj)
        cls.obj = form.save()

    def payload(self, section='labor'):
        self.client.force_login(self.users['ADMIN'])
        params = dict(construction_object=self.obj.pk, date=str(self.day), section=section)
        response = self.client.get(self.url, params)
        self.assertContains(response, 'Внешний объект')
        return {**params, 'revision': response.context['revision'], 'form-TOTAL_FORMS': 1, 'form-INITIAL_FORMS': 0, 'action': 'confirm'}

    def test_flag_on_object_forms(self):
        self.client.force_login(self.users['ADMIN'])
        create = self.client.get(reverse('projects:object_create', args=[self.project.pk]))
        self.assertContains(create, 'name="is_external"')
        edit = self.client.get(reverse('projects:object_edit', args=[self.obj.pk]))
        self.assertTrue(edit.context['form']['is_external'].value())
        self.assertFalse(self.other.is_external)
        self.assertContains(self.client.get(reverse('projects:object_list', args=[self.project.pk])), 'Внешний')

    def test_positions(self):
        data = {**self.payload(), 'form-0-name': '  Буровой  мастер ', 'form-0-count': 5}
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        item = Brigade.objects.get(is_external=True, name='Буровой мастер')
        self.assertIn(item, planning_brigades(self.company, self.obj))
        self.assertNotIn(item, planning_brigades(self.company, self.other))
        self.assertNotIn('буровой мастер', position_index(self.company.pk))
        self.assertFalse(EmployeeActivity.objects.exists())
        self.assertEqual(LaborFact.objects.get(brigade=item).actual_workers, 5)
        from .smg_period_report import build
        report = build(self.obj, self.day, day_only=True)
        self.assertEqual(report['labor_total']['daily'][str(self.day)]['actual'], 5)
        self.assertTrue(FactSectionDay.objects.get(section='labor').confirmed_at)
        self.assertEqual(self.client.post(self.url, data).status_code, 400)
        edit = {**self.payload(), f'count_{item.pk}': 0, 'form-0-resource': self.brigade.pk, 'form-0-count': 1}
        response = self.client.post(self.url, edit)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(LaborFact.objects.get(brigade=item).actual_workers, 0)
        self.assertEqual(LaborFact.objects.get(brigade=self.brigade).actual_workers, 1)

    def test_plan_and_deviation(self):
        fixtures.DailyScheduleEntry.objects.create(
            schedule=self.schedule, kind='labor', key=f'labor:{self.brigade.pk}', label='Driver',
            rows=[{'date': str(self.day), 'brigade_id': self.brigade.pk, 'planned_workers': 3}],
        )
        data = {**self.payload(), f'count_{self.brigade.pk}': 2}
        self.assertContains(self.client.post(self.url, data), 'Укажите причину', status_code=400)
        self.assertFalse(LaborFact.objects.exists())
        data['deviation_comment'] = 'Недокомплект'
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(LaborFact.objects.get().actual_workers, 2)

    def test_equipment(self):
        data = {**self.payload('mechanization'), 'form-TOTAL_FORMS': 2, 'form-0-name': 'Буровая',
                'form-0-count': 3, 'form-1-resource': self.type.pk, 'form-1-count': 2}
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        item = EquipmentType.objects.get(is_external=True)
        self.assertIn(item, gpr_types(EquipmentType.objects.all(), self.obj))
        self.assertNotIn(item, gpr_types(EquipmentType.objects.all(), self.other))
        self.assertFalse(EquipmentActivity.objects.exists())
        self.assertEqual(EquipmentFact.objects.get(equipment_type=item).actual_count, 3)
        self.assertEqual(EquipmentFact.objects.get(equipment_type=self.type).actual_count, 2)

    def test_works(self):
        data = self.payload('works')
        response = self.client.get(self.url, data)
        self.assertNotContains(response, 'data-step="2"')
        self.assertNotContains(response, 'name="labor-TOTAL_FORMS"')
        self.assertNotContains(response, 'Бригады (необязательно)')
        self.assertContains(response, 'data-step="5"')
        self.assertContains(response, 'data-step="6"')
        for section in ('works', 'labor', 'mechanization'):
            page = self.client.get(self.url, {**data, 'section': section})
            self.assertContains(page, 'data-external-steps', count=1)
            for label in ('1. Работы', '2. Люди', '3. Техника', '4. Сводный отчёт', '5. План / факт СМГ'):
                self.assertContains(page, label)
            self.assertContains(page, 'изменения сохранятся в черновик')
            self.assertContains(page, 'data-external-next')
            self.assertContains(page, 'data-external-previous')
            for code in ('labor', 'mechanization'):
                self.assertContains(page, f'{self.url}?construction_object={self.obj.pk}&amp;date={self.day}&amp;section={code}')

    def test_resource_step_saves_draft_before_leaving(self):
        data = {**self.payload(), 'form-0-resource': self.brigade.pk, 'form-0-count': 4,
                'next_step': 'mechanization'}
        del data['action']
        url = f'{self.url}?construction_object={self.obj.pk}&date={self.day}&section='
        self.assertRedirects(self.client.post(self.url, data), url + 'mechanization')
        self.assertEqual(LaborFact.objects.get().actual_workers, 4)
        self.assertIsNone(FactSectionDay.objects.get(section='labor').confirmed_at)
        data = {**self.payload('mechanization'), 'form-0-resource': self.type.pk, 'form-0-count': 3,
                'next_step': 'summary'}
        del data['action']
        self.assertRedirects(self.client.post(self.url, data), url + 'works&entry_step=5')
        self.assertEqual(EquipmentFact.objects.get().actual_count, 3)
        self.assertIsNone(FactSectionDay.objects.get(section='mechanization').confirmed_at)
        self.assertFalse(EmployeeActivity.objects.exists())
        self.assertFalse(EquipmentActivity.objects.exists())

    def test_resource_date_switch_redirects_only_after_saving_the_open_day(self):
        target = self.day + timedelta(days=1)
        data = {**self.payload(), 'form-0-resource': self.brigade.pk, 'form-0-count': -1,
                'next_date': target.isoformat()}
        del data['action']
        rejected = self.client.post(self.url, data)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(rejected.context['day'], self.day)
        self.assertFalse(LaborFact.objects.exists())

        data['form-0-count'] = 4
        self.assertRedirects(self.client.post(self.url, data),
                             f'{self.url}?construction_object={self.obj.pk}&date={target}&section=labor')
        self.assertEqual(LaborFact.objects.values_list('date', 'actual_workers').get(), (self.day, 4))
        self.assertIsNone(FactSectionDay.objects.get(date=self.day, section='labor').confirmed_at)

    def test_bad_values_and_disallowed_steps(self):
        data = {**self.payload(), 'form-0-resource': self.brigade.pk, 'form-0-count': -1,
                'next_step': 'works', 'action': 'save'}
        response = self.client.post(self.url, data)
        self.assertContains(response, 'data-rejected', status_code=400)
        self.assertFalse(LaborFact.objects.exists())
        self.client.force_login(self.users['PERSONNEL_DISPATCHER'])
        page = self.client.get(self.url, data)
        self.assertContains(page, '1. Люди')
        self.assertNotContains(page, 'data-target-step="mechanization"')
        self.assertNotContains(page, 'data-target-step="works"')
        self.assertNotContains(page, 'data-target-step="summary"')
        self.assertRedirects(self.client.post(self.url, {**data, 'form-0-count': 1}),
                             f'{self.url}?construction_object={self.obj.pk}&date={self.day}&section=labor')

    def test_save_works(self):
        data = fixtures.DispatcherTests.payload(self, 'DISPATCHER', 'works')
        data.update({'works-0-actual_quantity': '3', 'action': 'confirm'})
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(fixtures.DailyFact.objects.get().actual_quantity, 3)

    def test_manual_name_reuse_and_permissions(self):
        data = {**self.payload(), 'form-0-name': '  мастер ', 'form-0-count': 2}
        item = Brigade.objects.create(company=self.company, name='Мастер', is_external=True)
        self.client.force_login(self.users['MECHANIZATION_DISPATCHER'])
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.client.force_login(self.users['PERSONNEL_DISPATCHER'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(LaborFact.objects.get().brigade_id, item.pk)
        self.assertEqual(Brigade.objects.filter(is_external=True).count(), 1)

    def test_rollback(self):
        other = fixtures.Company.objects.create(name='Other')
        foreign = Brigade.objects.create(company=other, name='Other')
        data = {**self.payload(), 'form-TOTAL_FORMS': 2, 'form-0-name': 'Мастер', 'form-0-count': 3,
                'form-1-resource': foreign.pk, 'form-1-count': 2}
        self.assertEqual(self.client.post(self.url, data).status_code, 400)
        self.assertFalse(Brigade.objects.filter(is_external=True).exists())
        self.assertFalse(LaborFact.objects.exists())
        self.assertEqual(FactSectionDay.objects.get(section='labor').revision, 0)
