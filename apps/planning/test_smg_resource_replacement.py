from datetime import timedelta
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import load_workbook

from apps.accounts.models import Role
from apps.production.dispatch_models import EmployeeActivity
from apps.production.models import DailyFact, EquipmentFact, FactRevision, LaborFact
from apps.projects.models import ConstructionObject
from apps.resources.models import Brigade, Employee, EquipmentType
from core.models import OpenFactPeriod
from . import test_smg_fact_period as fixtures
from .test_meeting_import import FEB, JAN, upload


NO_COLUMN = JAN.replace(day=17)


def workbook_file(book):
    content = BytesIO()
    book.save(content)
    return SimpleUploadedFile("corrected.xlsx", content.getvalue())


def corrected_book(*blank_cells):
    book = load_workbook(upload(work_names=[("Simple", "m", 2)]))
    for cell in blank_cells:
        book.active[cell] = None
    return workbook_file(book)


class MeetingResourceReplacementTests(TestCase):
    setUpTestData = classmethod(fixtures.MeetingFactPeriodTests.setUpTestData.__func__)
    preview = fixtures.MeetingFactPeriodTests.preview

    def setUp(self):
        self.client.force_login(self.admin)
        self.scope = dict(company=self.company, construction_object=self.obj)
        self.other_position = Brigade.objects.create(company=self.company, code="other", name="Геодезист")
        self.other_type = EquipmentType.objects.create(company=self.company, name="Буровая установка")

    def labor(self, day, position=None):
        return LaborFact.objects.create(
            **self.scope, date=day, brigade=position or self.brigade, actual_workers=11, comment="Вручную",
        )

    def machine(self, day, equipment_type=None, **kwargs):
        return EquipmentFact.objects.create(
            **self.scope, date=day, equipment_type=equipment_type or self.equipment, actual_count=7, **kwargs,
        )

    def replacement(self, data, action="apply"):
        page = self.client.post(self.url, {**data, "replace_all": "on", "action": action})
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context.get("errors"))
        self.assertTrue(page.context["zero_token"])
        return page, {
            **data, "action": "apply", "replace_all": "on",
            "zero_token": page.context["zero_token"], "preview_token": page.context["token"],
        }

    def test_selected_sections_replace_matches_and_zero_missing_resources_only_after_confirmation(self):
        # Missing positions must be visible in the preview even if they no longer appear in the dropdown.
        self.other_position.is_active = self.other_type.is_active = False
        self.other_position.save(update_fields=["is_active"])
        self.other_type.save(update_fields=["is_active"])
        self.labor(JAN)
        self.machine(JAN)
        blank = JAN.replace(day=2)
        zeros = [
            self.labor(blank), self.machine(blank),
            self.labor(NO_COLUMN), self.machine(NO_COLUMN),
            self.labor(FEB, self.other_position), self.machine(FEB, self.other_type),
            DailyFact.objects.create(company=self.company, project_work=self.simple, date=NO_COLUMN,
                                     actual_quantity=5, reported_by=self.planner),
        ]
        data, _ = self.preview(corrected_book("P8", "P11"))
        before = FactRevision.objects.count()
        page, confirmed = self.replacement(data)
        self.assertCountEqual(page.context["zero_facts"], zeros)
        self.assertContains(page, self.other_position.name)
        self.assertContains(page, self.other_type.name)
        self.assertEqual(FactRevision.objects.count(), before)
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        for model, field, target, original, incoming in (
            (LaborFact, "actual_workers", "brigade", self.brigade, 99),
            (EquipmentFact, "actual_count", "equipment_type", self.equipment, 99),
            (DailyFact, "actual_quantity", "project_work", self.simple, 999),
        ):
            matched = model.objects.get(date=JAN, **{target: original})
            self.assertEqual(getattr(matched, field), incoming)
            for record in [row for row in zeros if isinstance(row, model)]:
                record.refresh_from_db()
                self.assertEqual(getattr(record, field), 0)
                self.assertEqual(FactRevision.objects.get(
                    entity_type=model._meta.label_lower, entity_id=str(record.pk), operation="UPDATE",
                ).actor, self.admin)
        self.assertEqual(LaborFact.objects.get(date=NO_COLUMN).comment, "Вручную")

    def test_only_signed_section_site_and_period_are_replaced_even_if_posted_choices_change(self):
        other = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, name="Соседний объект", is_external=True,
        )
        neighbor = LaborFact.objects.create(
            company=self.company, construction_object=other, date=NO_COLUMN, brigade=self.brigade, actual_workers=11,
        )
        after = self.labor(FEB + timedelta(days=1))
        machine = self.machine(JAN)
        old = self.labor(NO_COLUMN)
        data, _ = self.preview(kinds=["labor"])
        checked, confirmed = self.replacement({**data, "kinds": ["work", "labor", "equipment"]}, action="check")
        self.assertEqual(checked.context["zero_facts"], [old])
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        for row in (old, after, neighbor, machine):
            row.refresh_from_db()
        self.assertEqual((old.actual_workers, after.actual_workers, neighbor.actual_workers), (0, 11, 11))
        self.assertEqual(machine.actual_count, 7)
        self.assertFalse(DailyFact.objects.exists())

    def test_empty_recognized_resource_grids_clear_counts_without_creating_rows_or_filling_nulls(self):
        old = [self.machine(NO_COLUMN), self.labor(JAN)]
        missing = LaborFact.objects.create(**self.scope, date=FEB, brigade=self.brigade, actual_workers=None)
        page = self.client.post(self.url, {
            "action": "preview", "sheet": "o", "kinds": ["labor", "equipment"],
            "file": corrected_book("O8", "P8", "Q8", "O11", "P11", "Q11"), "start": str(JAN), "end": str(FEB),
        })
        self.assertContains(page, 'name="replace_all"')
        checked, confirmed = self.replacement({"preview_token": page.context["token"]})
        self.assertCountEqual(checked.context["zero_facts"], old)
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        self.assertEqual(EquipmentFact.objects.get().actual_count, 0)
        self.assertCountEqual(LaborFact.objects.values_list("pk", "actual_workers"), [(old[1].pk, 0), (missing.pk, None)])

    def test_loss_of_permission_to_an_empty_grid_blocks_confirmation_for_all_sections(self):
        old = self.labor(NO_COLUMN)
        page = self.client.post(self.url, {
            "action": "preview", "sheet": "o", "kinds": ["work", "labor"],
            "file": corrected_book("O8", "P8", "Q8"), "start": str(JAN), "end": str(FEB),
        })
        work, = page.context["lines"]
        checked, confirmed = self.replacement({
            "preview_token": page.context["token"], f"map_{work['row']}": work["selected"],
        })
        self.assertEqual(checked.context["zero_facts"], [old])
        self.admin.role = Role.objects.get(code="DISPATCHER")
        self.admin.save(update_fields=["role"])
        self.admin.assigned_objects.add(self.obj)
        OpenFactPeriod.objects.create(company=self.company, date_from=JAN, date_to=FEB)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 403)
        self.assertEqual(LaborFact.objects.get().actual_workers, 11)
        self.assertFalse(DailyFact.objects.exists())

    def test_skipped_personnel_section_is_preserved_and_equipment_cleared_in_preview_is_zeroed(self):
        self.labor(JAN)
        self.labor(NO_COLUMN, self.other_position)
        old = self.machine(JAN)
        data, lines = self.preview(kinds=["labor", "equipment"])
        data[f"skip_{lines['labor']['row']}"] = "on"
        data[lines["equipment"]["values"][0]["field"]] = ""
        checked, confirmed = self.replacement(data)
        self.assertEqual(checked.context["zero_facts"], [old])
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        self.assertEqual(list(LaborFact.objects.values_list("actual_workers", flat=True)), [11, 11])
        self.assertEqual(EquipmentFact.objects.get(date=JAN).actual_count, 0)

    def test_duplicates_sum_but_skipped_position_and_unrecognized_section_are_preserved(self):
        book = load_workbook(upload())
        sheet = book.active
        sheet.delete_rows(9, 3)  # No equipment section in this workbook.
        for name in (self.brigade.name, self.other_position.name):
            sheet.append([cell.value for cell in sheet[7]])
            sheet.cell(sheet.max_row, 7).value = name
            sheet.append([cell.value for cell in sheet[8]])
        self.labor(JAN)
        self.labor(NO_COLUMN, self.other_position)
        self.machine(JAN)
        page = self.client.post(self.url, {
            "action": "preview", "sheet": "o", "kinds": ["labor", "equipment"],
            "file": workbook_file(book), "start": str(JAN), "end": str(FEB),
        })
        data = {"preview_token": page.context["token"]}
        for line in page.context["lines"]:
            data[f"map_{line['row']}"] = line["selected"]
            if line["name"] == self.other_position.name:
                data[f"skip_{line['row']}"] = "on"
        checked, confirmed = self.replacement(data)
        self.assertFalse(checked.context["zero_facts"])
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        self.assertEqual(LaborFact.objects.get(date=JAN).actual_workers, 198)
        self.assertEqual(LaborFact.objects.get(date=NO_COLUMN).actual_workers, 11)
        self.assertEqual(EquipmentFact.objects.get().actual_count, 7)

    def test_changed_incoming_amount_or_concurrent_edit_invalidates_confirmation_for_entire_period(self):
        old = self.labor(NO_COLUMN)
        data, lines = self.preview()
        _, confirmed = self.replacement(data)
        changed = {**confirmed, lines["equipment"]["values"][0]["field"]: "5"}
        self.assertNotEqual(self.client.post(self.url, changed).status_code, 302)
        old.actual_workers = 27
        old.save()
        self.assertNotEqual(self.client.post(self.url, confirmed).status_code, 302)
        self.assertEqual(LaborFact.objects.get().actual_workers, 27)
        self.assertFalse(DailyFact.objects.exists())
        self.assertFalse(EquipmentFact.objects.exists())

    def test_detailed_machine_and_named_employee_are_not_replaced_by_an_aggregate_import(self):
        employee = Employee.objects.create(company=self.company, last_name="Иванов", first_name="Иван")
        detail = EmployeeActivity.objects.create(**self.scope, date=FEB, employee=employee, general=True)
        machine = self.machine(FEB, equipment_number="А111АА")
        for kind in ("labor", "equipment"):
            with self.subTest(kind=kind):
                data, _ = self.preview(kinds=["work", kind])
                data["replace_all"] = "on"
                page = self.client.post(self.url, data)
                self.assertEqual(page.status_code, 200)
                if page.context.get("zero_token"):
                    self.assertNotIn(machine, page.context["zero_facts"])
                    page = self.client.post(self.url, {
                        **data, "preview_token": page.context["token"], "zero_token": page.context["zero_token"],
                    })
                self.assertTrue(page.context["errors"])
                self.assertFalse(DailyFact.objects.exists())
                self.assertFalse(LaborFact.objects.exists())
                self.assertEqual(EmployeeActivity.objects.get(), detail)
                self.assertEqual(EquipmentFact.objects.get().actual_count, 7)
