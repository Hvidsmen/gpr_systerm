from datetime import datetime, time, timezone as dt_timezone
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.production.models import EquipmentFact
from apps.production.transport_details_models import EquipmentDayDetails
from apps.personnel.models import Camp, CampObjectLink
from apps.projects.forms import ConstructionObjectForm
from apps.projects.models import ConstructionObject, Project
from apps.resources.models import Employee, Equipment, EquipmentType

from .models import (
    Company, OneCConnection, OneCDiagnosticRun, Role, UatDepartment,
    UatRepairSheet, UatVehicle, UatWaybill, User,
)
from .uat_sync import (
    apply_uat_report, auto_match_vehicles_by_vin, next_scheduled_slot,
    rebuild_facts, scheduled_slot,
)


@override_settings(UAT_DATABASE='uat01_ivanov', TIME_ZONE='Europe/Moscow')
class UatSynchronizationTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name='UAT sync')
        self.role, _ = Role.objects.get_or_create(code='ADMIN', defaults={'name': 'Admin'})
        self.admin = User.objects.create_user(
            username='uat-sync-admin', company=self.company, role=self.role,
        )
        self.connection = OneCConnection.objects.create(
            company=self.company, server='msk-db', database='zup',
        )
        self.run = OneCDiagnosticRun.objects.create(
            connection=self.connection, created_by=self.admin, server='msk-db',
            database='uat01_ivanov', status='RUNNING', report={'uat_import': True},
        )
        self.project = Project.objects.create(company=self.company, name='КТП')
        self.obj = ConstructionObject.objects.create(
            company=self.company, project=self.project, name='КТП-1 Нефтепровод',
        )
        self.camp = Camp.objects.create(company=self.company, name='ВЖГ КТП-1')
        CampObjectLink.objects.create(company=self.company,camp=self.camp,construction_object=self.obj)
        self.kind = EquipmentType.objects.create(
            company=self.company, name='Самосвал', brand_model='Камаз',
        )
        self.machine = Equipment.objects.create(
            company=self.company, type=self.kind, name='Камаз 6520',
            plate_number='А090АА00', vin='VIN-EXACT-001', inventory_number='GAR-1',
        )
        self.driver = Employee.objects.create(
            company=self.company, zup_ref='1' * 32, zup_full_name='Иванов Иван Иванович',
            employee_number='000123', is_active=True,
        )

    def report(self):
        return {
            'uat_import': True, 'from_date': '2026-11-13', 'to_date': '2026-11-20',
            'vehicles': [
                {'source_id': 'V1', 'name': 'Камаз УАТ', 'plate': 'A090AA00', 'vin': 'VIN EXACT 001', 'garage_number': 'GAR-1'},
                {'source_id': 'V2', 'name': 'Новая машина', 'plate': 'М777ММ77', 'vin': 'NEW-VIN-2', 'garage_number': 'NEW-2'},
            ],
            'departments': [{'source_id': 'D1', 'code': '001', 'name': 'УМиТ КТП-1'}],
            'waybills': [{
                'source_id': 'W1', 'number': 'PL-1', 'document_date': '2026-11-20', 'posted': 1,
                'vehicle_ref': 'V1', 'vehicle': 'Камаз УАТ', 'plate': 'A090AA00',
                'driver_1_ref': 'DR1', 'driver_1_number': '000123', 'driver_1': 'Иванов Иван Иванович',
                'driver_2_ref': 'DR2', 'driver_2_number': '999', 'driver_2': 'Неизвестный Водитель',
                'department_ref': 'D1', 'department': 'УМиТ КТП-1',
                'object_grandparent': 'Проект Ямал', 'object_parent': 'Участок КТП',
                'construction_object': 'Мостовые переходы',
            }],
            'waybill_tasks': [{
                'parent_id': 'W1', 'line_number': 1, 'department_ref': 'D1',
                'department': 'УМиТ КТП-1', 'object_grandparent': 'Проект Ямал',
                'object_parent': 'Участок КТП', 'construction_object': 'Мостовые переходы',
                'hours': '7.125', 'trips': 2, 'loaded_km': 10, 'empty_km': 4, 'tonnes': 15,
            }],
            'repair_sheets': [{
                'source_id': 'R1', 'number': 'RL-1', 'document_date': '2026-11-20',
                'posted': 1, 'completed': 0, 'vehicle_ref': 'V2', 'vehicle': 'Новая машина',
                'department_ref': 'D1', 'department': 'УМиТ КТП-1', 'service_kind': 'ТО-1',
            }],
            'repair_works': [{'parent_id': 'R1', 'work': 'Замена масла'}],
            'repair_materials': [], 'repair_executors': [],
        }

    def test_snapshot_matches_creates_and_builds_fact_idempotently(self):
        result = apply_uat_report(self.run, self.report())
        matched = UatVehicle.objects.get(source_id='V1')
        created = UatVehicle.objects.get(source_id='V2')
        self.assertEqual((matched.equipment, matched.match_basis), (self.machine, 'VIN'))
        self.assertEqual(created.match_status, 'CREATED')
        self.assertEqual(created.equipment.type.name, 'Не классифицировано — УАТ')
        bill = UatWaybill.objects.get(source_id='W1')
        self.assertEqual((bill.driver_1, bill.driver_1_status), (self.driver, 'MATCHED'))
        self.assertEqual((bill.driver_2, bill.driver_2_status), (None, 'NOT_FOUND'))
        self.assertEqual(bill.fact_status, 'PENDING')
        self.assertEqual(result['pending'], 1)
        department = UatDepartment.objects.get(source_id='D1')
        department.construction_object = self.obj
        department.save(update_fields=['construction_object'])
        rebuild_facts(self.company)
        bill.refresh_from_db()
        self.assertEqual(bill.fact_status, 'PENDING')
        self.assertIn('местонахождением', bill.fact_message)
        self.assertFalse(EquipmentFact.objects.exists())
        department.camp = self.camp
        department.save(update_fields=['camp'])
        rebuild_facts(self.company)
        bill.refresh_from_db()
        details=EquipmentDayDetails.objects.get(equipment=self.machine,date='2026-11-20')
        self.assertEqual(details.shift_one_employee,self.driver)
        self.assertEqual(details.source_details['uat_shift_one'],'Иванов Иван Иванович')
        self.assertIn('Сотрудник не найден',details.source_details['uat_shift_two'])
        fact = EquipmentFact.objects.get()
        self.assertEqual(bill.fact_status, 'CREATED')
        self.assertEqual(fact.machine_hours, Decimal('7.13'))
        self.assertIn('Иванов Иван', fact.comment)
        apply_uat_report(self.run, self.report())
        self.assertEqual(UatWaybill.objects.count(), 1)
        self.assertEqual(UatRepairSheet.objects.count(), 1)
        self.assertEqual(UatVehicle.objects.count(), 2)
        self.assertEqual(EquipmentFact.objects.count(), 1)
        limited = self.report()
        limited.update({'limited': True, 'waybills': [], 'waybill_tasks': [], 'repair_sheets': []})
        apply_uat_report(self.run, limited)
        self.assertTrue(UatWaybill.objects.get(source_id='W1').is_active)
        self.assertTrue(UatRepairSheet.objects.get(source_id='R1').is_active)

    def test_vin_match_is_saved_automatically_and_manual_mapping_is_preserved(self):
        automatic = UatVehicle.objects.create(
            company=self.company, source_id='AUTO', name='Техника УАТ',
            vin='vin exact 001', match_status='UNMATCHED',
        )
        self.assertEqual(auto_match_vehicles_by_vin(self.company), 1)
        automatic.refresh_from_db()
        self.assertEqual(
            (automatic.equipment, automatic.match_status, automatic.match_basis),
            (self.machine, 'MATCHED', 'VIN'),
        )

        other = Equipment.objects.create(
            company=self.company, type=self.kind, name='Другая машина',
            plate_number='В111ВВ00', vin='OTHER-VIN',
        )
        automatic.equipment = other
        automatic.match_status = 'MATCHED'
        automatic.match_basis = 'MANUAL'
        automatic.save(update_fields=['equipment', 'match_status', 'match_basis'])
        self.assertEqual(auto_match_vehicles_by_vin(self.company), 0)
        automatic.refresh_from_db()
        self.assertEqual((automatic.equipment, automatic.match_basis), (other, 'MANUAL'))

    def test_created_uat_placeholder_is_replaced_by_real_portal_vehicle_with_same_vin(self):
        report = self.report()
        report['vehicles'] = [{
            'source_id': 'V3', 'name': 'Техника УАТ', 'plate': '',
            'vin': 'REPLACE-ME-001', 'garage_number': '',
        }]
        report['waybills'] = []
        report['waybill_tasks'] = []
        report['repair_sheets'] = []
        apply_uat_report(self.run, report)
        source = UatVehicle.objects.get(source_id='V3')
        placeholder = source.equipment
        self.assertEqual(source.match_status, 'CREATED')

        real = Equipment.objects.create(
            company=self.company, type=self.kind, name='Настоящая техника портала',
            plate_number='С222СС00', vin='REPLACE ME 001',
        )
        self.assertEqual(auto_match_vehicles_by_vin(self.company), 1)
        source.refresh_from_db()
        self.assertEqual((source.equipment, source.match_status, source.match_basis), (real, 'MATCHED', 'VIN'))
        self.assertNotEqual(source.equipment, placeholder)

    def test_vehicle_mapping_page_saves_existing_unique_vin_match(self):
        source = UatVehicle.objects.create(
            company=self.company, source_id='PAGE', name='Техника со страницы',
            vin='VIN EXACT 001', match_status='UNMATCHED',
        )
        self.client.force_login(self.admin)
        response = self.client.get(reverse('accounts:uat_vehicles'))
        self.assertEqual(response.status_code, 200)
        source.refresh_from_db()
        self.assertEqual((source.equipment, source.match_basis), (self.machine, 'VIN'))
        self.assertContains(response, 'Сохранено автоматически по VIN')

    def test_manual_fact_is_not_overwritten(self):
        apply_uat_report(self.run, self.report())
        department = UatDepartment.objects.get(source_id='D1')
        department.construction_object = self.obj
        department.camp = self.camp
        department.save(update_fields=['construction_object', 'camp'])
        EquipmentFact.objects.create(
            company=self.company, construction_object=self.obj, date='2026-11-20',
            equipment_type=self.kind, equipment_number='А090АА00', planned_count=0,
            actual_count=1, machine_hours=Decimal('3.00'), comment='Ручной факт',
        )
        rebuild_facts(self.company)
        bill = UatWaybill.objects.get(source_id='W1')
        self.assertEqual(bill.fact_status, 'CONFLICT')
        self.assertEqual(EquipmentFact.objects.get().comment, 'Ручной факт')

    def test_transport_fact_opens_its_exact_uat_waybill(self):
        apply_uat_report(self.run, self.report())
        department = UatDepartment.objects.get(source_id='D1')
        department.construction_object = self.obj;department.camp = self.camp
        department.save(update_fields=['construction_object','camp'])
        rebuild_facts(self.company)
        bill=UatWaybill.objects.get(source_id='W1')
        # Existing UAT facts created before driver projection still display the
        # matched driver immediately; the next synchronization persists it.
        EquipmentDayDetails.objects.all().delete()
        self.client.force_login(self.admin)
        page=self.client.get(reverse('production:transport_board'),{
            'construction_object':self.obj.pk,'camp':self.camp.pk,'date':'2026-11-20',
        })
        self.assertEqual(page.status_code,200)
        self.assertEqual(str(page.context['rows'][0]['details_form']['shift_one_employee'].value()),str(self.driver.pk))
        link=page.context['rows'][0]['uat_waybills'][0]
        self.assertEqual(link['number'],'PL-1')
        self.assertIn(f'focus={bill.pk}',link['url'])
        self.assertContains(page,'Открыть путевой лист №PL-1')
        focused=self.client.get(reverse('accounts:uat_waybills'),{'focus':bill.pk})
        self.assertEqual(focused.context['page'].paginator.count,1)
        self.assertEqual(focused.context['focus'],bill.pk)
        self.assertContains(focused,f'id="uat-waybill-{bill.pk}" open')

    def test_construction_object_form_assigns_many_departments(self):
        first = UatDepartment.objects.create(company=self.company, source_id='D1', name='Первое')
        second = UatDepartment.objects.create(company=self.company, source_id='D2', name='Второе')
        form = ConstructionObjectForm(
            data={'name': self.obj.name, 'parent': '', 'uat_departments': [first.pk, second.pk]},
            instance=self.obj,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(set(self.obj.uat_departments.values_list('pk', flat=True)), {first.pk, second.pk})

    def test_pages_are_searchable_and_readable_by_mechanization_dispatcher(self):
        apply_uat_report(self.run, self.report())
        self.client.force_login(self.admin)
        response = self.client.get(reverse('accounts:uat_waybills'), {'q': 'PL-1', 'from': '2026-11-01', 'to': '2026-11-30'})
        self.assertContains(response, 'PL-1')
        self.assertContains(response, 'Сотрудник не найден')
        department = UatDepartment.objects.get(source_id='D1')
        mapping_url = reverse('accounts:uat_departments') + f'?focus={department.pk}#uat-department-{department.pk}'
        self.assertContains(response, mapping_url)
        focused = self.client.get(reverse('accounts:uat_departments'), {'focus': department.pk})
        self.assertEqual(focused.context['page'].paginator.count, 1)
        self.assertContains(focused, 'Открыто подразделение из документа УАТ')
        saved = self.client.post(reverse('accounts:uat_departments'), {
            'source': department.pk,
            'construction_object': self.obj.pk,
            'camp': self.camp.pk,
        })
        self.assertRedirects(saved, mapping_url, fetch_redirect_response=False)
        department.refresh_from_db()
        self.assertEqual((department.construction_object, department.camp), (self.obj, self.camp))
        self.assertContains(self.client.get(reverse('accounts:uat_repairs'), {'q': 'RL-1', 'from': '2026-11-01', 'to': '2026-11-30'}), 'RL-1')
        self.assertContains(self.client.get(reverse('accounts:uat_journal')), 'Следующий запуск')
        dispatcher_role, _ = Role.objects.get_or_create(code='MECHANIZATION_DISPATCHER', defaults={'name': 'Механизация'})
        self.admin.role = dispatcher_role
        self.admin.save(update_fields=['role'])
        self.assertEqual(self.client.get(reverse('accounts:uat_waybills')).status_code, 200)
        source = UatVehicle.objects.create(
            company=self.company, source_id='MANUAL-DISPATCHER', name='Ручное сопоставление',
            match_status='UNMATCHED',
        )
        target = Equipment.objects.create(
            company=self.company, type=self.kind, name='Техника для диспетчера',
            plate_number='Т111ТТ00', vin='MANUAL-DISPATCHER-VIN',
        )
        vehicle_page = self.client.get(reverse('accounts:uat_vehicles'), {'q':'Ручное сопоставление'})
        self.assertEqual(vehicle_page.status_code, 200)
        self.assertTrue(vehicle_page.context['can_map'])
        self.assertContains(vehicle_page, 'Сохранить')
        saved_vehicle = self.client.post(reverse('accounts:uat_vehicles'), {
            'source': source.pk, 'equipment': target.pk,
        })
        self.assertRedirects(saved_vehicle, reverse('accounts:uat_vehicles'))
        source.refresh_from_db()
        self.assertEqual((source.equipment, source.match_status, source.match_basis),
            (target, 'MATCHED', 'MANUAL'))
        department_page = self.client.get(reverse('accounts:uat_departments'), {'focus':department.pk})
        self.assertEqual(department_page.status_code, 200)
        self.assertTrue(department_page.context['can_map'])
        saved_department = self.client.post(reverse('accounts:uat_departments'), {
            'source': department.pk, 'project': self.project.pk,
            'construction_object': self.obj.pk, 'camp': self.camp.pk,
        })
        self.assertRedirects(saved_department, mapping_url, fetch_redirect_response=False)
        journal = self.client.get(reverse('accounts:uat_journal'))
        self.assertEqual(journal.status_code, 200)
        self.assertTrue(journal.context['can_manage'])
        self.assertContains(journal, 'Сохранить расписание')
        scheduled = self.client.post(reverse('accounts:uat_journal'), {
            'action': 'schedule', 'enabled': 'on', 'time': '02:30', 'lookback': '14',
        })
        self.assertRedirects(scheduled, reverse('accounts:uat_journal'))
        self.connection.refresh_from_db()
        self.assertEqual((self.connection.uat_sync_enabled, self.connection.uat_sync_time,
                          self.connection.uat_sync_lookback_days), (True, time(2, 30), 14))
        self.assertEqual(self.client.get(reverse('accounts:uat')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounts:uat_status')).status_code, 403)
        self.assertEqual(self.client.get(reverse('resources:equipment_unit_create')).status_code, 200)
        self.assertEqual(self.client.get(reverse('resources:equipment_type_create')).status_code, 200)

        planner_role, _ = Role.objects.get_or_create(code='PLANNER', defaults={'name': 'Планировщик'})
        self.admin.role = planner_role
        self.admin.save(update_fields=['role'])
        self.assertEqual(self.client.post(reverse('accounts:uat_vehicles'), {
            'source': source.pk, 'equipment': '',
        }).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounts:uat_departments'), {
            'source': department.pk, 'project': self.project.pk,
            'construction_object': self.obj.pk, 'camp': self.camp.pk,
        }).status_code, 403)

    def test_waybills_can_be_filtered_by_header_or_task_department(self):
        apply_uat_report(self.run, self.report())
        first = UatDepartment.objects.get(source_id='D1')
        second = UatDepartment.objects.create(
            company=self.company, source_id='D2', code='002', name='УМиТ КТП-2',
        )
        bill = UatWaybill.objects.get(source_id='W1')
        bill.tasks.update(department=second, department_name=second.name)
        UatWaybill.objects.create(
            company=self.company, source_id='W2', number='PL-2',
            document_date='2026-11-20', department=first, department_name=first.name,
        )
        self.client.force_login(self.admin)
        url = reverse('accounts:uat_waybills')
        period = {'from': '2026-11-01', 'to': '2026-11-30'}
        by_task = self.client.get(url, {**period, 'department': second.pk})
        self.assertEqual(by_task.context['page'].paginator.count, 1)
        self.assertContains(by_task, 'PL-1')
        self.assertNotContains(by_task, 'PL-2')
        self.assertContains(by_task, f'value="{second.pk}" selected')
        by_header = self.client.get(url, {**period, 'department': first.pk})
        self.assertEqual(by_header.context['page'].paginator.count, 2)
        self.assertContains(by_header, 'PL-1')
        self.assertContains(by_header, 'PL-2')
        unfiltered = self.client.get(url, period)
        self.assertContains(unfiltered, f'value="{first.pk}"')
        self.assertContains(unfiltered, f'value="{second.pk}"')

    def test_daily_clock_uses_moscow_time(self):
        self.connection.uat_sync_time = time(1, 0)
        now = datetime(2026, 11, 20, 0, 30, tzinfo=dt_timezone.utc)
        self.assertEqual(scheduled_slot(self.connection, now).isoformat(), '2026-11-20T01:00:00+03:00')
        self.assertEqual(next_scheduled_slot(self.connection, now).isoformat(), '2026-11-21T01:00:00+03:00')

    def _import_summary_after_waybill(self, *, queued=False, **overrides):
        from apps.resources.test_transport_import import TransportImportTests, upload
        from apps.resources import transport_import
        apply_uat_report(self.run, self.report())
        department = UatDepartment.objects.get(source_id='D1')
        department.construction_object = self.obj
        department.camp = self.camp
        department.save()
        rebuild_facts(self.company)
        day = self.machine.transport_days.get().date
        data = dict(vin=self.machine.vin, plate=self.machine.plate_number,
                    inventory=self.machine.inventory_number, shift_one='', shift_two='')
        data.update(overrides)
        batch = transport_import.preview(self.admin, [upload([TransportImportTests.row(self, **data)])], day)
        if queued:
            batch.rows.update(status='PENDING', error='За этот день техника уже внесена в прежней форме факта.')
        transport_import.apply(self.admin, batch)
        return batch.rows.get()

    def test_summary_after_waybill_preserves_hours_and_driver(self):
        from apps.production.models import EquipmentActivity
        row = self._import_summary_after_waybill()
        self.assertEqual(row.status, 'APPLIED', row.error)
        record = self.machine.transport_days.get()
        self.assertEqual(record.allocations.get().source_kind, 'UAT')
        self.assertEqual(EquipmentActivity.objects.get(equipment=self.machine).machine_hours, Decimal('7.125'))
        self.assertEqual(EquipmentFact.objects.filter(equipment=self.machine).count(), 1)
        details = self.machine.daily_details.get()
        self.assertEqual(details.shift_one_employee, self.driver)
        self.assertEqual(details.source_details['uat_shift_one'], self.driver.display_name)
        self.assertEqual(details.defects, 'Неисправность')

    def test_summary_conflicting_with_waybill_is_not_applied(self):
        row = self._import_summary_after_waybill(repair_status='В простое')
        self.assertEqual(row.status, 'PENDING')
        self.assertIn('УАТ', row.error)
        self.assertEqual(self.machine.transport_days.get().status, 'WORKED')
        self.assertFalse(self.machine.daily_details.get().defects)

    def test_summary_retry_after_waybill_does_not_duplicate_work(self):
        from apps.resources.transport_import import retry_pending
        row = self._import_summary_after_waybill(queued=True)
        self.assertEqual(row.status, 'PENDING')
        self.assertEqual(retry_pending(self.admin), 1)
        self.assertEqual(retry_pending(self.admin), 0)
        row.refresh_from_db()
        self.assertEqual(row.status, 'APPLIED')
        self.assertEqual(self.machine.transport_days.get().allocations.count(), 1)

    def test_summary_different_waybill_camp_requires_review(self):
        row = self._import_summary_after_waybill(site='Другой участок')
        self.assertEqual(row.status, 'PENDING')
        self.assertIn('Местонахождение', row.error)
        self.assertEqual(self.machine.transport_days.get().camp, self.camp)
        self.assertFalse(self.machine.daily_details.get().defects)
