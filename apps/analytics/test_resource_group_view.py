import json
from datetime import date

from django.test import SimpleTestCase, TestCase

from apps.planning import test_workspace as fixtures
from apps.planning.report_services import grouped, make_row
from apps.production.models import EquipmentFact, FuelFact, LaborFact
from apps.projects.models import ConstructionObject, Project
from .revenue import build_dashboard, resource_group_totals, resource_sections, resource_totals, rows_in


class ResourceGroupViewTests(SimpleTestCase):
    days = [date(2026, 12, day) for day in (1, 2, 3)]

    def site(self, pk, path, title, plans, facts, *, unit="чел.", parent=None):
        obj = ConstructionObject(pk=pk, name=f"КТП-{pk}", project_id=1, parent_id=parent)
        row = make_row(
            f"o{pk}-labor-{pk}", title, unit, dict(zip(self.days, plans)), dict(zip(self.days, facts)),
            [{"dates": [day]} for day in self.days], "average",
        )
        row["total"] = row["cells"][1]
        entries = [{"kind": "labor", "cell": row["total"]}]
        groups = resource_group_totals(grouped([(path, row)]), "labor")
        return {
            "object": obj, "name": obj.name, "totals": resource_totals(entries), "rows": entries,
            "groups": [{"kind": "labor", "groups": groups}],
        }

    def section(self, sites, *, smg=True):
        totals = resource_totals([entry for obj in sites for entry in obj["rows"]])
        section, = resource_sections(sites, totals, self.days, self.days[1], smg=smg)
        return section

    def test_smg_group_merges_spelling_variants_and_counts_parent_and_child_once(self):
        section = self.section([
            self.site(1, ["СМР", "Бригада 1"], "Монтажник КЛ", [None, 4, 2], [2, 0, 99]),
            self.site(2, [" смр ", "БРИГАДА   1"], " монтажник  кл ", [5, 3, None], [None, None, 99], parent=1),
        ])
        root, = section["groups"]
        branch, = root["children"]
        row, = branch["rows"]
        for item in (root, branch, row):
            self.assertEqual(item["total"]["plan"], 7)
            self.assertEqual(item["total"]["fact"], 0)
            self.assertEqual(item["total"]["delta"], -7)
            self.assertEqual(json.loads(item["trend"])["plan"], [5, 7, 2])
            self.assertEqual(json.loads(item["trend"])["fact"], [2, 0, None])
        # Both views must still be usable after merging the position.
        site, = section["objects"]
        self.assertEqual(site["own"]["total"]["plan"], 4)
        self.assertEqual(site["children"][0]["total"]["plan"], 3)

    def test_sibling_paths_and_units_stay_separate_in_gpr(self):
        section = self.section([
            self.site(1, ["Участок А", "ИТР"], "Мастер", [1, 2, 3], [2, None, 4]),
            self.site(2, ["Участок Б", "ИТР"], "Мастер", [1, 3, 5], [2, None, 8]),
            self.site(3, ["Участок А", "ИТР"], "Мастер", [1, 4, 8], [2, None, 4], unit="чел.-ч"),
        ], smg=False)
        by_path = {node["label"]: rows_in([node]) for node in section["groups"]}
        self.assertEqual(set(by_path), {"Участок А", "Участок Б"})
        self.assertCountEqual(
            [(row["unit"], row["total"]["plan"]) for row in by_path["Участок А"]],
            [("чел.", 2), ("чел.-ч", 4)],
        )
        self.assertEqual([row["total"]["plan"] for row in by_path["Участок Б"]], [3])
        for group in section["groups"]:
            self.assertIsNone(group["total"]["fact"])
            self.assertIsNone(group["total"]["delta"])
            self.assertIsNone(json.loads(group["trend"])["fact"][1])


class DashboardResourceGroupsTests(TestCase):
    setUpTestData = classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)

    def test_grouping_respects_project_filter_and_accessible_objects(self):
        project = Project.objects.create(company=self.company, code="p2", name="Проект 2")
        other, hidden = [
            ConstructionObject.objects.create(company=self.company, project=project, code=code, name=code)
            for code in ("КТП-2", "КТП-3")
        ]
        self.planner.assigned_objects.add(other)
        for obj, count in [(self.obj, 5), (other, 7), (hidden, 99)]:
            LaborFact.objects.create(
                company=self.company, construction_object=obj, date=fixtures.JAN,
                brigade=self.brigade, actual_workers=count,
            )
        for selected, expected in [(None, 12), (project, 7)]:
            with self.subTest(project=selected):
                dashboard = build_dashboard(self.planner, {
                    "start": fixtures.JAN, "end": fixtures.JAN, "mode": "smg", "project": selected,
                }, today=fixtures.FEB)
                labor, = dashboard["resource_sections"]
                row, = rows_in(labor["groups"])
                self.assertEqual(row["total"]["fact"], expected)
                self.assertIsNone(row["total"]["plan"])

    def test_equipment_numbers_and_fuel_types_are_preserved_across_objects(self):
        child = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, parent=self.obj, code="child", name="КТП-1",
        )
        self.planner.assigned_objects.add(child)
        for site, number, count in [(self.obj, "101", 1), (child, "101", 2), (child, "102", 4)]:
            EquipmentFact.objects.create(
                company=self.company, construction_object=site, date=fixtures.JAN,
                equipment_type=self.equipment, equipment_number=number, actual_count=count,
            )
        for site, fuel, balance in [(self.obj, "DIESEL", 100), (child, "DIESEL", 60), (child, "PETROL_92", 40)]:
            FuelFact.objects.create(
                company=self.company, construction_object=site, date=fixtures.JAN,
                fuel_type=fuel, actual_balance=balance, actual_liters=9,
            )
        for mode in ("smg", "gpr"):
            with self.subTest(mode=mode):
                dashboard = build_dashboard(
                    self.planner, {"start": fixtures.JAN, "end": fixtures.JAN, "mode": mode}, today=fixtures.FEB,
                )
                sections = {section["kind"]: section for section in dashboard["resource_sections"]}
                machines = rows_in(sections["equipment"]["groups"])
                self.assertCountEqual(
                    [(row["label"], row["total"]["fact"]) for row in machines],
                    [("Excavator 101", 3), ("Excavator 102", 4)],
                )
                fuel_groups = sections["fuel"]["groups"]
                self.assertCountEqual(
                    [(group["label"], group["total"]["fact"]) for group in fuel_groups],
                    [("Дизельное топливо", 160), ("Бензин АИ-92", 40)],
                )
                self.assertEqual([row["label"] for row in rows_in(fuel_groups)], ["Остаток", "Остаток"])
