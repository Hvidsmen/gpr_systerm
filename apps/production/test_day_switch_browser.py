import json
import os
import shutil
import subprocess
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import skipUnless

from django.contrib.staticfiles.testing import StaticLiveServerTestCase

from apps.planning.models import DailySchedule
from . import test_external_fact as fixtures
from .models import DailyFact, LaborFact, EquipmentFact, FactSectionDay
from .test_planner_observer_fact import PlannerFactSetup


@skipUnless(os.environ.get('DAY_SWITCH_BROWSER_TESTS') == '1', 'Optional production day switching in Chromium')
class DaySwitchBrowserTests(PlannerFactSetup, StaticLiveServerTestCase):
    serialized_rollback = True

    def test_calendar_saves_original_day_and_rejected_switch_keeps_edits(self):
        fixtures.ExternalFactTests.setUpTestData.__func__(type(self))
        today = self.day + timedelta(days=1)
        # Yesterday and today may belong to separate monthly schedules.
        for month in {self.day.replace(day=1), today.replace(day=1)}:
            schedule, _ = DailySchedule.objects.get_or_create(
                company=self.company, construction_object=self.obj, month=month,
                defaults=dict(revision=1, status='APPLIED', created_by=self.users['ADMIN']),
            )
            rows = [dict(date=str(day), item_id=None, quantity='1.000000')
                    for day in (self.day, today) if day.replace(day=1) == month]
            schedule.entries.update_or_create(
                key=f'work:{self.work.pk}', defaults=dict(kind='work', label=self.work.name,
                    metadata={'id': self.work.pk, 'kind': 'SIMPLE'}, rows=rows),
            )

        self.login('PLANNER', 'OBSERVER')
        config = {
            'base': self.live_server_url, 'chromium': shutil.which('chromium'),
            'cookie': self.client.cookies['sessionid'].value,
            'path': f'{self.url}?construction_object={self.obj.pk}&date={self.day}&section=works',
            'yesterday': str(self.day), 'today': str(today),
            'position': self.brigade.pk, 'equipment': self.type.pk,
        }
        script = Path(__file__).resolve().parents[2] / 'tests/browser/day_switch.js'
        result = subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=100,
                                env=dict(os.environ, DAY_SWITCH_CONFIG=json.dumps(config)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        facts = DailyFact.objects.filter(project_work=self.work).order_by('date')
        self.assertEqual(list(facts.values_list('date', 'actual_quantity', 'smg_plan_quantity')),
                         [(self.day, 19, 1), (today, Decimal('19.124'), 1)])
        self.assertEqual(LaborFact.objects.values_list('date', 'actual_workers').get(), (today, 4))
        self.assertEqual(EquipmentFact.objects.values_list('date', 'actual_count').get(), (self.day, 3))
        self.assertFalse(FactSectionDay.objects.filter(section__in=['labor', 'mechanization'],
                                                       confirmed_at__isnull=False).exists())
