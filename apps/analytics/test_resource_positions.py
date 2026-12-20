import json
from datetime import date

from django.test import SimpleTestCase, TestCase

from apps.planning import test_workspace as fixtures
from apps.planning.report_services import grouped
from apps.production.models import EquipmentFact, FuelFact
from apps.projects.models import ConstructionObject
from .revenue import build_dashboard, resource_group_totals, resource_sections, resource_totals, rows_in


class ResourcePositionTests(SimpleTestCase):
    days = [date(2026, 12, day) for day in (1, 2, 3)]

    def site(self, pk, name, items, parent=None):
        site = ConstructionObject(pk=pk, name=name, project_id=1, parent_id=parent)
        rows, entries = [], []
        for path, label, unit, plan, fact in items:
            cell = {"plan": plan, "fact": fact}
            entries.append({"kind": "labor", "cell": cell})
            rows.append((path, {
                "label": label, "unit": unit, "total": cell,
                "cells": [{"plan": None, "fact": 0}, cell, {"plan": 1, "fact": 99}],
            }))
        return {
            "object": site, "name": name, "totals": resource_totals(entries), "rows": entries,
            "groups": [{"kind": "labor", "groups": resource_group_totals(grouped(rows), "labor")}],
        }

    def section(self, sites, smg=True):
        totals = resource_totals([entry for obj in sites for entry in obj["rows"]])
        labor, = resource_sections(sites, totals, self.days, self.days[1], smg=smg)
        return labor

    def test_sites_include_only_own_values_and_merge_equivalent_rows_within_site(self):
        path = ["СМР", "Бригада 1"]
        labor = self.section([
            self.site(1, "КТП", [(path, "Монтажник КЛ", "чел.", 1, 0)]),
            self.site(3, "КТП-2", [(path, "Монтажник КЛ", "чел.", None, 4)], parent=1),
            self.site(2, "КТП-1", [
                ([" смр ", "бригада   1"], " монтажник   кл ", "ЧЕЛ.", 3, None),
                (path, "Монтажник КЛ", "чел.", 5, None),
            ], parent=1),
        ])
        position, = labor["positions"]
        grouped_row, = rows_in(labor["groups"])
        self.assertEqual(position["group"], "СМР → Бригада 1")
        for field in ("label", "unit", "total", "trend"):
            self.assertEqual(position[field], grouped_row[field])
        self.assertEqual(position["total"], labor["total"])
        self.assertEqual(position["total"]["delta"], -5)
        self.assertEqual(json.loads(position["trend"])["plan"], [None, 9, 4])
        self.assertEqual(json.loads(position["trend"])["fact"], [0, 4, None])
        self.assertEqual([
            (s["label"], s["total"]["plan"], s["total"]["fact"], s["total"]["delta"])
            for s in position["sites"]
        ], [("КТП", 1, 0, -1), ("КТП-1", 8, None, None), ("КТП-2", None, 4, None)])
        self.assertEqual(json.loads(position["sites"][1]["trend"])["fact"], [0, None, None])

    def test_gpr_positions_are_sorted_and_separate_units_and_full_paths(self):
        labor = self.section([self.site(1, "Проект", [
            (["Б", "ИТР"], "Мастер", "чел.", 1, 2),
            (["А", "ИТР"], "Мастер", "чел.", 3, 5),
            (["СМР"], "Бригадир", "чел.", 4, 3),
            (["А", "ИТР"], "Мастер", "смена", 2, 7),
        ])], smg=False)
        self.assertEqual([
            (p["label"], p["group"], p["unit"], p["total"]["fact"]) for p in labor["positions"]
        ], [
            ("Бригадир", "СМР", "чел.", 3),
            ("Мастер", "А → ИТР", "смена", 7),
            ("Мастер", "А → ИТР", "чел.", 5),
            ("Мастер", "Б → ИТР", "чел.", 2),
        ])


class ResourcePositionDashboardTests(TestCase):
    setUpTestData = classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)

    def test_machine_numbers_fuel_balance_and_site_scope(self):
        child, hidden = [
            ConstructionObject.objects.create(
                company=self.company, project=self.obj.project, parent=self.obj, code=name, name=name,
            )
            for name in ("КТП-1", "КТП-2")
        ]
        self.planner.assigned_objects.add(child)
        for obj, number, count in [(self.obj, "01", 1), (child, "01", 3), (child, "02", 2), (hidden, "01", 99)]:
            EquipmentFact.objects.create(
                company=self.company, construction_object=obj, date=fixtures.JAN,
                equipment_type=self.equipment, equipment_number=number, actual_count=count,
            )
        for obj, fuel, amount in [(self.obj, "DIESEL", 50), (child, "DIESEL", 10), (child, "PETROL_92", 40)]:
            FuelFact.objects.create(
                company=self.company, construction_object=obj, date=fixtures.JAN,
                fuel_type=fuel, actual_balance=amount, actual_liters=9,
            )
        for mode in ("smg", "gpr"):
            with self.subTest(mode=mode):
                dashboard = build_dashboard(
                    self.planner, {"start": fixtures.JAN, "end": fixtures.JAN, "mode": mode}, today=fixtures.FEB,
                )
                positions = {section["kind"]: section["positions"] for section in dashboard["resource_sections"]}
                self.assertEqual([(p["label"], p["total"]["fact"]) for p in positions["equipment"]], [
                    ("Excavator 01", 4), ("Excavator 02", 2),
                ])
                self.assertCountEqual(
                    [s["label"] for s in positions["equipment"][0]["sites"]], [self.obj.name, child.name],
                )
                self.assertEqual([(p["label"], p["group"], p["total"]["fact"]) for p in positions["fuel"]], [
                    ("Остаток", "Бензин АИ-92", 40), ("Остаток", "Дизельное топливо", 60),
                ])
