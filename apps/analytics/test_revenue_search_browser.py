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
        self.client.force_login(self.planner)
        config = {
            "base": self.live_server_url,
            "report": reverse("dashboard:revenue") + f"?start={JAN}&end={JAN}",
            "cookie": self.client.cookies["sessionid"].value,
            "chromium": shutil.which("chromium"),
        }
        script = Path(__file__).resolve().parents[2] / "tests/browser/revenue_search.js"
        with patch("apps.analytics.revenue.timezone.localdate", return_value=JAN.replace(day=2)):
            result = subprocess.run(
                ["node", str(script)], text=True, capture_output=True, timeout=60,
                env=dict(os.environ, REVENUE_SEARCH_CONFIG=json.dumps(config)),
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
