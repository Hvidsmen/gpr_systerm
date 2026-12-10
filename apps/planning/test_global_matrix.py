from copy import deepcopy
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from apps.accounts.models import Company
from . import test_report_matrix as fixtures
from .test_report_matrix import rows_in
from .models import ResourceMonthAllocation
from .report_services import Source, build_matrix


class GlobalMatrixTests(TestCase):
    setUpTestData = classmethod(fixtures.MatrixReportTests.setUpTestData.__func__)
    create = fixtures.MatrixReportTests.create
    approve = fixtures.MatrixReportTests.approve

    def setUp(self):
        self.version = self.create([self.simple, self.composite]).baseline_version
        self.resource = ResourceMonthAllocation.objects.create(
            company=self.company,
            version=self.version,
            month=date(2026, 1, 1),
            kind="labor",
            brigade=self.brigade,
            count=10,
        )
        self.url = reverse("planning:global_detail", args=[self.version.pk])
        self.client.force_login(self.planner)

    def rows(self, response, kind):
        section = next(
            s for s in response.context["objects"][0]["sections"] if s["kind"] == kind
        )
        return rows_in(section["groups"])

    def test_approved_view_uses_current_resource_groups_without_rewriting_snapshot(self):
        from apps.resources.models import BrigadeGroup,EquipmentCategory
        old=EquipmentCategory.objects.create(company=self.company,name=self.equipment.name)
        self.equipment.category=old;self.equipment.save()
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=date(2026,1,1),kind='equipment',equipment_type=self.equipment,count=3)
        version=self.approve(self.version);saved=deepcopy(version.snapshot)
        group=BrigadeGroup.objects.create(company=self.company,name='ИТР Состав')
        self.brigade.group=group;self.brigade.save()
        category=EquipmentCategory.objects.create(company=self.company,name='Специализированная техника')
        self.equipment.category=category;self.equipment.save()
        response=self.client.get(self.url)
        self.assertEqual(response.status_code,200)
        sections={s['kind']:s for s in response.context['objects'][0]['sections']}
        self.assertEqual([n['label'] for n in sections['labor']['groups']],[group.name])
        self.assertEqual([n['label'] for n in sections['equipment']['groups']],[category.name])
        labor=self.rows(response,'labor')[0]
        self.assertEqual(labor['cells'][0]['plan'],10)
        self.assertEqual(self.rows(response,'equipment')[0]['cells'][0]['plan'],3)
        filtered=self.client.get(self.url,{'brigade_group':group.pk,'equipment_category':category.pk})
        self.assertEqual(len(self.rows(filtered,'labor')),1)
        self.assertEqual(len(self.rows(filtered,'equipment')),1)
        version.refresh_from_db();self.assertEqual(version.snapshot,saved)

    def test_approved_view_keeps_section_object_package_and_component_hierarchy(self):
        from apps.works.models import ComplexObject
        facility=ComplexObject.objects.create(company=self.company,construction_object=self.obj,section=self.composite.section,name='УЗА 33')
        self.composite.complex_object=facility;self.composite.save()
        version=self.approve(self.version);saved=deepcopy(version.snapshot)
        response=self.client.get(self.url)
        section=next(s for s in response.context['objects'][0]['sections'] if s['kind']=='works')
        root=next(n for n in section['groups'] if n['label']==self.composite.section.name)
        obj=next(n for n in root['children'] if n['label']==facility.name)
        package=next(r for r in obj['rows'] if r['label']==self.composite.name)
        self.assertTrue(package['children'])
        self.assertEqual(response.context['form']['work_order'].value(),'catalogue')
        self.assertEqual(self.client.get(self.url,{'work_order':''}).context['form']['work_order'].value(),'catalogue')
        version.refresh_from_db();self.assertEqual(version.snapshot,saved)

    def test_zero_work_money_totals_are_hidden(self):
        self.version.work_allocations.update(quantity=0)
        response = self.client.get(self.url)
        section = next(s for s in response.context["objects"][0]["sections"] if s["kind"] == "works")
        self.assertFalse(section["has_amount"])
        self.assertTrue(all(not node["has_amount"] for node in section["groups"]))
        self.assertNotContains(response, "Итого: 0,00 ₽")
        labor = next(s for s in response.context["objects"][0]["sections"] if s["kind"] == "labor")
        self.assertEqual(labor["subtotals"][0]["total"]["plan"], sum((row["total"]["plan"] or Decimal(0) for row in self.rows(response, "labor")), Decimal(0)))

    def test_cost_share_warning_links_directly_to_work_structure(self):
        self.b.weight=50;self.b.save(update_fields=['weight','updated_at'])

        response=self.client.get(self.url)

        warning=next(row for row in response.context['objects'][0]['warning_entries'] if row['url'])
        self.assertEqual(warning['url'],reverse('works:work_detail',args=[self.composite.pk]))
        self.assertIn('сумма долей стоимости работ должна быть 100%',warning['text'])
        self.assertContains(response,'Перейти к работе →')
        self.assertContains(response,'#work-structure')
        work_page=self.client.get(warning['url'])
        self.assertEqual(work_page.status_code,200)
        self.assertContains(work_page,'id="work-structure"')

    def test_fixed_cost_shares_clear_warning_from_approved_plan_card(self):
        self.b.weight=50
        self.b.save(update_fields=['weight','updated_at'])
        version=self.approve(self.version)
        frozen=deepcopy(version.snapshot)

        self.b.weight=60
        self.b.save(update_fields=['weight','updated_at'])
        response=self.client.get(self.url)

        self.assertNotContains(response,'сумма долей стоимости работ должна быть 100%')
        version.refresh_from_db()
        self.assertEqual(version.snapshot,frozen)

    def test_work_money_totals_sum_main_rows_once(self):
        response = self.client.get(self.url)
        section = next(s for s in response.context["objects"][0]["sections"] if s["kind"] == "works")
        expected = sum((row["total"].get("amount") or Decimal(0) for row in self.rows(response, "works")), Decimal(0))
        self.assertTrue(section["has_amount"])
        self.assertEqual(section["amount"], expected)
        summary=section['calendar_totals'][0]
        self.assertEqual(summary['unit'],'₽');self.assertEqual(summary['total']['plan'],expected)
        self.assertEqual(len(summary['cells']),len(response.context['columns']))
        self.assertEqual(summary['cells'][0]['plan'],sum((row['cells'][0].get('amount') or Decimal(0) for row in self.rows(response,'works')),Decimal(0)))
        self.assertEqual(sum(node["amount"] for node in section["groups"]), expected)
        self.assertContains(response, "Стоимость · ₽")

    def test_draft_matrix_uses_current_counts_and_does_not_save_preview(self):
        original = deepcopy(self.version.snapshot)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        labor = self.rows(response, "labor")[0]
        self.assertEqual(labor["unit"], "чел.")
        self.assertEqual(labor["cells"][0]["plan"], Decimal(10))
        self.assertNotContains(response, "Workers macro")
        self.assertContains(response, "Workers group")
        self.assertNotContains(response, "Civil works")
        self.assertContains(response, self.simple.section.name)
        self.assertContains(response, "data-work-toggle")
        self.assertNotContains(response, "Часы: план / факт")
        self.resource.count = 7
        self.resource.save()
        response = self.client.get(self.url)
        self.assertEqual(
            self.rows(response, "labor")[0]["cells"][0]["plan"], Decimal(7)
        )
        self.version.refresh_from_db()
        self.assertEqual(self.version.snapshot, original)
        self.assertEqual(self.version.status, "DRAFT")

    def test_daily_drill_and_back_preserve_filters_and_version(self):
        response = self.client.get(self.url, {"labor_q": "Brigade"})
        url = response.context["columns"][0]["url"]
        self.assertIn(self.url, url)
        self.assertIn("labor_q=Brigade", url)
        daily = self.client.get(url)
        self.assertTrue(daily.context["daily"])
        self.assertEqual(len(daily.context["columns"]), 31)
        self.assertEqual(self.rows(daily, "labor")[0]["cells"][0]["plan"], Decimal(10))
        self.assertIn("labor_q=Brigade", daily.context["monthly_url"])
        self.assertNotIn("month=", daily.context["monthly_url"])

    def test_filters_and_all_hidden(self):
        response = self.client.get(
            self.url, {"works_q": "absent", "macro_group": self.macro.pk}
        )
        self.assertEqual(self.rows(response, "works"), [])
        self.assertEqual(len(self.rows(response, "labor")), 1)
        response = self.client.get(self.url, {"sections_set": "1"})
        self.assertEqual(response.context["objects"][0]["sections"], [])
        self.assertContains(response, "Все разделы скрыты")

    def test_bounds_and_foreign_group_are_rejected(self):
        from apps.resources.models import BrigadeGroup

        other = Company.objects.create(name="Foreign matrix")
        group = BrigadeGroup.objects.create(company=other, name="Foreign")
        for params in [
            {"start": "2025-12-31"},
            {"end": "2026-04-01"},
            {"month": "2026-04-01"},
            {"brigade_group": group.pk},
        ]:
            response = self.client.get(self.url, params)
            self.assertTrue(response.context["form"].errors)
            self.assertNotContains(response, 'id="plan-fact-matrix"')

    def test_submitted_snapshot_stays_frozen(self):
        from .global_services import GlobalPlanService

        from .approval_test_helpers import estimator_check
        estimator_check(self.version,self.planner)
        self.version = GlobalPlanService.transition(
            self.version, self.manager, "submit"
        )
        original = deepcopy(self.version.snapshot)
        with patch(
            "apps.planning.global_matrix.build_snapshot",
            side_effect=AssertionError("Must use frozen plan"),
        ):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.rows(response, "labor")[0]["cells"][0]["plan"], Decimal(10)
        )
        self.version.refresh_from_db()
        self.assertEqual(self.version.snapshot, original)
        self.assertContains(response, "Согласование")

    def test_unavailable_preview_keeps_approval_controls(self):
        from .approval_test_helpers import estimator_check
        estimator_check(self.version,self.planner)
        self.client.force_login(self.manager)
        with patch(
            "apps.planning.global_matrix.build_snapshot",
            side_effect=ValidationError("Настройте календарь"),
        ):
            response = self.client.get(self.url)
        self.assertContains(response, "Настройте календарь")
        self.assertContains(response, "Отправить на согласование")
        self.assertNotContains(response, 'id="plan-fact-matrix"')

    def test_internal_source_override_cannot_cross_objects(self):
        with self.assertRaises(PermissionDenied):
            build_matrix(
                self.planner,
                {
                    "start": self.version.start_date,
                    "end": self.version.end_date,
                    "sections": [],
                },
                source_overrides={
                    999999: [
                        Source(
                            self.version,
                            {},
                            self.version.start_date,
                            self.version.end_date,
                        )
                    ]
                },
            )

    def test_plan_pages_hide_facts_and_show_parent_money_only(self):
        from apps.production.models import DailyFact
        from apps.works.models import WorkPrice
        from .global_services import GlobalPlanService
        from apps.works.prices import rate_on
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        WorkPrice.objects.create(company=self.company, work=self.simple, price=20,
                                 effective_from=date(2026, 1, 16), created_by=self.planner)
        DailyFact.objects.create(company=self.company, project_work=self.simple,
                                 date=date(2026, 1, 1), actual_quantity=999, reported_by=self.planner)
        from apps.planning.approval_test_helpers import estimator_check
        estimator_check(self.version,self.planner)
        self.version = GlobalPlanService.transition(self.version, self.manager, "submit")
        spec = next(s for s in self.version.snapshot["works"] if s["id"] == self.simple.pk)
        expected = sum(
            Decimal(day["quantity"]) * rate_on(spec["revenue_prices"], date.fromisoformat(day["date"]), Decimal(spec["unit_price"]))
            for day in spec["daily"] if day["date"][:7] == "2026-01"
        ).quantize(Decimal("0.01"))
        for params in [{}, {"month": "2026-01-01"}]:
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url, params)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, '<th>Факт</th>')
            self.assertNotContains(response, '<th>Δ</th>')
            self.assertNotContains(response, 'class="matrix-fact"')
            self.assertNotContains(response, 'Отклонение =')
            self.assertContains(response, '₽')
            self.assertFalse(any('production_dailyfact' in q['sql'] for q in queries))
            self.assertFalse(any('production_laborfact' in q['sql'] for q in queries))
            row = next(r for r in self.rows(response, "works") if r["label"] == self.simple.name)
            cells = row["cells"] if params else row["cells"][:1]
            self.assertEqual(sum(c["amount"] or 0 for c in cells), expected)
            composite = next(r for r in self.rows(response, "works") if r["label"] == self.composite.name)
            self.assertTrue(composite["has_amount"])
            self.assertTrue(all("amount" not in c for child in composite["children"] for c in child["cells"]))

    def test_preview_skips_revalidation_but_submission_validates(self):
        with patch("apps.planning.workspace_services.check_inputs") as validate:
            self.client.get(self.url)
            validate.assert_not_called()
            from .global_services import build_snapshot
            build_snapshot(self.version)
            validate.assert_called_once_with(self.version)

    def test_work_section_grouping_preserves_rows_and_totals(self):
        normal=self.client.get(self.url)
        reversed_view=self.client.get(self.url,{'work_order':'work_section'})
        self.assertEqual(reversed_view.status_code,200)
        self.assertEqual(sorted(r['key'] for r in self.rows(normal,'works')),sorted(r['key'] for r in self.rows(reversed_view,'works')))
        a=next(s for s in normal.context['objects'][0]['sections'] if s['kind']=='works')
        b=next(s for s in reversed_view.context['objects'][0]['sections'] if s['kind']=='works')
        self.assertEqual(a['amount'],b['amount'])
        self.assertTrue(all(n['children'] for n in b['groups']))
        self.assertContains(reversed_view,'Работа → Раздел')
        for column in reversed_view.context['columns']:
            self.assertIn('work_order=work_section',column['url'])

    def test_work_summary_visible_above_groups_in_both_orders(self):
        for order in ['section_work','work_section']:
            response=self.client.get(self.url,{'work_order':order})
            rows=self.rows(response,'works')
            summary=response.context['work_summary']
            self.assertEqual(summary['count'],len(rows))
            self.assertEqual(summary['amount'],sum((r['total'].get('amount') or Decimal(0) for r in rows),Decimal(0)))
            self.assertEqual(sum(c['amount'] for c in summary['columns']),summary['amount'])
            content=response.content.decode()
            self.assertLess(content.index('data-work-summary'),content.index('id="plan-fact-matrix"'))
        response=self.client.get(self.url,{'sections_set':'1','sections':['labor']})
        self.assertNotContains(response,'data-work-summary')

    def test_collapsed_work_headers_show_only_money_even_without_prices(self):
        response=self.client.get(self.url,{'work_order':'work_section'})
        section=next(s for s in response.context['objects'][0]['sections'] if s['kind']=='works')
        for node in section['groups']:
            rows=rows_in([node])
            expected={}
            for row in rows:
                if row['total']['plan'] is not None:
                    unit=row['unit'] or 'ед.'
                    expected[unit]=expected.get(unit,Decimal(0))+row['total']['plan']
            self.assertEqual({v['unit']:v['quantity'] for v in node['work_volumes']},expected)
            self.assertTrue(node['work_volumes'])
            self.assertEqual([row['unit'] for row in node['calendar_totals']],['₽'])
            self.assertEqual(len(node['calendar_totals'][0]['cells']),len(response.context['columns']))
        self.assertContains(response,'class="report-summary-value')
