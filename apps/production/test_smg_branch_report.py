from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.personnel.models import CampObjectLink
from apps.planning.models import DailySchedule, DailyScheduleEntry
from apps.projects.models import ConstructionObject, Section
from apps.works.models import ProjectWork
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

        # Identical catalogue labels must stay distinguishable by construction object.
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
        self.assertCountEqual([(r['plan'], r['actual']) for r in page.context['works']], [(5, 1), (10, 2)])
        for key in ('work_groups', 'labor_groups', 'equipment_groups'):
            labels = [group['label'] for group in page.context[key]]
            for obj in (self.obj, self.nested):
                self.assertTrue(any(obj.name in label for label in labels), labels)
        for key, plan in [('labor_total', 9), ('equipment_total', 6)]:
            total = page.context[key]
            self.assertEqual((total['plan'], total['actual']), (plan, 3))
        self.assertEqual(page.context['fuel_total']['plan'], 300)
        self.assertEqual(page.context['warehouse_total']['actual'], 2)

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
            self.assertEqual(sum(r['actual'] or 0 for r in page.context[kind]), 8)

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

    def test_daily_matrix_and_export_keep_both_sites(self):
        page = self.page(self.root, by_day='1')
        self.assertContains(page, 'production-report-days')
        response = self.client.get(page.context['export_url'])
        self.assertEqual(response.status_code, 200)
        book = load_workbook(BytesIO(b''.join(response.streaming_content)))
        for title in ('Работы', 'Люди', 'Техника', 'Работы · дни', 'Люди · дни', 'Техника · дни'):
            values = ' '.join(str(cell.value) for row in book[title].iter_rows(min_row=5) for cell in row)
            for obj in (self.obj, self.nested):
                self.assertIn(obj.name, values)
            self.assertNotIn('Закрытый участок', values)
            self.assertNotIn(self.other.name, values)
        self.assertCountEqual([row[3:5] for row in book['Работы'].values if row[0] == self.work.name],
                              [(5, 1), (10, 2)])
