from datetime import date

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Company, Role, UatVehicle, User
from apps.personnel.models import Camp
from apps.production.dispatch_models import EquipmentActivity
from apps.production.equipment_operations_models import EquipmentAssignment, EquipmentStateChange
from apps.production.models import EquipmentFact
from apps.production.transport_details_models import EquipmentDayDetails
from apps.production.transport_models import EquipmentCampStay, EquipmentDayRecord, EquipmentTransportControl
from apps.projects.models import ConstructionObject, Project

from .equipment_identity import change_plate, merge_equipment_units
from .models import Equipment, EquipmentPlateHistory, EquipmentType


class EquipmentIdentityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='История техники')
        cls.user = User.objects.create_user(username='fleet-admin', company=cls.company,
            role=Role.objects.get(code='ADMIN'))
        cls.kind = EquipmentType.objects.create(company=cls.company, name='Бульдозер')
        cls.project = Project.objects.create(company=cls.company, name='Проект')
        cls.object = ConstructionObject.objects.create(company=cls.company, project=cls.project, name='Объект')
        cls.camp = Camp.objects.create(company=cls.company, name='Вахтовый посёлок')

    def machine(self, plate, **extra):
        return Equipment.objects.create(company=self.company, type=self.kind,
            name='Komatsu D275', plate_number=plate, **extra)

    def test_change_plate_preserves_identity_and_uses_number_by_fact_date(self):
        machine = self.machine('0749', vin='VIN-SAME')
        fact = EquipmentActivity.objects.create(company=self.company, project=self.project,
            construction_object=self.object, equipment=machine, date=date(2026, 11, 1),
            activity='Работа на объекте')

        change_plate(self.user, machine, '3306', date(2026, 12, 1), 'Перерегистрация')
        machine.refresh_from_db();fact.refresh_from_db()
        self.assertEqual(machine.plate_number, '3306')
        self.assertEqual(fact.equipment, machine)
        self.assertEqual(machine.plate_on(date(2026, 11, 30)), '0749')
        self.assertEqual(machine.plate_on(date(2026, 12, 1)), '3306')
        self.assertEqual(list(machine.plate_history.values_list('plate_number', 'valid_from', 'valid_to')),
            [('3306', date(2026, 12, 1), None), ('0749', None, date(2026, 11, 30))])

        self.client.force_login(self.user)
        page = self.client.get(reverse('resources:equipment_unit_list'), {'q':'0749'})
        self.assertEqual([row.pk for row in page.context['units']], [machine.pk])

    def test_merge_moves_history_facts_assignments_uat_and_hides_duplicate(self):
        target = self.machine('3306', vin='VIN-SAME')
        source = self.machine('0749', vin='VIN-SAME', inventory_number='INV-1')
        UatVehicle.objects.create(company=self.company, source_id='NEW', name='3306', vin='VIN-SAME',
            equipment=target, match_status='MATCHED')
        old_uat = UatVehicle.objects.create(company=self.company, source_id='OLD', name='0749', vin='VIN-SAME',
            equipment=source, match_status='MATCHED')
        activity = EquipmentActivity.objects.create(company=self.company, project=self.project,
            construction_object=self.object, equipment=source, date=date(2026, 11, 1), activity='Работа')
        assignment = EquipmentAssignment.objects.create(company=self.company, equipment=source,
            construction_object=self.object, start_date=date(2026, 10, 1), end_date=date(2026, 11, 30),
            activity='Назначение', general=True, created_by=self.user)
        state = EquipmentStateChange.objects.create(company=self.company, equipment=source,
            assignment=assignment, effective_date=date(2026, 10, 1), state='WORKING', recorded_by=self.user)
        stay = EquipmentCampStay.objects.create(company=self.company, equipment=source,
            camp=self.camp, arrived_on=date(2026, 10, 1))
        day = EquipmentDayRecord.objects.create(company=self.company, equipment=source, camp=self.camp,
            date=date(2026, 11, 1), status='WORKED', project=self.project, construction_object=self.object,
            activity=activity, recorded_by=self.user)
        details = EquipmentDayDetails.objects.create(company=self.company, equipment=source,
            camp=self.camp, date=date(2026, 11, 1), repair_status='В работе', recorded_by=self.user)
        summary = EquipmentFact.objects.create(company=self.company, project=self.project,
            construction_object=self.object, equipment=source, date=date(2026, 11, 1),
            equipment_type=self.kind, equipment_number='0749', actual_count=1)
        control = EquipmentTransportControl.objects.create(company=self.company, equipment=source)

        merge_equipment_units(self.user, target, source, date(2026, 12, 1), 'Смена госномера')

        source.refresh_from_db();target.refresh_from_db();old_uat.refresh_from_db()
        self.assertEqual(source.merged_into, target)
        self.assertFalse(source.is_active)
        self.assertEqual(source.plate_number, '')
        self.assertEqual(target.inventory_number, 'INV-1')
        self.assertEqual(old_uat.equipment, target)
        for row in (activity, assignment, state, stay, day, details, summary, control):
            row.refresh_from_db()
            self.assertEqual(row.equipment_id, target.pk)
        self.assertEqual(summary.equipment_number, '0749')
        self.assertEqual(target.plate_on(date(2026, 11, 30)), '0749')
        self.assertEqual(target.plate_on(date(2026, 12, 1)), '3306')
        self.assertFalse(Equipment.objects.filter(company=self.company, merged_into__isnull=True, pk=source.pk).exists())

        self.client.force_login(self.user)
        response = self.client.get(reverse('resources:equipment_unit_detail', args=[source.pk]))
        self.assertRedirects(response, reverse('resources:equipment_unit_detail', args=[target.pk]))
        card = self.client.get(reverse('resources:equipment_unit_detail', args=[target.pk]))
        self.assertContains(card, 'История госномеров')
        self.assertContains(card, '0749')
        self.assertContains(card, '3306')
        page = self.client.get(reverse('resources:equipment_unit_list'), {'q':'0749'})
        self.assertEqual([row.pk for row in page.context['units']], [target.pk])

    def test_merge_stops_atomically_when_same_day_fact_conflicts(self):
        target = self.machine('3306', vin='VIN-SAME')
        source = self.machine('0749', vin='VIN-SAME')
        for machine in (target, source):
            EquipmentDayRecord.objects.create(company=self.company, equipment=machine, camp=self.camp,
                date=date(2026, 11, 1), status='IDLE', project=self.project, recorded_by=self.user)
        with self.assertRaisesMessage(ValidationError, 'работа техники'):
            merge_equipment_units(self.user, target, source, date(2026, 12, 1), 'Смена госномера')
        source.refresh_from_db()
        self.assertIsNone(source.merged_into_id)
        self.assertEqual(source.plate_number, '0749')
        self.assertFalse(EquipmentPlateHistory.objects.filter(equipment=target).exists())

    def test_manual_uat_mapping_allows_old_and_new_source_for_one_machine(self):
        machine = self.machine('3306', vin='VIN-SAME')
        first = UatVehicle.objects.create(company=self.company, source_id='OLD', name='0749')
        second = UatVehicle.objects.create(company=self.company, source_id='NEW', name='3306')
        self.client.force_login(self.user)
        url = reverse('accounts:uat_vehicles')
        for row in (first, second):
            response = self.client.post(url, {'source':row.pk, 'equipment':machine.pk})
            self.assertEqual(response.status_code, 302)
        self.assertEqual(UatVehicle.objects.filter(equipment=machine).count(), 2)

    def test_old_and_new_uat_references_auto_match_the_same_vin(self):
        from apps.accounts.uat_sync import auto_match_vehicles_by_vin
        machine = self.machine('3306', vin='VIN-SAME')
        UatVehicle.objects.create(company=self.company, source_id='OLD', name='0749', vin='VIN SAME')
        UatVehicle.objects.create(company=self.company, source_id='NEW', name='3306', vin='vin-same')
        self.assertEqual(auto_match_vehicles_by_vin(self.company), 2)
        self.assertEqual(set(UatVehicle.objects.values_list('equipment_id', flat=True)), {machine.pk})
