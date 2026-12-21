from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
import json
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook
from apps.production.models import DailyFact, LaborFact
from apps.projects.models import ConstructionObject, Section
from apps.works.models import ProjectWork
from . import test_decomposition as fixtures
from .models import DailySchedule,DailyScheduleEntry,ObjectWorkPlan,ObjectWorkPlanRow,GlobalPlanVersion
from .pivot_engine import DEFAULT

class PivotSourceTests(TestCase):
    setUpTestData=classmethod(fixtures.DecompositionTests.setUpTestData.__func__)
    setUp=fixtures.DecompositionTests.setUp
    def params(self,kind,version):
        return {'plan_type':kind,'plan_version':version.pk,'start':'2026-01-01','end':'2026-01-31'}
    def page(self,params):
        response=self.client.get(reverse('planning:pivot_report_list'),params);self.assertEqual(response.status_code,200);self.assertFalse(response.context['form'].errors,response.context['form'].errors);return response
    def totals(self,response,metric):
        return sum((r['values'][-1] or 0) for r in response.context['grid']['rows'] if r['kind']=='grand' and r['measure']==metric)
    def smg(self,quantity):
        schedule=DailySchedule.objects.create(company=self.company,construction_object=self.obj,month=date(2026,1,1),revision=1,status='APPLIED',created_by=self.planner)
        DailyScheduleEntry.objects.create(schedule=schedule,key='work:'+str(self.simple.pk),kind='work',label=self.simple.name,metadata=next(spec for spec in self.snapshot['works'] if spec['id']==self.simple.pk),rows=[{'date':'2026-01-05','item_id':None,'quantity':str(quantity)}])
        return schedule

    def site_with_fact(self, name, quantity):
        site = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, code=name, name=name,
        )
        self.planner.assigned_objects.add(site)
        section = Section.objects.create(company=self.company, construction_object=site, code=name, name=name)
        work = ProjectWork.objects.create(
            company=self.company, section=section, code=name, name=f'Работа {name}', unit='шт', unit_price=10,
        )
        DailyFact.objects.create(
            company=self.company, project_work=work, date=date(2026, 1, 6),
            actual_quantity=quantity, reported_by=self.planner,
        )
        return site

    def test_automatic_smg_limits_report_choices_and_excel_to_applied_schedules_in_period(self):
        current = self.smg(777)
        DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=date(2026, 1, 5),
            actual_quantity=23, reported_by=self.planner,
        )
        self.site_with_fact('Без плана', 137)
        draft = self.site_with_fact('Черновик', 242)
        february = self.site_with_fact('Февраль', 333)
        for site, month, status in [(draft, 1, 'DRAFT'), (february, 2, 'APPLIED')]:
            DailySchedule.objects.create(
                company=self.company, construction_object=site, month=date(2026, month, 1),
                revision=1, status=status, created_by=self.planner,
            )
        params = {'plan_type': 'smg', 'start': '2026-01-04', 'end': '2026-01-24'}
        page = self.page(params)
        form = page.context['form']
        self.assertEqual(list(form.fields['objects'].queryset), [self.obj])
        self.assertEqual([str(key) for key, _ in form.fields['plan_version'].choices if key], [str(current.pk)])
        self.assertEqual(self.totals(page, 'plan'), 777)
        self.assertNotContains(page, 'Согласованный план')
        exported = self.client.get(reverse('planning:pivot_report_list'), {**params, 'export': 'xlsx'})
        self.assertEqual(exported.status_code, 200)
        sheet = load_workbook(BytesIO(exported.content)).active
        values = [value for row in sheet.values for value in row]
        for expected in (777, 23):
            self.assertIn(expected, values)
        for site, amount in [('Без плана', 137), ('Черновик', 242), ('Февраль', 333)]:
            self.assertNotContains(page, f'Работа {site}')
            self.assertNotIn(f'Работа {site}', values)
            self.assertNotIn(amount, values)

    def test_macro_without_schedule_keeps_its_applied_child_selected(self):
        macro = self.site_with_fact('Макрообъект', 17)
        self.obj.parent = macro
        self.obj.save(update_fields=['parent'])
        self.smg(777)
        sibling = self.site_with_fact('Вне ветки', 27)
        DailySchedule.objects.create(company=self.company, construction_object=sibling,
            month=date(2026, 1, 1), status='APPLIED', revision=1, created_by=self.planner)
        page = self.page({'plan_type': 'smg', 'start': '2026-01-01', 'end': '2026-01-31', 'objects': macro.pk})
        self.assertEqual(page.context['form']['objects'].value(), [str(self.obj.pk)])
        self.assertEqual(self.totals(page, 'plan'), 777)
        self.assertNotContains(page, 'Работа Вне ветки')

    def test_explicit_site_without_smg_never_falls_back_to_all_sites(self):
        self.smg(777)
        site = self.site_with_fact('Без плана', 137)
        page = self.page({'plan_type': 'smg', 'start': '2026-01-01', 'end': '2026-01-31', 'objects': site.pk})
        self.assertEqual(page.context['source_count'], 0)
        self.assertEqual(page.context['grid']['rows'], [])
        self.assertNotContains(page, 'Согласованный план')
        self.assertContains(page, 'нет применённых СМГ')

    def test_smg_only_counts_facts_in_covered_months(self):
        self.smg(777)
        for month, value in [(1, 23), (2, 137)]:
            scope = dict(company=self.company, date=date(2026, month, 5))
            DailyFact.objects.create(**scope, project_work=self.simple, actual_quantity=value)
            LaborFact.objects.create(**scope, construction_object=self.obj, brigade=self.brigade,
                                     actual_workers=value)
        for section in ['works', 'labor']:
            with self.subTest(section=section):
                page = self.page({
                    'plan_type': 'smg', 'start': '2026-01-01', 'end': '2026-02-28',
                    'sections_set': '1', 'sections': section,
                    'config': json.dumps({**DEFAULT, 'columns': ['month'], 'measures': ['fact']}),
                })
                rows = page.context['grid']['rows']
                self.assertTrue(any(23 in r['values'] for r in rows))
                self.assertFalse(any(137 in r['values'] for r in rows))
                self.assertNotContains(page, 'План покрывает')

    def test_unapplied_smg_revision_cannot_be_requested_by_id(self):
        self.smg(777)
        draft = DailySchedule.objects.create(
            company=self.company, construction_object=self.obj, month=date(2026, 1, 1),
            revision=2, status='DRAFT', created_by=self.planner,
        )
        response = self.client.get(reverse('planning:pivot_report_list'), self.params('smg', draft))
        self.assertIn('plan_version', response.context['form'].errors)

    def test_exact_gpr_does_not_mix_smg_and_exact_smg_uses_only_its_rows(self):
        schedule=self.smg(777)
        gpr=self.page(self.params('gpr',self.version));self.assertNotEqual(self.totals(gpr,'plan'),777)
        smg=self.page(self.params('smg',schedule));self.assertEqual(self.totals(smg,'plan'),777)
        self.assertEqual(smg.context['form'].fields['plan_type'].choices,[('gpr','ГПР'),('smg','СМГ'),('object','План на весь объект')])
    def test_whole_object_variant_has_no_invented_calendar_distribution_and_can_export(self):
        plan=ObjectWorkPlan.objects.create(company=self.company,construction_object=self.obj,created_by=self.planner,name='Весь объект')
        ObjectWorkPlanRow.objects.create(company=self.company,plan=plan,work=self.simple,quantity=123)
        response=self.page(self.params('object',plan));self.assertEqual(response.context['pivot_config']['columns'],[]);self.assertEqual(self.totals(response,'plan'),123);self.assertContains(response,'План по месяцам не распределён')
        self.assertEqual(self.client.get(reverse('planning:pivot_report_list'),self.params('object',plan)|{'export':'xlsx'}).status_code,200)
    def test_unknown_version_and_changed_scope_are_rejected(self):
        response=self.client.get(reverse('planning:pivot_report_list'),{'plan_type':'smg','plan_version':'999999'});self.assertIn('plan_version',response.context['form'].errors)
        other_object = self.obj.project.construction_objects.create(company=self.company, name='Другой объект')
        self.planner.assigned_objects.set([other_object])
        response=self.client.get(reverse('planning:pivot_report_list'),self.params('gpr',self.version))
        self.assertIn('plan_version',response.context['form'].errors)
    def test_selected_version_sets_period_if_not_given_and_friendly_months(self):
        response=self.page({'plan_type':'gpr','plan_version':self.version.pk});self.assertEqual(str(response.context['form']['start'].value()),'2026-01-01');self.assertContains(response,'Январь 2026')
