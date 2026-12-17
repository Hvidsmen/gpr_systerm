from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from . import housing
from .departure_workflow import arrive_camp
from .models import MovementReviewRequest, StaffingSlot
from .plan_assignments import save_assignment


class ArrivalAssignmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from .test_housing import HousingTests
        HousingTests.setUpTestData.__func__(cls)
        cls.role = cls.position.planning_mapping.brigade

    def setUp(self):
        self.client.force_login(self.hr)
        self.today = timezone.localdate()
        self.slots = self.second_person.assignments.filter(planning_position__isnull=False)

    def single(self):
        self.a.object_links.filter(construction_object=self.obj2).delete()

    def arrive(self):
        housing.move(self.hr, 'ARRIVAL', self.a, self.today, [], employees=[self.second_employee], setup_direct=True)
        return self.second_person.stays.get()

    def test_request_only_assigns_at_final_arrival(self):
        self.single()
        housing.request_moves(self.hr, 'ARRIVAL', self.a, self.today, [self.second_person])
        self.assertFalse(self.slots.exists())
        request = MovementReviewRequest.objects.get(person=self.second_person)
        request.status = 'EN_ROUTE'
        request.hub_departed_on = self.today
        request.save()
        arrive_camp(self.hr, request, self.today)
        row = self.slots.get()
        self.assertEqual((row.assigned_from, row.construction_object, row.housing_camp, row.planning_position),
                         (self.today, self.obj, self.a, self.role))
        self.assertEqual(row.assigned_by, self.hr)
        self.assertEqual(self.second_person.stays.count(), 1)

    def test_choose_only_linked_object_without_second_fact(self):
        stay = self.arrive()
        self.assertFalse(self.slots.exists())
        url = reverse('personnel:plan_assignment_create') + f'?arrival={stay.pk}'
        self.assertContains(self.client.get(url), 'Привязка после заезда')
        data = dict(planning_position=self.role.pk, construction_object=self.obj3.pk)
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertFalse(self.slots.exists())
        data['construction_object'] = self.obj2.pk
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.slots.get().construction_object, self.obj2)
        self.assertEqual(self.second_person.stays.count(), 1)

    def test_preserves_current_assignment(self):
        existing = save_assignment(self.hr, dict(employee=self.second_employee, housing_camp=self.b,
            planning_position=self.role, construction_object=self.obj3, assigned_from=self.day))
        self.single()
        self.arrive()
        self.assertEqual(self.slots.get().pk, existing.pk)
        self.assertEqual(self.slots.get().construction_object, self.obj3)

    def test_respects_next_assignment(self):
        future = self.today + timedelta(days=4)
        save_assignment(self.hr, dict(employee=self.second_employee, housing_camp=self.b,
            planning_position=self.role, construction_object=self.obj3, assigned_from=future))
        self.single()
        self.arrive()
        self.assertEqual(self.slots.get(assigned_from=self.today).assigned_until, future - timedelta(days=1))

    def test_exact_zup_name_and_personal_schedule(self):
        self.single()
        self.second_employee.position = None
        self.second_employee.zup_position_name = '  МОНТАЖНИК '
        self.second_employee.save()
        schedule = StaffingSlot.objects.create(company=self.company, group=self.group, person=self.second_person,
                                                pattern=self.pattern)
        self.arrive()
        self.second_person.refresh_from_db()
        self.assertEqual(self.second_person.schedule_slot, schedule)
        self.assertEqual(self.slots.get().planning_position, self.role)

    def test_unknown_position_does_not_create_role_or_block_arrival(self):
        self.single()
        self.second_employee.position = None
        self.second_employee.zup_position_name = 'Нет соответствия'
        self.second_employee.save()
        self.arrive()
        self.assertFalse(self.slots.exists())

    def test_direct_fact_prompts_dispatcher_for_choice(self):
        url = reverse('personnel:movements')
        page = self.client.get(url, {'camp': self.a.pk})
        response = self.client.post(url, {
            'workflow_action': 'move', 'direct_fact': 'on', 'kind': 'ARRIVAL', 'camp': self.a.pk,
            'date': self.today, 'employees': [self.second_employee.pk],
            'snapshot': page.context['form'].initial['snapshot'],
        }, follow=True)
        stay = self.second_person.stays.get()
        link = reverse('personnel:plan_assignment_create') + f'?arrival={stay.pk}'
        self.assertContains(response, f'href="{link}"')
        self.assertContains(self.client.get(reverse('personnel:housing'), {'camp': self.a.pk}), link)

    def test_duplicate_role_names_require_choice(self):
        from apps.resources.models import Brigade
        self.single()
        Brigade.objects.create(company=self.company, name='МОНТАЖНИК', staffing_current=True)
        self.second_employee.position = None
        self.second_employee.zup_position_name = 'Монтажник'
        self.second_employee.save()
        self.arrive()
        self.assertFalse(self.slots.exists())
