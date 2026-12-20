from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.personnel.models import CampObjectLink
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.projects.models import ConstructionObject, Section
from apps.resources.models import BrigadeGroup, Equipment, EquipmentCategory
from apps.works.models import ComplexObject, ProjectWork, ProjectWorkItem
from .camp_fuel_models import CampFuelDay
from .models import DailyFact, EmployeeActivity, EquipmentActivity, EquipmentFact, LaborFact


class SmgBranchReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from .test_dispatch import DispatcherTests
        DispatcherTests.setUpTestData.__func__(cls)
        cls.user = cls.users['DISPATCHER']

        def site(name, parent=None):
            return ConstructionObject.objects.create(
                company=cls.company, project=cls.project, name=name, parent=parent,
            )

        cls.root = site('КТП')
        cls.obj.parent, cls.obj.name = cls.root, 'КТП-1'
        cls.obj.save()
        cls.branch = site('КТП-2', cls.root)
        cls.nested = site('Участок бурения', cls.branch)
        hidden = site('Закрытый участок', cls.root)
        cls.user.assigned_objects.add(cls.root, cls.branch, cls.other)
        cls.user.production_additional_objects.add(cls.nested)

        cls.brigade.group = BrigadeGroup.objects.create(company=cls.company, name='Водители')
        cls.brigade.save(update_fields=['group'])
        cls.type.category = EquipmentCategory.objects.create(company=cls.company, name='Краны')
        cls.type.save(update_fields=['category'])

        # Identical rows outside the accessible branch must never enter its totals.
        for obj, count in [(cls.obj, 1), (cls.nested, 2), (hidden, 30), (cls.other, 40)]:
            scope = dict(company=cls.company, construction_object=obj)
            if obj == cls.obj:
                work, schedule = cls.work, cls.schedule
            else:
                section = Section.objects.create(**scope, name=cls.work.section.name)
                work = ProjectWork.objects.create(company=cls.company, section=section, name=cls.work.name, unit='m')
                schedule = DailySchedule.objects.create(
                    **scope, month=cls.schedule.month, status='APPLIED', revision=1, created_by=cls.user,
                )
                DailyScheduleEntry.objects.create(
                    schedule=schedule, kind='work', key=f'work:{work.pk}', label=work.name,
                    metadata={'id': work.pk}, rows=[{'date': str(cls.day), 'quantity': 5 * count}],
                )
            for kind, values in [
                ('labor', {'brigade_id': cls.brigade.pk, 'planned_workers': 3 * count}),
                ('equipment', {'equipment_type_id': cls.type.pk, 'planned_count': 2 * count}),
                ('fuel', {'fuel_type': 'DIESEL', 'planned_liters': 100 * count}),
            ]:
                DailyScheduleEntry.objects.create(schedule=schedule, key=kind, kind=kind, label=kind,
                                                  rows=[{'date': str(cls.day), **values}])
            DailyFact.objects.create(company=cls.company, project_work=work, date=cls.day, actual_quantity=count)
            LaborFact.objects.create(**scope, date=cls.day, brigade=cls.brigade, actual_workers=count)
            EquipmentFact.objects.create(**scope, date=cls.day, equipment_type=cls.type, actual_count=count)

    def page(self, obj, **params):
        self.client.force_login(self.user)
        page = self.client.get(reverse('production:equipment_report'), {
            'construction_object': obj.pk, 'date': str(self.day), **params,
        })
        self.assertEqual(page.status_code, 200)
        return page

    def test_parent_without_own_schedule_uses_only_accessible_branch(self):
        CampObjectLink.objects.create(company=self.company, camp=self.housing_camp, construction_object=self.nested)
        CampFuelDay.objects.create(company=self.company, camp=self.housing_camp, date=self.day,
                                   fuel_type='DIESEL', received_liters=5, actual_liters=2, actual_balance=3)
        page = self.page(self.root)
        self.assertNotContains(page, 'нет действующего СМГ')
        self.assertCountEqual([obj for obj, schedule in page.context['site_schedules'] if schedule],
                              [self.obj, self.nested])
        self.assertEqual(page.context['fuel_total']['plan'], 300)
        self.assertCountEqual([row['plan'] for row in page.context['fuel']], [100, 200])
        self.assertEqual(page.context['warehouse_total']['actual'], 2)

    def test_both_tabs_combine_same_resources_and_works_without_site_headings(self):
        for scope in ('day', 'period'):
            with self.subTest(scope=scope):
                page = self.page(self.root, scope=scope)
                self.assertEqual([s['label'] for s in page.context['work_groups']], [self.work.section.name])
                works = page.context['work_groups'][0]['works']
                self.assertEqual([w['label'] for w in works], [self.work.name])
                self.assertEqual(page.context['work_count'], 1)
                self.assertContains(page, 'data-work-total', count=1)
                self.assertEqual((works[0]['total']['plan'], works[0]['total']['actual']), (15, 3))
                for kind, group, label, plan in [
                    ('labor', self.brigade.group.name, self.brigade.name, 9),
                    ('equipment', self.type.category.name, self.type.name, 6),
                ]:
                    groups = page.context[kind + '_groups']
                    self.assertEqual([g['label'] for g in groups], [group])
                    self.assertEqual([row['label'] for row in groups[0]['rows']], [label])
                    self.assertContains(page, f'>{label}</th>', count=1)
                    for row in (groups[0]['rows'][0], groups[0]['total'], page.context[kind + '_total']):
                        self.assertEqual((row['plan'], row['actual'], row['deviation']), (plan, 3, 3 - plan))

    def test_normalized_sections_keep_complex_objects_and_separate_units_and_standalone_work(self):
        for site, count in [(self.obj, 3), (self.nested, 4)]:
            section = Section.objects.get(construction_object=site)
            if site == self.nested:
                section.name = f' {section.name.upper()} '
                section.save(update_fields=['name'])
            facility = ComplexObject.objects.create(
                company=self.company, construction_object=site, section=section, name=f'ПК-{count}',
            )
            package = ProjectWork.objects.create(
                company=self.company, section=section, code='pkg', name='Комплекс',
                complex_object=facility, kind='COMPOSITE', unit='компл',
            )
            for unit, qty in [('m', count), ('шт', count * 2)]:
                item = ProjectWorkItem.objects.create(
                    company=self.company, project_work=package, name=self.work.name, unit=unit,
                )
                DailyFact.objects.create(company=self.company, project_work=package, work_item=item,
                                         date=self.day, actual_quantity=qty)
        groups = self.page(self.root).context['work_groups']
        self.assertEqual(len(groups), 1)
        works = groups[0]['works']
        self.assertCountEqual([(w['unit'], w['total']['actual']) for w in works], [('m', 3), ('m', 7), ('шт', 14)])
        combined = next(w for w in works if w['total']['actual'] == 7)
        self.assertCountEqual([(o['label'], o['total']['actual']) for o in combined['objects']],
                              [('ПК-3', 3), ('ПК-4', 4)])

        reverse = self.page(self.root, work_layout='object', menu='plan', by_day='1')
        self.assertEqual(len(reverse.context['work_groups']), 1)
        objects = reverse.context['work_groups'][0]['works']
        self.assertCountEqual([(group['label'], group['unit'], group['total']['actual']) for group in objects],
                              [('ПК-3', 'm', 3), ('ПК-3', 'шт', 6), ('ПК-4', 'm', 4), ('ПК-4', 'шт', 8),
                               ('Без комплексного объекта', 'm', 3)])
        self.assertTrue(all(group['objects'][0]['label'] == self.work.name for group in objects))
        for field in ('day_url', 'period_url', 'export_url'):
            self.assertIn('work_layout=object', reverse.context[field])
            self.assertIn('branch=1', reverse.context[field])
        for measure in ('plan', 'actual', 'deviation', 'percent'):
            self.assertContains(reverse, f'value="{measure}" data-report-measure-toggle checked', count=1)
        response = self.client.get(reverse.context['export_url'])
        book = load_workbook(BytesIO(b''.join(response.streaming_content)))
        self.assertEqual(list(book['Работы · дни'].values)[3][:4], ('Раздел','Комплексный объект','Работа','Ед.'))
        daily = [row for row in book['Работы · дни'].values if row[1] == 'ПК-4' and row[4] == 'Факт']
        self.assertCountEqual([(row[2], row[3], row[4 + self.day.day]) for row in daily],
                              [(self.work.name, 'm', 4), (self.work.name, 'шт', 8)])
        parents = [row for row in book['Работы'].values if row[0] == 'ПК-4']
        self.assertCountEqual([(row[2], row[4]) for row in parents], [('m', 4), ('шт', 8)])

    def test_day_and_leaf_do_not_include_sibling_facts(self):
        EmployeeActivity.objects.create(company=self.company, construction_object=self.nested,
                                        date=self.day, shift=1, employee=self.employee, position=self.employee.position)
        other_day = self.day.replace(day=2 if self.day.day == 1 else 1)
        DailyFact.objects.create(company=self.company, project_work=self.work, date=other_day, actual_quantity=7)
        day = self.page(self.branch, scope='day')
        self.assertContains(day, self.employee.display_name)
        self.assertEqual([(r['plan'], r['actual']) for r in day.context['works']], [(10, 2)])
        leaf = self.page(self.obj, scope='day')
        self.assertNotContains(leaf, self.employee.display_name)
        self.assertEqual([(r['plan'], r['actual']) for r in leaf.context['works']], [(5, 1)])
        self.assertEqual(self.page(self.obj).context['works'][0]['actual'], 8)

    def test_branch_distinct_people_machines_and_parent_counts(self):
        for site, shift in [(self.obj, 1), (self.branch, 2)]:
            scope = dict(company=self.company, construction_object=site, date=self.day, shift=shift)
            EmployeeActivity.objects.create(**scope, employee=self.employee, position=self.employee.position,
                                            planning_position=self.employee.position)
            EquipmentActivity.objects.create(**scope, equipment=self.machine, state='WORKING')
        scope = dict(company=self.company, construction_object=self.root, date=self.day)
        EquipmentFact.objects.create(**scope, equipment_type=self.type, actual_count=4)
        LaborFact.objects.create(**scope, brigade=self.brigade, actual_workers=4)
        page = self.page(self.root, by_day='1')
        for kind in ('labor', 'equipment'):
            total = page.context[kind + '_total']
            self.assertEqual(total['actual'], 7)
            self.assertEqual(total['daily'][str(self.day)]['actual'], 7)
            self.assertEqual([r['actual'] for r in page.context[kind]], [7])
            self.assertEqual([g['total']['actual'] for g in page.context[kind + '_groups']], [7])
        day = self.page(self.root, scope='day')
        groups = day.context['people_details_groups']
        self.assertEqual([(g['label'], g['count']) for g in groups], [(self.brigade.group.name, 1)])
        self.assertCountEqual([person['shift'] for person in groups[0]['people']], [1, 2])
        response = self.client.get(day.context['export_url'])
        book = load_workbook(BytesIO(b''.join(response.streaming_content)))
        employees = book['Сотрудники'].iter_rows(min_row=5, values_only=True)
        self.assertCountEqual([(r[0], r[3]) for r in employees], [(self.brigade.group.name, s) for s in (1, 2)])

    def test_equipment_summary_ids_can_overlap_a_detailed_record_at_another_site(self):
        EquipmentActivity.objects.create(
            company=self.company, construction_object=self.obj, equipment=self.machine,
            date=self.day, shift=1, state='WORKING',
        )
        other = Equipment.objects.create(company=self.company, type=self.type, plate_number='456', name='Crane 456')
        # The first site's own summary is a projection. The second site's two
        # summaries include the same machine and one more of the same type.
        EquipmentFact.objects.filter(construction_object=self.nested).delete()
        for machine in (self.machine, other):
            EquipmentFact.objects.create(
                company=self.company, construction_object=self.nested, equipment_type=self.type,
                equipment=machine, equipment_number=machine.plate_number, actual_count=1, date=self.day,
            )
        report = self.page(self.root, by_day='1').context
        self.assertEqual([row['actual'] for row in report['equipment']], [2])
        self.assertEqual([group['total']['actual'] for group in report['equipment_groups']], [2])
        self.assertEqual(report['equipment_total']['actual'], 2)
        self.assertEqual(report['equipment'][0]['daily'][str(self.day)]['actual'], 2)

    def test_partial_missing_and_zero_facts_survive_merging_planned_rows(self):
        def check(actual, complete):
            report = self.page(self.root, by_day='1').context
            for kind, plan in [('labor', 9), ('equipment', 6)]:
                group = report[kind + '_groups'][0]
                self.assertEqual(len(group['rows']), 1)
                for row in (group['rows'][0], group['total'], report[kind + '_total']):
                    for values in (row, row['daily_rows'][self.day.day - 1]):
                        self.assertEqual((values['plan'], values['actual']), (plan, actual))
                        self.assertEqual(values['deviation'], actual - plan if complete else None)
                        self.assertEqual(values['percent'], 0 if complete else None)

        for model in (LaborFact, EquipmentFact):
            model.objects.filter(construction_object=self.nested).delete()
        check(1, False)
        for model in (LaborFact, EquipmentFact):
            model.objects.filter(construction_object=self.obj).delete()
        check(None, False)
        for site in (self.obj, self.nested):
            scope = dict(company=self.company, construction_object=site, date=self.day)
            LaborFact.objects.create(**scope, brigade=self.brigade, actual_workers=0)
            EquipmentFact.objects.create(**scope, equipment_type=self.type, actual_count=0)
        check(0, True)

    def test_both_menu_links_keep_origin_while_showing_the_same_report(self):
        plan = self.page(self.root, menu='plan')
        fact = self.page(self.root)
        self.assertContains(plan, 'name="menu" value="plan"')
        self.assertNotContains(fact, 'name="menu" value="plan"')
        for key in ('day_url', 'period_url'):
            self.assertIn('menu=plan', plan.context[key])
            self.assertNotIn('menu=', fact.context[key])
        self.assertEqual(plan.context['works'], fact.context['works'])
        self.assertEqual(plan.context['export_url'], fact.context['export_url'])

    def test_daily_matrix_and_export_combine_sites_and_preserve_missing_and_zero(self):
        other_day = self.day.replace(day=2 if self.day.day == 1 else 1)
        for site, count in [(self.obj, 4), (self.nested, 5)]:
            scope = dict(company=self.company, construction_object=site, date=other_day)
            LaborFact.objects.create(**scope, brigade=self.brigade, actual_workers=count)
            EquipmentFact.objects.create(**scope, equipment_type=self.type, actual_count=0)
        page = self.page(self.root, by_day='1')
        self.assertContains(page, 'production-report-days')
        response = self.client.get(page.context['export_url'])
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(b''.join(response.streaming_content)))
        for sheet in book:
            values = ' '.join(str(cell.value) for row in sheet for cell in row)
            self.assertNotIn('Закрытый участок', values)
            self.assertNotIn(self.other.name, values)
        for title, group, label, unit, plan, other_actual in [
            ('Работы', self.work.section.name, self.work.name, 'm', 15, None),
            ('Люди', self.brigade.group.name, self.brigade.name, 'чел.', 9, 9),
            ('Техника', self.type.category.name, self.type.name, 'ед.', 6, 0),
        ]:
            with self.subTest(sheet=title):
                summaries = [r for r in book[title].iter_rows(min_row=5, values_only=True) if r[0] == label]
                self.assertEqual([r[1:6] for r in summaries], [(group, unit, plan, 3, 3 - plan)])
                details = list(book[title + ' · дни'].iter_rows(min_row=5, values_only=True))
                self.assertEqual(len(details), 4)
                self.assertEqual({r[:2] for r in details}, {(group, label)})
                first = 5 if title == 'Работы' else 4
                metrics = {row[first - 1]: row for row in details}
                self.assertEqual(metrics['План'][first + self.day.day - 1], plan)
                self.assertEqual(metrics['Факт'][first + self.day.day - 1], 3)
                self.assertIsNone(metrics['План'][first + other_day.day - 1])
                self.assertEqual(metrics['Факт'][first + other_day.day - 1], other_actual)
                blocks = [b for b in page.context['day_matrix']['blocks'] if b['label'] == label]
                self.assertEqual(len(blocks), 1)
                fact = next(m for m in blocks[0]['metrics'] if m['field'] == 'actual')
                self.assertEqual(fact['cells'][self.day.day - 1]['value'], 3)
                self.assertEqual(fact['cells'][other_day.day - 1]['value'], other_actual)
