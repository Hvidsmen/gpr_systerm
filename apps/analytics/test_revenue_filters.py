from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.planning.test_workspace import FEB, JAN
from apps.production.models import EquipmentFact, LaborFact
from apps.resources.models import Brigade, BrigadeGroup, EquipmentCategory, EquipmentType
from apps.works.models import ProjectWork
from . import test_revenue_layouts as fixtures


class RevenueFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.RevenueLayoutTests.setUpTestData.__func__(cls)
        cls.lines = list(ProjectWork.objects.filter(
            company=cls.company, name="Монтаж линии",
        ).order_by("section__construction_object__name"))
        cls.filters = {
            "work_sections": [line.section_id for line in cls.lines],
            "complex_objects": [line.complex_object_id for line in cls.lines],
            "packages": [line.pk for line in cls.lines],
            "work_items": [cls.lines[0].items.get(name="Прокладка кабеля").pk,
                           cls.lines[1].items.get(name="Подключение").pk],
        }

    def setUp(self):
        self.client.force_login(self.planner)
        self.params = {"mode": "smg", "start": str(JAN), "end": str(JAN)}
        today = patch("apps.analytics.revenue.timezone.localdate", return_value=FEB)
        today.start()
        self.addCleanup(today.stop)

    def dashboard(self, route="dashboard:revenue", **filters):
        page = self.client.get(reverse(route), {**self.params, **filters})
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context["form"].errors)
        return page.context

    def test_multiple_work_filters_keep_each_selected_component_share_in_dashboard_and_excel(self):
        # 40% of КТП-1 and 60% of КТП-2. The separate signs package is excluded.
        data = self.dashboard("dashboard:index", **self.filters)
        self.assertEqual((data["plan"], data["fact"]), (1600, 680))
        leaves = [(r["name"], r["plan"], r["fact"]) for r in data["tree_rows"] if r["level"] == "work"]
        self.assertCountEqual(leaves, [("Прокладка кабеля", 400, 200), ("Подключение", 1200, 480)])
        query = parse_qs(urlsplit(data["export_url"]).query)
        for field, keys in self.filters.items():
            self.assertCountEqual(query[field], list(map(str, keys)))
        book = load_workbook(BytesIO(self.client.get(data["export_url"]).content))
        rows = list(book["Выручка"].values)
        self.assertEqual(rows[-1][1:5], ("Итого", 1600, 1600, 680))
        self.assertNotIn("Монтаж знаков", [row[1] for row in rows])

    def test_names_shared_by_different_sites_are_filtered_by_id(self):
        for field, keys, expected in (
            ("work_sections", self.filters["work_sections"][:1], (1300, 700)),
            ("complex_objects", self.filters["complex_objects"][1:], (2000, 800)),
            ("packages", self.filters["packages"], (3000, 1300)),
        ):
            with self.subTest(field=field):
                data = self.dashboard(**{field: keys})
                self.assertEqual((data["plan"], data["fact"]), expected)

    def test_hidden_site_cannot_be_selected_through_work_filters(self):
        self.planner.assigned_objects.remove(self.second)
        form = self.dashboard()["form"]
        for field, (allowed, hidden) in self.filters.items():
            with self.subTest(field=field):
                choices = {str(pk) for pk, _ in form.fields[field].choices}
                self.assertIn(str(allowed), choices)
                self.assertNotIn(str(hidden), choices)
                params = {**self.params, field: [allowed, hidden]}
                page = self.client.get(reverse("dashboard:revenue"), params)
                self.assertIn(field, page.context["form"].errors)
                self.assertFalse(page.context.get("tree_rows"))
                self.assertEqual(self.client.get(reverse("dashboard:revenue_export"), params).status_code, 400)

    def test_multiple_position_and_equipment_groups_are_independent(self):
        groups, categories = [], []
        scope = {"company": self.company, "construction_object": self.first, "date": JAN}
        for i in (1, 2, 4):
            group = BrigadeGroup.objects.create(company=self.company, name=f"Группа {i}")
            category = EquipmentCategory.objects.create(company=self.company, name=f"Категория {i}")
            person = Brigade.objects.create(company=self.company, code=f"b{i}", name=f"Рабочий {i}", group=group)
            machine = EquipmentType.objects.create(company=self.company, name=f"Кран {i}", category=category)
            LaborFact.objects.create(**scope, brigade=person, actual_workers=i)
            EquipmentFact.objects.create(**scope, equipment_type=machine, actual_count=i)
            groups.append(group.pk)
            categories.append(category.pk)
        data = self.dashboard(brigade_group=groups[:2], equipment_category=categories[1:])
        totals = {section["kind"]: section["total"]["fact"] for section in data["resource_sections"]}
        self.assertEqual(totals, {"labor": 3, "equipment": 6})
