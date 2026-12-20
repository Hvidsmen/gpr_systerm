from copy import deepcopy
from datetime import date
from decimal import Decimal as D

from django.test import SimpleTestCase

from .pivot_engine import DEFAULT, validate_config
from .pivot_layout import build_layout
from .pivot_sheets import compact_layout


class PivotSheetLayoutTests(SimpleTestCase):
    def record(self, name="Монтаж", *, unit="м", operation="sum", kind="works", package="Монтаж"):
        return {
            "building": "КТП", "complex_object": "УЗА", "package": package, "work": name, "kind": kind,
            "row": {
                "unit": unit, "operation": operation,
                "cells": [
                    {"plan": D(4), "fact": D(0), "real_amount": D(12)},
                    {"plan": D(6), "fact": D(5), "real_amount": D(18)},
                ],
                "total": {"plan": D(10), "fact": D(5), "real_amount": D(30)},
            },
        }

    def layout(self, records, periods=2, **changes):
        config = validate_config({**DEFAULT, **changes})
        report = {"columns": [{"date": date(2026, i + 1, 1)} for i in range(periods)]}
        grid = build_layout(records, report, config)
        if grid["headers"] and grid["headers"][0]:
            grid["headers"][0][0]["label"] = "Январь 2026"
        original = deepcopy(grid)
        result = compact_layout(grid, config)
        self.assertEqual(grid, original)
        self.assertEqual(len(result["headers"]), result["header_depth"])
        self.assertTrue(all(len(r["cells"]) == result["column_count"] for r in result["rows"]))
        return result

    @staticmethod
    def values(row):
        return [cell["value"] for cell in row["cells"]]

    def test_one_row_per_work_and_periods_above_measures(self):
        sheet = self.layout([self.record()])
        self.assertEqual([(h["label"], h["colspan"]) for h in sheet["headers"][0]],
                         [("Январь 2026", 3), ("2026-02", 3), ("Общий итог", 3)])
        self.assertEqual([h["label"] for h in sheet["headers"][-1]], ["План", "Факт", "Отклонение"] * 3)
        site, facility, work, total = sheet["rows"]
        self.assertEqual([row["label"] for row in sheet["rows"]], ["КТП", "УЗА", "Монтаж", "Общий итог"])
        self.assertTrue(work["leaf"])
        self.assertFalse(work["node_id"])
        self.assertEqual(work["depth"], 2)
        self.assertEqual(work["ancestors"].split(), [site["node_id"], facility["node_id"]])
        self.assertEqual(self.values(work), [4, 0, -4, 6, 5, -1, 10, 5, -5])
        self.assertEqual(self.values(work), self.values(total))

    def test_single_period_drops_duplicate_grand_column_but_not_rows(self):
        row = self.record()
        row["row"]["total"] = row["row"]["cells"][0]
        for view in ("hierarchy", "table"):
            result = self.layout([row], periods=1, view=view)
            self.assertEqual(result["column_count"], 3)
            self.assertEqual(len(result["headers"][0]), 1)
            self.assertEqual(self.values(result["rows"][-1]), [4, 0, -4])
            self.assertEqual(result["rows"][-1]["kind"], "grand")
            if view == "table":
                self.assertEqual(result["rows"][0]["levels"], ("КТП", "УЗА", "", "Монтаж"))
        row["row"]["total"] = {"plan": D(7), "fact": D(1)}
        self.assertEqual(self.layout([row], periods=1)["column_count"], 6)

    def test_formulas_and_currency_keep_values_and_result_units(self):
        result = self.layout(
            [self.record()], measures=["fact", "real_plan", "custom_0", "completion"],
            formulas=[{"name": "Цена", "expression": "real_plan / plan"}],
        )
        work = next(row for row in result["rows"] if row["leaf"])
        self.assertEqual(work["unit"], "м")
        self.assertEqual([cell["unit"] for cell in work["cells"]], ["м", "₽", "₽/м", "%"] * 3)
        self.assertEqual(self.values(work)[-4:], [5, 30, 3, 50])
        self.assertEqual(result["headers"][-1][2]["label"], "Цена")

    def test_currency_is_not_repeated_across_units(self):
        result = self.layout([self.record(), self.record("Сборка", unit="шт")],
                             measures=["plan", "real_plan", "completion"])
        totals = {row["unit"]: self.values(row)[-3:] for row in result["rows"] if row["kind"] == "grand"}
        self.assertEqual(totals, {"м": [10, None, 50], "шт": [10, None, 50], "₽": [None, 60, None]})
        packages = [row for row in result["rows"] if row["field"] == "Комплекс работ"]
        self.assertEqual(sum(bool(row["node_id"]) for row in packages), 1)
        self.assertEqual(sum(row["leaf"] for row in result["rows"]), 2)

    def test_different_aggregation_rules_remain_distinct(self):
        rows = [self.record(kind="equipment", unit="ед.", operation=operation) for operation in ("sum", "average")]
        rows[1]["row"]["total"] = {"plan": D(5), "fact": D("2.5")}
        result = self.layout(rows, measures=["plan", "real_plan", "fact"])
        self.assertEqual(result["column_count"], 6)
        self.assertCountEqual([self.values(row)[-2:] for row in result["rows"] if row["leaf"]],
                              [[10, 5], [5, D("2.5")]])
        self.assertEqual({row["unit"] for row in result["rows"] if row["leaf"]}, {"ед.", "ед. · среднее"})
        self.assertEqual(self.layout(rows[1:])["rows"][-1]["unit"], "ед.")

    def test_disabled_work_subtotal_reuses_package_totals_and_preserves_toggle(self):
        result = self.layout([self.record()], rows=["building", "package", "work", "complex_object"],
                             totals={"row_levels": ["package"]})
        site, work, facility = result["rows"]
        self.assertTrue(all(value is None for value in self.values(site)))
        self.assertEqual(self.values(facility), self.values(work))
        self.assertEqual(facility["ancestors"].split(), [site["node_id"], work["node_id"]])
        self.assertEqual(facility["depth"], 2)

    def test_reverse_pair_only_collapses_when_both_directions_are_unique(self):
        axes = {"rows": ["work", "package", "building"], "totals": {"row_levels": ["work"]}}
        work, site = self.layout([self.record()], **axes)["rows"]
        self.assertEqual(work["field"], "Работа / ресурс")
        self.assertEqual(work["levels"], ("Монтаж",))
        self.assertEqual(site["ancestors"], work["node_id"])
        self.assertEqual(self.values(work), self.values(site))
        flat = self.layout([self.record()], view="table", **axes)["rows"]
        self.assertEqual(flat[0]["levels"], ("Монтаж", "", "КТП"))
        for extra in (self.record("Сборка"), self.record(package="Группа")):
            rows = self.layout([self.record(), extra], **axes)["rows"]
            self.assertEqual(sum(row["field"] == "Комплекс работ" for row in rows), 2)

    def test_nested_headers_no_row_axes_and_empty_sheet(self):
        result = self.layout([self.record()], rows=[], columns=["work", "month"], view="table",
                             totals={"column_levels": ["work"], "column_grand": True})
        self.assertEqual(result["rows"][0]["label"], "Итого")
        self.assertEqual(result["rows"][0]["levels"], ("Итого",))
        self.assertEqual(result["row_labels"], ["Наименование"])
        self.assertEqual(result["header_depth"], 3)
        self.assertEqual([(h["colspan"], h["rowspan"]) for h in result["headers"][0]],
                         [(6, 1), (3, 2), (3, 2)])
        self.assertEqual(self.layout([])["rows"], [])
