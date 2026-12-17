from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User, Role
from apps.projects.models import Section
from apps.resources.models import Brigade, EquipmentType
from apps.works.models import ProjectWork, ComplexObject, ProjectWorkItem
from . import test_workspace as fixtures
from .models import PlanningWorkspace, WorkMonthAllocation, ResourceMonthAllocation


def sample():
    def row(title, unit=None, code=None, resource=None, january=None, second=None, february=None):
        return [code, resource, title, unit] + [None]*10 + [january, second] + [None]*29 + [february]
    rows = [row('Наименование', 'Ед. изм.', resource='Вид ресурса', january=2027),
            row(None, january='январь', february='февраль'), [None]*14 + list(range(1, 32)) + [None],
            row('Монтаж', 'м', 1, january=543, february=764),
            row('УЗА №33', 'м', second=543), row('УЗА №32', 'м', february=764),
            row('Дубль под работой', 50, resource='техника', january=50),
            row('Технические ресурсы'), row('Кран', 1, resource='техника', january=2, second=9),
            row('Людские ресурсы'), row('ИТР'), row('Мастер', 1, resource='персонал', january=1.5, second=9),
            row('ИТОГО:', january=1.5)]
    return [('ГПР', [row('Наименование', january=date(2025,1,1), february=date(2025,2,1))]),
            ('ГПР_23км без МОП', rows)]


class SuzunTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(username='suzun', company=cls.company, role=Role.objects.get(code='ADMIN'))
        cls.section = Section.objects.create(company=cls.company, construction_object=cls.obj, name='Монтажный участок')
        cls.works = []
        for index in [32, 33]:
            place = ComplexObject.objects.create(company=cls.company, construction_object=cls.obj,
                                                 section=cls.section, name=f'УЗА {index}')
            cls.works.append(ProjectWork.objects.create(company=cls.company, section=cls.section, complex_object=place,
                                                       name='Монтаж', kind='COMPOSITE', unit='м'))
        cls.crane = EquipmentType.objects.create(company=cls.company, name='Кран')
        cls.master = Brigade.objects.create(company=cls.company, name='Мастер')
        cls.url = reverse('planning:gpr_excel_import')

    def upload(self, user=None, sheets=None, resource_count=1):
        self.client.force_login(user or self.admin)
        with patch('apps.planning.gpr_excel.workbook_sheets', return_value=sheets or sample()):
            page = self.client.post(self.url, {'construction_object': self.obj.pk,
                                    'file': SimpleUploadedFile('plan.xlsx', b'example')})
        self.assertContains(page, 'Сумма по дням')
        self.assertContains(page, 'Округлено вверх')
        self.assertEqual(page.context['counts'], dict(work=2, labor=resource_count, equipment=resource_count))
        data = dict(action='apply', preview_token=page.context['token'], month_0='2027-01-01', month_1='2027-02-01')
        for line in page.context['lines']:
            data[f"map_{line['row']}"] = line['selected']
            data.update({cell['field']: cell['raw'] for cell in line['values']})
        return data

    def test_month_grid_keeps_empty_cells_and_uses_searchable_selects(self):
        data = self.upload()
        data.update(action='check', month_1='2027-03-01')
        page = self.client.post(self.url, data)
        self.assertContains(page, 'data-month-field="month_1">03.2027', count=3)
        self.assertContains(page, 'data-options-template=', count=4)
        self.assertNotContains(page, '<datalist')
        lines = {line['row']: line for line in page.context['lines']}
        self.assertEqual(lines[5]['cells'][0]['field'], 'amount_5_0')
        self.assertIsNone(lines[5]['cells'][1])
        self.assertIsNone(lines[6]['cells'][0])
        self.assertEqual(lines[6]['cells'][1]['field'], 'amount_6_1')
        self.assertNotEqual(lines[9]['catalog'], lines[12]['catalog'])

    def test_distinct_complexes_edit_sum_and_first_day_headcount(self):
        data = self.upload()
        self.assertFalse(PlanningWorkspace.objects.exists())
        self.assertEqual(Decimal(data['amount_5_0']), 543)
        data['amount_5_0'] = '542,5'
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(WorkMonthAllocation.objects.count(), 2)
        self.assertEqual(WorkMonthAllocation.objects.get(work=self.works[1]).quantity, Decimal('542.5'))
        self.assertEqual(WorkMonthAllocation.objects.get(work=self.works[0]).quantity, 764)
        self.assertEqual(ResourceMonthAllocation.objects.get(brigade=self.master).count, 2)
        self.assertEqual(ResourceMonthAllocation.objects.get(equipment_type=self.crane).count, 2)

    def test_equipment_list_and_import_only_accept_planning_types(self):
        variant = EquipmentType.objects.create(company=self.company, parent=self.crane,
                                               name='Кран КС-55713', excel_aliases=['Кран'])
        data = self.upload()
        self.assertEqual(data['map_9'], f'Кран ·  #{self.crane.pk}')
        page = self.client.post(self.url, dict(data, action='check'))
        self.assertContains(page, 'Техника для планирования')
        self.assertNotContains(page, variant.name)
        data['map_9'] = f'{variant.name} ·  #{variant.pk}'
        page = self.client.post(self.url, data)
        self.assertEqual(page.context['issues'], 1)
        self.assertNotContains(page, variant.name)
        self.assertFalse(PlanningWorkspace.objects.exists())

    def test_sum_mapped_resources_per_month_after_edits_and_skips(self):
        sheets = sample()
        rows = sheets[1][1]
        for source in (8, 11):
            extra = rows[source].copy()
            extra[2], extra[14], extra[-1] = 'Другая строка', 3, 6
            rows.insert(-1, extra)
        data = self.upload(sheets=sheets, resource_count=2)
        data.update(map_13=data['map_9'], map_14=data['map_12'], amount_12_0='5')
        overflow = self.client.post(self.url, dict(data, amount_13_0='2147483647'))
        self.assertContains(overflow, 'превышает допустимую численность')
        self.assertFalse(PlanningWorkspace.objects.exists())
        checked = self.client.post(self.url, dict(data, action='check', skip_13='on'))
        self.assertEqual(checked.context['issues'], 0)
        equipment = [r for r in checked.context['resolved'] if r['kind'] == 'equipment']
        self.assertEqual([r['quantity'] for r in equipment], ['2'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        allocations = ResourceMonthAllocation.objects.order_by('month')
        self.assertEqual(list(allocations.filter(brigade=self.master).values_list('count', flat=True)), [8, 6])
        self.assertEqual(list(allocations.filter(equipment_type=self.crane).values_list('count', flat=True)), [5, 6])

    def test_unknown_and_wrong_catalog_can_be_fixed_before_commit(self):
        self.crane.name = 'Автокран'
        self.crane.save()
        data = self.upload()
        self.assertFalse(data['map_9'])
        data['map_9'] = data['map_12']
        data['amount_5_0'] = '500'
        page = self.client.post(self.url, data)
        self.assertEqual(page.context['issues'], 1)
        self.assertFalse(PlanningWorkspace.objects.exists())
        data['map_9'] = next(s for _, labels in page.context['lists'] for s in labels if 'Автокран' in s)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(WorkMonthAllocation.objects.get(work=self.works[1]).quantity, 500)

    def test_item_inside_facility_and_planner_scope(self):
        package = self.works[1]
        package.name = 'Сети'
        package.unit = 'комплекс'
        package.save()
        item = ProjectWorkItem.objects.create(company=self.company, project_work=package, name='Монтаж', unit='м')
        data = self.upload(self.planner)
        self.assertIn('подработа', data['map_5'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        allocation = WorkMonthAllocation.objects.get(work=package)
        self.assertEqual(Decimal(allocation.item_quantities[str(item.pk)]), 543)
        self.assertFalse(ResourceMonthAllocation.objects.exists())

    def test_workspace_upload_limits_preview_and_commit_to_selected_month(self):
        from .workspace_services import WorkspaceService
        self.client.force_login(self.admin)
        version = WorkspaceService.create(self.admin, self.obj, 'Зима', date(2027, 1, 1),
                                          date(2027, 2, 28)).baseline_version
        url = reverse('planning:workspace_excel_import', args=[version.pk])
        confirm = reverse('planning:workspace_gpr_import', args=[version.pk])
        self.assertContains(self.client.get(url), 'Ресурсный ГПР · Сузун')
        with patch('apps.planning.gpr_excel.workbook_sheets', return_value=sample()):
            page = self.client.post(url, {'template': 'suzun', 'scope': 'month', 'month': '2027-02-01',
                                          'file': SimpleUploadedFile('plan.xlsx', b'example')})
        self.assertContains(page, f'action="{confirm}"')
        self.assertEqual(page.context['counts'], {'work': 1})
        self.assertContains(page, 'data-month-field="month_1">02.2027', count=1)
        self.assertContains(page, 'name="amount_6_1"', count=1)
        self.assertFalse(version.work_allocations.exists())
        data = {'preview_token': page.context['token'], 'action': 'apply', 'month_1': '2027-01-01',
                'map_6': next(iter(page.context['lines']))['selected']}
        self.assertContains(self.client.post(confirm, data), 'в пределах периода')
        self.assertFalse(version.work_allocations.exists())
        data['month_1'] = '2027-02-01'
        self.assertEqual(self.client.post(confirm, data).status_code, 302)
        self.assertEqual(version.work_allocations.get().quantity, 764)
        self.assertEqual(PlanningWorkspace.objects.count(), 1)

    def test_facility_path_and_running_metre_alias(self):
        package = self.works[1]
        package.name = 'Кабельная сеть'
        package.unit = 'комплекс'
        package.save()
        ProjectWorkItem.objects.create(company=self.company, project_work=package, name='Монтаж', unit='м.п.')
        data = self.upload()
        self.assertIn('УЗА 33 / Кабельная сеть / Монтаж · м.п.', data['map_5'])
        self.assertNotIn(self.section.name, data['map_5'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)

    def test_facility_prefers_matching_item_and_allows_package_override(self):
        package = self.works[1]
        package.unit = 'm'
        package.save()
        item = ProjectWorkItem.objects.create(company=self.company, project_work=package, name='Монтаж', unit='m')
        data = self.upload()
        self.assertIn(f'подработа #{item.pk}', data['map_5'])
        page = self.client.post(self.url, dict(data, action='check'))
        options = [o for o in page.context['directory'] if o['place'] == 'УЗА 33']
        self.assertEqual(len(options), 2)
        for option in options:
            self.assertEqual(option['unit'], 'м')
            data['map_5'] = option['label']
            checked = self.client.post(self.url, dict(data, action='check'))
            self.assertEqual(checked.context['issues'], 0)
            line = next(line for line in checked.context['lines'] if line['row'] == 5)
            self.assertEqual(line['selected'], option['label'])
        data['map_5'] = next(o['label'] for o in options if o['item'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        allocation = WorkMonthAllocation.objects.get(work=package)
        self.assertEqual(Decimal(allocation.item_quantities[str(item.pk)]), 543)

    def test_matching_item_from_different_package_requires_manual_choice(self):
        other = ProjectWork.objects.create(company=self.company, section=self.section,
            complex_object=self.works[1].complex_object, name='Сети', kind='COMPOSITE', unit='м')
        ProjectWorkItem.objects.create(company=self.company, project_work=other, name='Монтаж', unit='м')
        data = self.upload()
        self.assertEqual(data['map_5'], '')
        self.assertContains(self.client.post(self.url, data), 'Несколько вариантов')

    def test_pieces_to_sets_requires_confirmation_for_selected_item(self):
        sheets = sample()
        for row in sheets[1][1][3:6]:
            row[3] = 'шт'
        for package in self.works:
            package.unit = 'компл.'
            package.save()
        item = ProjectWorkItem.objects.create(company=self.company, project_work=self.works[1],
                                               name='Монтаж', unit='компл')
        data = self.upload(sheets=sheets)
        self.assertEqual(data['map_5'], '')
        page = self.client.post(self.url, dict(data, action='check'))
        labels = {o['item']: o['label'] for o in page.context['directory'] if o['place'] == 'УЗА 33'}
        data.update(map_5=labels[True], skip_6='on', amount_5_0='4')
        self.assertContains(self.client.post(self.url, data), 'Подтвердите объёмы в «компл»')
        data['confirm_set_5'] = labels[False]
        self.assertEqual(self.client.post(self.url, data).context['issues'], 1)
        self.assertFalse(PlanningWorkspace.objects.exists())
        data['confirm_set_5'] = labels[True]
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        allocation = WorkMonthAllocation.objects.get(work=self.works[1])
        self.assertEqual(Decimal(allocation.item_quantities[str(item.pk)]), 4)

    def test_misspelled_complex_allows_confirmed_sets_and_pieces(self):
        sheets = sample()
        for row in sheets[1][1][3:6]:
            row[3] = 'комлекс'
        for package in self.works:
            package.unit = 'шт'
            package.save()
        item = ProjectWorkItem.objects.create(company=self.company, project_work=self.works[1],
                                               name='Монтаж', unit='компл')
        data = self.upload(sheets=sheets)
        self.assertFalse(data['map_5'] or data['map_6'])
        page = self.client.post(self.url, dict(data, action='check'))
        for option in page.context['directory']:
            if option['item']:
                data['map_5'] = option['label']
            elif option['place'] == 'УЗА 32':
                data['map_6'] = option['label']
        page = self.client.post(self.url, data)
        self.assertContains(page, 'Подтвердите объёмы в «компл»')
        self.assertContains(page, 'Подтвердите объёмы в «шт»')
        self.assertFalse(PlanningWorkspace.objects.exists())
        data.update(confirm_set_5=data['map_5'], confirm_set_6=data['map_6'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        allocation = WorkMonthAllocation.objects.get(work=self.works[1])
        self.assertEqual(Decimal(allocation.item_quantities[str(item.pk)]), 543)
        self.assertEqual(WorkMonthAllocation.objects.get(work=self.works[0]).quantity, 764)

    def test_incompatible_units_visible_but_cannot_be_applied(self):
        for package in self.works:
            package.unit = 'км'
            package.save()
        data = self.upload()
        self.assertEqual(data['map_5'], '')
        page = self.client.post(self.url, data)
        self.assertContains(page, 'Нет доступных работ с единицей «м»')
        option = next(x for x in page.context['directory'] if x['place'] == 'УЗА 33')
        self.assertEqual(option['unit'], 'км')
        data['map_5'] = option['label']
        data['skip_6'] = 'on'
        self.assertEqual(self.client.post(self.url, data).context['issues'], 1)
        self.assertFalse(PlanningWorkspace.objects.exists())

    def existing_plan(self, user=None):
        from .workspace_services import WorkspaceService
        user = user or self.admin
        version = WorkspaceService.create(user, self.obj, 'Зима', date(2027, 1, 1),
                                          date(2027, 3, 31)).baseline_version
        for month in (1, 3):
            day = date(2027, month, 1)
            version.work_allocations.create(company=self.company, month=day, work=self.works[0], quantity=50)
            version.resource_allocations.create(company=self.company, month=day, kind='labor',
                                                brigade=self.master, count=10)
            version.resource_allocations.create(company=self.company, month=day, kind='equipment',
                                                equipment_type=self.crane, equipment_number='A', count=5)
        self.url = reverse('planning:workspace_gpr_import', args=[version.pk])
        return version, self.upload(user)

    def test_merge_and_replace_existing_works_and_resources(self):
        for mode in ('merge', 'replace'):
            with self.subTest(mode=mode):
                version, data = self.existing_plan()
                data.update(import_mode=mode, action='check')
                preview = self.client.post(self.url, data)
                self.assertContains(preview, 'Сверка месячного плана')
                jan = preview.context['summary'][0]
                self.assertEqual(jan['before'], dict(work=1, equipment=5, labor=10))
                self.assertEqual(jan['after'], dict(work=1 if mode == 'replace' else 2,
                                                    equipment=2 if mode == 'replace' else 7, labor=2))
                self.assertEqual(version.work_allocations.count(), 2)
                data.update(action='apply', replace_signature=preview.context['replace_signature'] or '')
                self.assertEqual(self.client.post(self.url, data).status_code, 302)
                self.assertEqual(version.work_allocations.filter(month__month=1).count(), jan['after']['work'])
                self.assertEqual(version.work_allocations.get(month__month=3).quantity, 50)
                self.assertEqual(version.resource_allocations.filter(month__month=3).count(), 2)
                self.assertEqual(version.resource_allocations.get(month__month=1, kind='labor').count, 2)
                self.assertEqual(sum(r.count for r in version.resource_allocations.filter(
                    month__month=1, kind='equipment')), jan['after']['equipment'])

    def test_replacement_requires_review_of_unchanged_data(self):
        version, data = self.existing_plan()
        data.update(import_mode='replace')
        preview = self.client.post(self.url, data)
        self.assertContains(preview, 'Сверьте итоги замены')
        data.update(replace_signature=preview.context['replace_signature'], amount_5_0='500')
        self.assertContains(self.client.post(self.url, data), 'повторная сверка')
        self.assertEqual(version.work_allocations.count(), 2)
        self.assertEqual(version.resource_allocations.count(), 4)

    def test_planner_replaces_only_works(self):
        version, data = self.existing_plan(self.planner)
        data.update(import_mode='replace', action='check')
        preview = self.client.post(self.url, data)
        data.update(action='apply', replace_signature=preview.context['replace_signature'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(version.work_allocations.get(month__month=1).quantity, 543)
        self.assertEqual(version.resource_allocations.count(), 4)
        self.assertEqual(version.resource_allocations.get(kind='labor', month__month=1).count, 10)

    def test_replace_rechecks_saved_plan_and_resets_previous_package_volume(self):
        package = self.works[1]
        package.name = 'Сети'
        package.unit = 'комплекс'
        package.save()
        item = ProjectWorkItem.objects.create(company=self.company, project_work=package, name='Монтаж', unit='м')
        version, data = self.existing_plan()
        data.update(import_mode='replace', action='check')
        preview = self.client.post(self.url, data)
        data.update(action='apply', replace_signature=preview.context['replace_signature'])
        old = version.work_allocations.create(company=self.company, month=date(2027, 1, 1), work=package, quantity=40)
        changed = self.client.post(self.url, data)
        self.assertContains(changed, 'повторная сверка')
        self.assertEqual(version.work_allocations.count(), 3)
        data.update(replace_signature=changed.context['replace_signature'])
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        old.refresh_from_db()
        self.assertEqual(Decimal(old.item_quantities[str(item.pk)]), 543)
        self.assertEqual(old.selected_item_ids, [item.pk])
