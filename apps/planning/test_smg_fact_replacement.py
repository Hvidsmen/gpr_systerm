from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook

from apps.accounts.models import Role, User
from apps.production.dispatch_models import ProductionEditLock, ProductionEntryDay, WorkFactClaim
from apps.production.models import DailyFact, EquipmentFact, FactRevision, FactSectionDay, LaborFact
from apps.projects.models import ConstructionObject, Section
from apps.works.models import ProjectWork
from core.models import OpenFactPeriod
from . import test_smg_fact_period as fixtures
from .smg_meeting import existing_facts
from .test_meeting_import import JAN, FEB, upload


NO_COLUMN = JAN.replace(day=17)


class MeetingFactReplacementTests(TestCase):
    setUpTestData = classmethod(fixtures.MeetingFactPeriodTests.setUpTestData.__func__)
    preview = fixtures.MeetingFactPeriodTests.preview

    def setUp(self):
        self.client.force_login(self.admin)
        self.old_work = ProjectWork.objects.create(
            company=self.company, section=self.simple.section, name="Прежняя работа", unit="m", unit_price=7,
        )

    def fact(self, work, day, quantity=5, **kwargs):
        return DailyFact.objects.create(
            company=self.company, project_work=work, date=day, actual_quantity=quantity,
            reported_by=self.planner, comment="Сохранить пояснение", **kwargs,
        )

    def replacement(self, data, action="check", mode="replace_all"):
        page = self.client.post(self.url, {**data, mode: "on", "action": action})
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context.get("errors"))
        self.assertTrue(page.context["zero_token"])
        return page, {
            **data, "action": "apply", mode: "on",
            "zero_token": page.context["zero_token"], "preview_token": page.context["token"],
        }

    def test_row_locks_without_for_update_of_on_sql_server(self):
        # SQLite ignores locking clauses, so also check the query Django
        # passes to database compilers that support only plain row locks.
        with patch.object(connection.features, "has_select_for_update_of", False):
            for kind in ("work", "labor", "equipment"):
                with self.subTest(kind=kind):
                    query = existing_facts(self.obj, JAN, FEB, kind).query
                    self.assertTrue(query.select_for_update)
                    self.assertFalse(query.select_for_update_of)

    def test_explicit_replacement_zeros_missing_works_blank_cells_and_days_without_columns(self):
        book = load_workbook(BytesIO(upload(work_names=[("Simple", "m", 2)]).read()))
        book.active["P5"] = None  # The Jan 2 header is present, but the work cell is blank.
        content = BytesIO()
        book.save(content)
        original = self.fact(self.simple, JAN)
        cleared = [
            self.fact(self.simple, JAN.replace(day=2)),
            self.fact(self.simple, NO_COLUMN),
            self.fact(self.old_work, JAN),
            self.fact(self.old_work, NO_COLUMN),
            self.fact(self.composite, FEB, work_item=self.a),
        ]
        other = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, name="Соседний объект", is_external=True,
        )
        section = Section.objects.create(company=self.company, construction_object=other, name="Соседний раздел")
        neighbor = ProjectWork.objects.create(company=self.company, section=section, name="Simple", unit="m")
        retained = [
            self.fact(neighbor, JAN),
            self.fact(self.old_work, JAN - timedelta(days=1)),
            self.fact(self.old_work, FEB + timedelta(days=1)),
        ]
        scope = dict(company=self.company, construction_object=self.obj, date=NO_COLUMN)
        confirmed = timezone.now()
        status = FactSectionDay.objects.create(
            **scope, section="works", confirmed_at=confirmed, confirmed_by=self.planner, revision=3,
        )
        entry = ProductionEntryDay.objects.create(
            **scope, dispatcher=self.planner, confirmed_at=confirmed, revision=5,
        )
        data, _ = self.preview(SimpleUploadedFile("corrected.xlsx", content.getvalue()), kinds=["work"])
        before = FactRevision.objects.count()
        page, confirmed_data = self.replacement(data, action="apply")
        self.assertContains(page, self.old_work.name)
        self.assertContains(page, NO_COLUMN.strftime("%d.%m"))
        self.assertEqual(FactRevision.objects.count(), before)
        self.assertFalse(DailyFact.objects.exclude(actual_quantity=5).exists())
        self.assertEqual(self.client.post(self.url, confirmed_data).status_code, 302)
        original.refresh_from_db()
        self.assertEqual(original.actual_quantity, 999)
        self.assertEqual(DailyFact.objects.get(project_work=self.simple, date=FEB).actual_quantity, 999)
        self.assertEqual(DailyFact.objects.filter(actual_quantity=0).count(), len(cleared))
        for row in retained:
            row.refresh_from_db()
            self.assertEqual(row.actual_quantity, 5)
        for row in cleared:
            row.refresh_from_db()
            self.assertEqual((row.actual_quantity, row.actual_value), (0, 0))
            self.assertEqual((row.reported_by, row.comment), (self.planner, "Сохранить пояснение"))
            history = FactRevision.objects.get(
                entity_type="production.dailyfact", entity_id=str(row.pk), operation="UPDATE",
            )
            self.assertEqual(history.actor, self.admin)
            self.assertEqual(Decimal(history.before["fields"]["actual_quantity"]), 5)
            self.assertEqual(Decimal(history.after["fields"]["actual_quantity"]), 0)
        status.refresh_from_db()
        entry.refresh_from_db()
        # Both work records on NO_COLUMN independently invalidate the section.
        self.assertEqual((status.revision, status.confirmed_at, status.confirmed_by), (5, None, None))
        self.assertEqual((entry.revision, entry.confirmed_at), (6, None))

    def test_ordinary_replace_stays_partial(self):
        self.fact(self.simple, JAN)
        old = self.fact(self.old_work, JAN)
        data, _ = self.preview(kinds=["work"])
        self.assertEqual(self.client.post(self.url, {**data, "replace": "on"}).status_code, 302)
        old.refresh_from_db()
        self.assertEqual(old.actual_quantity, 5)
        self.assertEqual(DailyFact.objects.get(project_work=self.simple, date=JAN).actual_quantity, 999)

    def test_legacy_work_flag_requires_work_scope_and_an_empty_grid_requires_confirmation(self):
        old = self.fact(self.old_work, JAN)
        data, _ = self.preview(kinds=["labor"])
        self.assertEqual(self.client.post(self.url, {**data, "replace_works": "on"}).status_code, 403)
        book = load_workbook(BytesIO(upload(work_names=[("Simple", "m", 2)]).read()))
        for column in "OPQ":
            book.active[column + "5"] = None
        content = BytesIO()
        book.save(content)
        page = self.client.post(self.url, {
            "action": "preview", "sheet": "o", "kinds": ["work"],
            "file": SimpleUploadedFile("empty.xlsx", content.getvalue()),
            "start": str(JAN), "end": str(FEB),
        })
        self.assertContains(page, 'name="replace_all"')
        checked, confirmed = self.replacement({"preview_token": page.context["token"]})
        self.assertContains(checked, self.old_work.name)
        old.refresh_from_db()
        self.assertEqual(old.actual_quantity, 5)
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        old.refresh_from_db()
        self.assertEqual(old.actual_quantity, 0)
        self.assertEqual(DailyFact.objects.count(), 1)

    def test_skip_preserves_mapped_work_and_remapping_requires_fresh_confirmation(self):
        old = self.fact(self.old_work, NO_COLUMN)
        other = self.fact(self.simple, JAN)
        page = self.client.post(self.url, {
            "action": "preview", "sheet": "o", "kinds": ["work"],
            "file": upload(work_names=[("Simple", "m", 1), (self.old_work.name, "m", 2)]),
            "start": str(JAN), "end": str(FEB),
        })
        first, second = page.context["lines"]
        data = {
            "preview_token": page.context["token"], f"map_{first['row']}": first["selected"],
            f"map_{second['row']}": second["selected"], f"skip_{second['row']}": "on",
        }
        checked, confirmed = self.replacement(data)
        self.assertFalse(checked.context["zero_facts"])
        swapped = {**confirmed, f"map_{first['row']}": second["selected"], f"map_{second['row']}": first["selected"]}
        self.assertContains(self.client.post(self.url, swapped), "Данные изменились")
        self.assertEqual(DailyFact.objects.count(), 2)
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        old.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((old.actual_quantity, other.actual_quantity), (5, 999))

    def test_manual_operational_facts_are_independent_even_under_the_same_parent(self):
        facts = [self.fact(self.composite, JAN, qty, operational_key=uuid4(), operational_name=name,
                           operational_unit="м") for name, qty in [("Ручная А", 3), ("Ручная Б", 9)]]
        data, _ = self.preview(kinds=["work"])
        checked, confirmed = self.replacement(data)
        for fact in facts:
            self.assertContains(checked, fact.operational_name)
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        for fact in facts:
            fact.refresh_from_db()
            self.assertEqual(fact.actual_quantity, 0)

    def test_quantity_cleared_in_preview_is_listed_for_zeroing(self):
        old = self.fact(self.simple, JAN)
        data, lines = self.preview(kinds=["work"])
        for cell in lines["work"]["values"]:
            data[cell["field"]] = ""
        page, confirmed = self.replacement(data)
        self.assertEqual(page.context["zero_facts"], [old])
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        old.refresh_from_db()
        self.assertEqual(old.actual_quantity, 0)
        self.assertEqual(DailyFact.objects.count(), 1)

    def test_row_reservation_prevents_changes_on_a_day_missing_from_the_file(self):
        old = self.fact(self.old_work, NO_COLUMN)
        data, _ = self.preview(kinds=["work"])
        _, confirmed = self.replacement(data)
        WorkFactClaim.objects.create(company=self.company, construction_object=self.obj, work=self.old_work,
                                     date=NO_COLUMN, dispatcher=self.planner, session_key=uuid4(),
                                     expires_at=timezone.now() + timedelta(minutes=5))
        self.assertContains(self.client.post(self.url, confirmed), "в другой сессии")
        old.refresh_from_db()
        self.assertEqual(old.actual_quantity, 5)
        self.assertFalse(DailyFact.objects.filter(project_work=self.simple).exists())

    def test_legacy_work_only_form_preserves_resources_including_matches(self):
        self.fact(self.old_work, JAN)
        for day in (JAN, NO_COLUMN):
            scope = dict(company=self.company, construction_object=self.obj, date=day)
            LaborFact.objects.create(**scope, brigade=self.brigade, actual_workers=11)
            EquipmentFact.objects.create(**scope, equipment_type=self.equipment, actual_count=7)
        data, _ = self.preview()
        _, confirmed = self.replacement(data, mode="replace_works")
        self.assertEqual(self.client.post(self.url, confirmed).status_code, 302)
        for day in (JAN, NO_COLUMN):
            self.assertEqual(LaborFact.objects.get(date=day).actual_workers, 11)
            self.assertEqual(EquipmentFact.objects.get(date=day).actual_count, 7)
        self.assertEqual(DailyFact.objects.get(project_work=self.old_work).actual_quantity, 0)

    def test_tampered_confirmation_and_concurrent_edit_on_missing_day_do_not_apply_any_cells(self):
        old = self.fact(self.old_work, NO_COLUMN)
        data, _ = self.preview(kinds=["work"])
        _, confirmed = self.replacement(data)
        self.assertNotEqual(self.client.post(self.url, {**confirmed, "zero_token": "invalid"}).status_code, 302)
        self.assertEqual(list(DailyFact.objects.values_list("actual_quantity", flat=True)), [5])
        old.actual_quantity = 12
        old.save()
        self.assertNotEqual(self.client.post(self.url, confirmed).status_code, 302)
        self.assertEqual(list(DailyFact.objects.values_list("actual_quantity", flat=True)), [12])
        self.assertFalse(FactSectionDay.objects.exists())

    def test_lock_on_a_day_missing_from_excel_rolls_back_the_whole_period(self):
        self.fact(self.old_work, NO_COLUMN)
        data, _ = self.preview()
        _, confirmed = self.replacement(data)
        ProductionEditLock.objects.create(
            company=self.company, construction_object=self.obj, date=NO_COLUMN, user=self.planner,
            session_key=uuid4(), expires_at=timezone.now() + timedelta(minutes=5),
        )
        response = self.client.post(self.url, confirmed)
        self.assertTrue(response.context["errors"])
        self.assertEqual(list(DailyFact.objects.values_list("actual_quantity", flat=True)), [5])
        self.assertEqual(FactRevision.objects.count(), 1)
        for model in (FactSectionDay, LaborFact, EquipmentFact):
            self.assertFalse(model.objects.exists())

    def test_dispatcher_cannot_zero_another_dispatchers_work(self):
        role = Role.objects.get(code="DISPATCHER")
        owner, importer = [
            User.objects.create_user(username=name, company=self.company, role=role)
            for name in ("work-owner", "work-importer")
        ]
        for user in (owner, importer):
            user.assigned_objects.add(self.obj)
        OpenFactPeriod.objects.create(company=self.company, date_from=JAN, date_to=FEB)
        fact = DailyFact.objects.create(
            company=self.company, project_work=self.old_work, date=NO_COLUMN, actual_quantity=9, reported_by=owner,
        )
        self.client.force_login(importer)
        data, _ = self.preview(kinds=["work"])
        data["replace_all"] = "on"
        page = self.client.post(self.url, {**data, "action": "check"})
        if page.status_code == 200 and page.context.get("zero_token"):
            data.update(preview_token=page.context["token"], zero_token=page.context["zero_token"])
        self.client.post(self.url, data)
        fact.refresh_from_db()
        self.assertEqual((fact.actual_quantity, fact.reported_by), (9, owner))
