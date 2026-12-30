"""Rest on a departure via Dudinka begins when the person actually leaves the hub."""
from datetime import timedelta
from io import BytesIO

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from . import test_housing as fixtures
from .departure_workflow import arrive_hub, leave_hub, update_hub
from .housing_views import movement_position_summary_data
from .models import CampStay, MovementReviewRequest
from .rotation import filter_rotation_rows, rotation_rows, status_indicator


class HubRestTests(TestCase):
    setUpTestData = classmethod(fixtures.HousingTests.setUpTestData.__func__)

    def setUp(self):
        self.today = timezone.localdate()
        self.stay.arrived_on = self.today - timedelta(days=5)
        self.stay.save()
        self.slot.pattern = None
        self.slot.construction_object = self.obj
        self.slot.assigned_from = self.stay.arrived_on
        self.slot.planning_position = self.position.planning_mapping.brigade
        self.slot.save()
        self.employee.zup_card = {'schedule': 'Вахта 1.1М (60х30)'}
        self.employee.save()
        self.route = MovementReviewRequest.objects.create(
            company=self.company, person=self.person, kind='DEPARTURE', from_camp=self.a,
            departure_destination='REST', status='PEREVAKHTA', movement_date=self.day,
            planning_position_name='Монтажник', position_name='Монтажник', construction_object=self.obj,
            base_city='Красноярск', phone='123', planned_hub_departure_date=self.day, hub_transport='SHIFT_BUS',
        )
        self.client.force_login(self.hr)

    def roster(self, day, on_rest):
        rows, _, stats = rotation_rows(self.company, [self.a], day)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats['rest'], on_rest)
        self.assertEqual(len(filter_rotation_rows(rows, state='MO')), on_rest)
        _, totals, _ = movement_position_summary_data(self.company, day, self.project.pk, self.a.pk)
        self.assertEqual(totals['on_rest'], on_rest)
        return rows[0]

    def test_waiting_days_survive_completion_and_rest_cycle_starts_at_actual_exit(self):
        arrival = self.today - timedelta(days=2)
        CampStay.objects.create(company=self.company, person=self.person, camp=self.a,
                                arrived_on=arrival-timedelta(days=20), departed_on=arrival-timedelta(days=10))
        self.assertEqual(self.roster(self.today, 0)['state'], 'MV')
        arrive_hub(self.admin, self.route, arrival)
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.departed_on, arrival)
        self.assertEqual(status_indicator(self.roster(arrival-timedelta(days=1), 0))[1], 'На вахте')
        update_hub(self.admin, self.route, tickets_ready=True, clearance_ready=True)
        for day in (arrival, self.day, self.today):
            row = self.roster(day, 0)
            self.assertEqual(status_indicator(row)[1], 'В ОП Дудинка')
            self.assertEqual(row['today_code'], 'ОП')
            self.assertEqual(row['state_since'], arrival)
            self.assertEqual(row['state_days'], (day - arrival).days + 1)
            self.assertFalse(row['actual_rest_started'])
            self.assertFalse(row['verified'])
            self.assertIsNone(row['planned_return'])
        leave_hub(self.admin, self.route, self.today)
        for day in (arrival, self.day):
            row = self.roster(day, 0)
            self.assertEqual(status_indicator(row)[1], 'В ОП Дудинка')
            self.assertEqual(row['today_code'], 'ОП')
        row = self.roster(self.today, 1)
        self.assertEqual((row['state_since'], row['state_days'], row['today_code']), (self.today, 1, 'МО'))
        self.assertEqual(row['last_departure'], arrival)
        self.assertEqual(row['planned_return'], self.today + timedelta(days=30))
        self.assertEqual(self.roster(self.today+timedelta(days=1), 1)['state_days'], 2)
        popup = self.client.get(reverse('personnel:individual_calendar', args=[self.person.pk]),
                                {'month': arrival.strftime('%Y-%m')}).json()
        self.assertEqual(popup['days'][arrival.day-1]['code'], 'ОП')

    def test_same_day_wait_is_visible_in_roster_and_export_until_exit(self):
        self.stay.arrived_on = self.today
        self.stay.save()
        arrive_hub(self.admin, self.route, self.today)
        self.assertEqual(self.roster(self.today, 0)['state_label'], 'В ОП Дудинка')
        response = self.client.get(reverse('personnel:housing_export'), {'camp': self.a.pk})
        sheet = load_workbook(BytesIO(response.content), read_only=True)['Данные']
        self.assertIn('В ОП Дудинка', [cell.value for cell in sheet[2]])
        update_hub(self.admin, self.route, tickets_ready=True, clearance_ready=True)
        leave_hub(self.admin, self.route, self.today)
        self.assertEqual(self.roster(self.today, 1)['today_code'], 'МО')

    def test_exit_before_hub_arrival_rejected_without_changing_status(self):
        arrive_hub(self.admin, self.route, self.today)
        update_hub(self.admin, self.route, tickets_ready=True, clearance_ready=True)
        with self.assertRaises(ValidationError):
            leave_hub(self.admin, self.route, self.day)
        self.route.refresh_from_db()
        self.assertEqual(self.route.status, 'AT_HUB')
        self.assertIsNone(self.route.hub_departed_on)

    def test_wait_without_cycle_does_not_count_as_rest_or_change_later_stays(self):
        self.employee.zup_card = {}
        self.employee.save()
        arrive_hub(self.admin, self.route, self.day)
        self.assertEqual(self.roster(self.today, 0)['state_label'], 'В ОП Дудинка')
        update_hub(self.admin, self.route, tickets_ready=True, clearance_ready=True)
        leave_hub(self.admin, self.route, self.today)
        self.assertEqual(self.roster(self.today, 1)['state_days'], 1)
        next_arrival = self.today + timedelta(days=14)
        CampStay.objects.create(company=self.company, person=self.person, camp=self.a, arrived_on=next_arrival)
        self.assertEqual(self.roster(next_arrival, 0)['state'], 'MV')
        self.assertEqual(self.roster(self.day, 0)['state_label'], 'В ОП Дудинка')

    def test_no_cycle_and_dismissal_do_not_create_rest(self):
        self.employee.zup_card = {}
        self.employee.save()
        self.route.departure_destination = 'DISMISSAL'
        self.route.save()
        arrive_hub(self.admin, self.route, self.day)
        update_hub(self.admin, self.route, tickets_ready=True, clearance_ready=True)
        leave_hub(self.admin, self.route, self.today)
        self.assertEqual(self.roster(self.day, 0)['state_label'], 'В ОП Дудинка')
        self.assertEqual(status_indicator(self.roster(self.today, 0))[1], 'Выезд с увольнением')
