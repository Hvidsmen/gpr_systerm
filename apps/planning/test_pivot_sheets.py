import json
import re
from decimal import Decimal
from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils.html import strip_tags
from openpyxl import load_workbook

from apps.production.models import DailyFact, EquipmentFact, LaborFact
from . import test_report_matrix as fixtures
from .pivot_tabs import default_layout


class PivotSheetTests(TestCase):
    setUpTestData = classmethod(fixtures.MatrixReportTests.setUpTestData.__func__)
    create = fixtures.MatrixReportTests.create
    approve = fixtures.MatrixReportTests.approve

    def setUp(self):
        version = fixtures.MatrixReportTests.resource_plan(self)
        day = fixtures.JAN.replace(day=5)
        DailyFact.objects.create(company=self.company, project_work=self.simple, date=day, actual_quantity=337)
        scope = {"company": self.company, "construction_object": self.obj, "date": day}
        EquipmentFact.objects.create(**scope, equipment_type=self.equipment, equipment_number="77", actual_count=7)
        LaborFact.objects.create(**scope, brigade=self.brigade, actual_workers=13)
        self.client.force_login(self.planner)
        self.url = reverse("planning:pivot_report_list")
        self.params = {
            "plan_type": "gpr", "plan_version": version.pk, "objects": self.obj.pk,
            "start": "2026-01-01", "end": "2026-01-31",
        }
        self.sheets = {
            "works": ("Работы", self.simple.name, 337),
            "equipment": ("Техника", "Excavator 77", 7),
            "labor": ("Должности", self.brigade.name, 13),
        }

    def report(self, **params):
        page = self.client.get(self.url, {**self.params, **params})
        self.assertEqual(page.status_code, 200)
        form = page.context["form"]
        self.assertFalse(form.errors)
        for field in ("plan_type", "plan_version", "start", "end"):
            self.assertEqual(str(form[field].value()), str(self.params[field]))
        self.assertEqual(form["objects"].value(), [str(self.obj.pk)])
        self.assertContains(page, 'id="pivot-table-search"')
        html = page.content.decode()
        table = re.search(r'<table\b[^>]*id="pivot-result"[^>]*>.*?</table>', html, re.S)
        self.assertIsNotNone(table)
        self.assertIn("data-sheet-grid", table.group().split(">", 1)[0])
        return html, table.group()

    def test_default_sheet_shows_three_monthly_values_on_one_work_row(self):
        html, table = self.report()
        tabs = re.findall(r'<button\b(?=[^>]*name="sheet")[^>]*value="([^"]+)"', html)
        self.assertCountEqual(tabs, self.sheets)
        header, body = table.split("</thead>")
        self.assertIn("Январь 2026", header)
        self.assertRegex(strip_tags(header), r"(?s)План.*Факт.*Отклонение")
        rows = [r for r in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, re.S) if self.simple.name in strip_tags(r)]
        self.assertEqual(len(rows), 1)
        cells = [strip_tags(text).strip() for text in re.findall(r"<td\b[^>]*>(.*?)</td>", rows[0], re.S)]
        values = [Decimal(v.replace(",", ".")) for v in cells if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", v)]
        self.assertEqual(values[:3], [300, 337, 37])

    def test_each_sheet_keeps_common_filters_and_displays_only_its_own_rows(self):
        for key, (_, name, _) in self.sheets.items():
            with self.subTest(sheet=key):
                _, table = self.report(sheet=key)
                self.assertIn(name, table)
                for other, (_, label, _) in self.sheets.items():
                    if other != key:
                        self.assertNotIn(label, table)

    def test_book_includes_all_three_filtered_sheets_from_the_equipment_tab(self):
        response = self.client.get(self.url, {**self.params, "sheet": "equipment", "export": "book"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        book = load_workbook(BytesIO(response.content))
        self.assertEqual(book.sheetnames, [title for title, _, _ in self.sheets.values()])
        for title, name, actual in self.sheets.values():
            with self.subTest(sheet=title):
                values = [v for row in book[title].values for v in row]
                text = " ".join(v for v in values if isinstance(v, str))
                self.assertIn(name, text)
                self.assertIn(actual, values)
                for other, label, _ in self.sheets.values():
                    if other != title:
                        self.assertNotIn(label, text)

    def test_calendar_and_measures_are_independent_when_switching_sheets_and_exporting(self):
        daily = {**default_layout("equipment"), "columns": ["date"], "measures": ["fact"]}
        page = self.client.get(self.url, {
            **self.params, "current_sheet": "equipment", "config": json.dumps(daily), "sheet": "labor",
        })
        self.assertEqual(page.context["active_sheet"], "labor")
        self.assertEqual(page.context["pivot_config"], default_layout("labor"))
        stored = page.context["sheet_layouts"]
        self.assertEqual(json.loads(stored), {"equipment": daily})
        period = {**default_layout("labor"), "columns": [], "measures": ["plan", "fact"]}
        response = self.client.get(self.url, {
            **self.params, "current_sheet": "labor", "sheet_layouts": stored,
            "config": json.dumps(period), "export": "book",
        })
        book = load_workbook(BytesIO(response.content))
        self.assertEqual(book["Работы"]["C3"].value, "Январь 2026")
        self.assertEqual(book["Работы"].max_column, 5)
        equipment = book["Техника"]
        self.assertEqual(equipment.max_column, 2 + 31 + 1)
        self.assertEqual(equipment["C4"].value, "Факт")
        self.assertIn(7, [cell.value for cell in equipment["G"]])
        self.assertEqual(book["Должности"]["C3"].value, "За период")
        self.assertEqual(book["Должности"].max_column, 4)

    def test_empty_smg_scope_cannot_export_gpr_or_uncovered_facts_on_any_sheet(self):
        params = {**self.params, "plan_type": "smg", "plan_version": ""}
        page = self.client.get(self.url, params)
        self.assertContains(page, "нет применённых СМГ")
        result = self.client.get(self.url, {**params, "export": "book"})
        book = load_workbook(BytesIO(result.content))
        for title, name, actual in self.sheets.values():
            values = [value for row in book[title].values for value in row]
            self.assertIn("Нет данных за выбранный период", values)
            self.assertNotIn(name, values)
            self.assertNotIn(actual, values)

    def test_combined_view_still_allows_fuel(self):
        page = self.client.get(self.url, {
            **self.params, "sheet": "all", "sections_set": "1", "sections": ["fuel", "works"],
        })
        self.assertFalse(page.context["form"].errors)
        self.assertContains(page, "К листам сводной")
        self.assertContains(page, 'value="fuel"')
        self.assertNotContains(page, "data-sheet-grid")
