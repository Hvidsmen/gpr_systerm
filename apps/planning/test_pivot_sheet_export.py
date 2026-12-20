from datetime import date
from decimal import Decimal
from io import BytesIO

from django.test import SimpleTestCase
from openpyxl import load_workbook

from .pivot_engine import validate_config
from .pivot_layout import build_layout
from .pivot_sheet_export import sheet_workbook
from .pivot_sheets import compact_layout


class PivotSheetExportTests(SimpleTestCase):
    period = {"start": date(2026, 1, 1), "end": date(2026, 2, 28)}

    def grid(self, view="hierarchy", *, empty=False):
        config = validate_config({
            "view": view, "rows": ["building", "work"], "columns": ["package", "month"],
            "measures": ["plan", "fact", "completion"],
            "totals": {"row_levels": ["building"], "column_levels": ["package"], "position": "before"},
        })
        report = {"columns": [{"date": date(2026, month, 1)} for month in (1, 2)]}
        record = {
            "building": "КТП", "work": "=1+2\x01", "package": "Монтаж", "kind": "works",
            "row": {
                "unit": "м", "total": {"plan": Decimal(10), "fact": Decimal(5)},
                "cells": [{"plan": Decimal(10), "fact": Decimal(5)}, {"plan": Decimal(0), "fact": None}],
            },
        }
        return compact_layout(build_layout([] if empty else [record], report, config), config)

    def test_sheets_keep_headers_outlines_numbers_and_empty_results(self):
        empty = self.grid(empty=True)
        sheets = [("Работы", self.grid()), ("Техника", empty), ("Должности", empty)]
        response = sheet_workbook(sheets, self.period, "СМГ · ред. 3")
        book = load_workbook(BytesIO(response.content))
        self.assertEqual(book.sheetnames, ["Работы", "Техника", "Должности"])
        self.assertIn("Нет данных", book["Техника"]["A6"].value)
        sheet = book["Работы"]
        self.assertIn("СМГ · ред. 3", sheet["A2"].value)
        self.assertEqual(sheet.freeze_panes, "C6")
        self.assertIn("C3:E4", sheet.merged_cells)
        self.assertEqual(sheet["F4"].value, "2026-01")
        self.assertEqual(sheet.row_dimensions[7].outlineLevel, 1)
        self.assertFalse(sheet.sheet_properties.outlinePr.summaryBelow)
        self.assertEqual((sheet["A7"].value, sheet["A7"].data_type), ("=1+2", "s"))
        self.assertEqual([cell.value for cell in sheet[7][5:]], [10, 5, 50, 0, None, None])
        self.assertIn('"%"', sheet["H7"].number_format)

    def test_table_exports_one_column_per_row_axis(self):
        response = sheet_workbook([("Работы", self.grid("table"))], self.period)
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet.freeze_panes, "D6")
        self.assertEqual([cell.value for cell in sheet[7][:3]], ["КТП", "=1+2", "м"])
        self.assertEqual(sheet.row_dimensions[7].outlineLevel, 0)
