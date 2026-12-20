import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse

from apps.planning.test_workspace import JAN
from apps.production.models import EquipmentFact, FuelFact, LaborFact
from apps.projects.models import Section
from apps.resources.models import Brigade, BrigadeGroup, EquipmentCategory, EquipmentType
from apps.works.models import ComplexObject
from . import test_revenue_layouts as fixtures


@skipUnless(os.environ.get("REVENUE_SEARCH_BROWSER_TESTS") == "1", "Optional dashboard Chromium test")
class RevenueSearchBrowserTests(StaticLiveServerTestCase):
    serialized_rollback = True

    def test_macro_expansion_and_independent_tree_searches(self):
        fixtures.RevenueLayoutTests.setUpTestData.__func__(type(self))
        self.brigade.name = "Сварщик"
        self.brigade.save(update_fields=["name"])
        self.equipment.name = "Автокран"
        self.equipment.save(update_fields=["name"])
        for site in (self.first, self.second):
            LaborFact.objects.create(
                company=self.company, construction_object=site, date=JAN,
                brigade=self.brigade, actual_workers=3,
            )
        EquipmentFact.objects.create(
            company=self.company, construction_object=self.first, date=JAN,
            equipment_type=self.equipment, actual_count=1,
        )
        FuelFact.objects.create(
            company=self.company, construction_object=self.first, date=JAN,
            fuel_type="DIESEL", actual_balance=25, actual_liters=5,
        )
        self.run_browser("dashboard:revenue")

    def test_dashboard_dependent_filters(self):
        fixtures.RevenueLayoutTests.setUpTestData.__func__(type(self))
        site = {"company": self.company, "construction_object": self.first}
        section = Section.objects.create(**site, code="line", name="Трасса")
        facility = ComplexObject.objects.create(**site, section=section, name="Пикет 42")
        fixtures.add_package(
            self.schedule, facility, "Земляные работы", "м",
            [("Разработка траншеи", "м", 100)], plan=10, fact=6,
        )
        line = self.facility.work_packages.get(name="Монтаж линии")
        earth = facility.work_packages.get()
        groups, categories = [], []
        for job, category_name in [("Монтажники", "Краны"), ("Водители", "Экскаваторы")]:
            group = BrigadeGroup.objects.create(company=self.company, name=job)
            brigade = Brigade.objects.create(company=self.company, group=group, name=job, code=job)
            LaborFact.objects.create(**site, date=JAN, brigade=brigade, actual_workers=2)
            groups.append(group.pk)
            category = EquipmentCategory.objects.create(company=self.company, name=category_name)
            machine = EquipmentType.objects.create(company=self.company, category=category, name=category.name)
            EquipmentFact.objects.create(**site, date=JAN, equipment_type=machine, actual_count=1)
            categories.append(category.pk)
        self.run_browser("dashboard:index", site=self.first.pk, filters={
            "work_sections": [self.facility.section_id, section.pk],
            "complex_objects": [self.facility.pk, facility.pk],
            "packages": [line.pk, earth.pk],
            "work_items": [line.items.get(name="Прокладка кабеля").pk, earth.items.get().pk],
            "brigade_group": groups,
            "equipment_category": categories,
        })

    def run_browser(self, route, **options):
        self.client.force_login(self.planner)
        config = {
            "base": self.live_server_url,
            "report": reverse(route) + f"?start={JAN}&end={JAN}",
            "cookie": self.client.cookies["sessionid"].value,
            "chromium": shutil.which("chromium"),
            **options,
        }
        script = Path(__file__).resolve().parents[2] / "tests/browser/revenue_search.js"
        with patch("apps.analytics.revenue.timezone.localdate", return_value=JAN.replace(day=2)):
            result = subprocess.run(
                ["node", str(script)], text=True, capture_output=True, timeout=60,
                env=dict(os.environ, REVENUE_SEARCH_CONFIG=json.dumps(config)),
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
