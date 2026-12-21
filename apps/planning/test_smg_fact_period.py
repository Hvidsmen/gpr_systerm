from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.accounts.models import AccessGroup, Company, Role, User
from apps.production.dispatch_models import ProductionEditLock, ProductionEntryDay
from apps.production.models import DailyFact, EquipmentFact, FactRevision, FactSectionDay, LaborFact
from apps.projects.models import ConstructionObject, Project
from core.models import OpenFactPeriod
from . import test_workspace as fixtures
from .test_meeting_import import JAN, FEB, upload


DAYS = (JAN, date(2026, 1, 2), FEB)
SECTIONS = ("works", "labor", "mechanization")


class MeetingFactPeriodTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(
            username="period-import-admin", company=cls.company, role=Role.objects.get(code="ADMIN")
        )
        cls.obj.is_external = True
        cls.obj.save(update_fields=["is_external"])
        cls.brigade.name = "Imported brigade"
        cls.brigade.save()
        cls.equipment.name = "Imported equipment"
        cls.equipment.save()
        cls.url = reverse("production:day_meeting_import") + f"?construction_object={cls.obj.pk}&date={DAYS[1]}"

    def setUp(self):
        self.client.force_login(self.admin)

    def preview(self, workbook=None, kinds=("work", "labor", "equipment")):
        page = self.client.post(self.url, {
            "action": "preview", "sheet": "o", "kinds": kinds,
            "file": workbook or upload(work_names=[("Simple", "m", 2)], variable=True),
            "start": JAN.isoformat(), "end": FEB.isoformat(),
        })
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context.get("errors"))
        self.assertFalse(page.context["issues"])
        lines = {line["kind"]: line for line in page.context["lines"]}
        self.assertCountEqual(lines, kinds)
        data = {"action": "apply", "preview_token": page.context["token"]}
        for line in lines.values():
            data[f"map_{line['row']}"] = line["selected"]
        return data, lines

    def assert_no_changes(self):
        for model in (DailyFact, LaborFact, EquipmentFact, FactRevision, FactSectionDay):
            self.assertFalse(model.objects.filter(company=self.company).exists(), model.__name__)

    def login_planner_observer(self):
        planning = AccessGroup.objects.create(company=self.company, name="Planning", role=self.planner.role)
        planning.assigned_objects.add(self.obj)
        observers = AccessGroup.objects.create(
            company=self.company, name="Observers", role=Role.objects.get(code="OBSERVER")
        )
        self.planner.access_groups.set([planning, observers])
        self.client.force_login(self.planner)
        OpenFactPeriod.objects.create(company=self.company, date_from=JAN, date_to=FEB)
        return planning, observers

    def test_planner_observer_imports_all_three_sections_on_assigned_external_site(self):
        self.login_planner_observer()
        self.assertEqual(self.client.get(self.url).status_code, 200)
        data, _ = self.preview()
        self.assert_no_changes()
        response = self.client.post(self.url, data)
        self.assertRedirects(
            response, reverse("production:fact_day_workspace")
            + f"?construction_object={self.obj.pk}&date={FEB}&section=works", fetch_redirect_response=False,
        )
        for records, field, value in (
            (DailyFact.objects.filter(project_work=self.simple, reported_by=self.planner), "actual_quantity", 999),
            (LaborFact.objects.filter(construction_object=self.obj, brigade=self.brigade), "actual_workers", 99),
            (EquipmentFact.objects.filter(construction_object=self.obj, equipment_type=self.equipment), "actual_count", 99),
        ):
            self.assertCountEqual(records.values_list("date", field), [(day, value) for day in DAYS])

    def test_planner_observer_cannot_import_unassigned_or_other_company_site(self):
        self.login_planner_observer()
        other = Company.objects.create(name="Other company")
        foreign_project = Project.objects.create(company=other, name="Other project")
        for project in (self.obj.project, foreign_project):
            with self.subTest(company=project.company_id):
                site = ConstructionObject.objects.create(
                    company=project.company, project=project, name="Outside assignment", is_external=True
                )
                url = reverse("production:day_meeting_import") + f"?construction_object={site.pk}&date={DAYS[1]}"
                self.assertIn(self.client.get(url).status_code, (403, 404))
                response = self.client.post(url, {
                    "action": "preview", "sheet": "o", "kinds": ["work"], "file": upload(),
                })
                self.assertIn(response.status_code, (403, 404))
        self.assert_no_changes()

    def test_planner_observer_import_rechecks_assignment_and_roles_on_apply(self):
        planning, observers = self.login_planner_observer()
        planning.assigned_objects.clear()
        data, _ = self.preview()
        other = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, name="Other assignment",
        )
        planning.assigned_objects.add(other)
        self.assertIn(self.client.post(self.url, data).status_code, (403, 404))
        self.assert_no_changes()
        planning.assigned_objects.clear()
        self.planner.access_groups.remove(observers)
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.assert_no_changes()

    def test_form_defaults_to_open_day_and_rejects_missing_or_backwards_dates(self):
        page = self.client.get(self.url)
        for field in ("start", "end"):
            self.assertContains(page, f'name="{field}" value="{DAYS[1]}"')
        for end, message in (("", "Укажите начало и конец"), (JAN, "Конец периода не может")):
            response = self.client.post(self.url, {
                "action": "preview", "start": str(FEB), "end": str(end),
            })
            self.assertContains(response, message)
        self.assert_no_changes()

    def test_recheck_and_apply_open_last_day_with_data_in_imported_section(self):
        page = self.client.post(self.url, {
            "action": "preview", "sheet": "o", "kinds": ["labor"],
            "file": upload(work_names=[("Simple", "m", 2)], variable=True),
            "start": str(DAYS[1]), "end": "2026-01-31",
        })
        self.assertContains(page, "Дней с данными — 1")
        self.assertContains(page, "Последняя дата с фактом — 02.01")
        self.assertContains(page, "Загрузить факт за период")
        line, = page.context["lines"]
        data = {
            "action": "check", "preview_token": page.context["token"],
            "start": str(DAYS[1]), "end": "2026-01-31", f"map_{line['row']}": line["selected"],
        }
        checked = self.client.post(self.url, data)
        self.assertContains(checked, 'name="end" value="2026-01-31"')
        self.assert_no_changes()
        response = self.client.post(self.url, {**data, "action": "apply"})
        self.assertRedirects(
            response, reverse("production:fact_day_workspace")
            + f"?construction_object={self.obj.pk}&date={DAYS[1]}&section=labor",
        )
        self.assertEqual(LaborFact.objects.get().date, DAYS[1])

    def test_signed_period_uses_distinct_cells_across_months_for_all_sections(self):
        data, lines = self.preview()
        self.assert_no_changes()
        for kind, values in {
            "work": ("12,5", "0", "7,125"),
            "labor": ("2", "3", "0"),
            "equipment": ("0", "4", "5"),
        }.items():
            cells = lines[kind]["values"]
            self.assertEqual([cell["month"] for cell in cells], [day.isoformat() for day in DAYS])
            self.assertEqual(len({cell["field"] for cell in cells}), 3)
            for cell, value in zip(cells, values):
                data[cell["field"]] = value
        applied = self.client.post(self.url, data)
        self.assertRedirects(
            applied, reverse("production:fact_day_workspace")
            + f"?construction_object={self.obj.pk}&date={FEB}&section=works", fetch_redirect_response=False,
        )
        for model, field, expected in (
            (DailyFact, "actual_quantity", [Decimal("12.5"), 0, Decimal("7.125")]),
            (LaborFact, "actual_workers", [2, 3, 0]),
            (EquipmentFact, "actual_count", [0, 4, 5]),
        ):
            actual = model.objects.order_by("date").values_list("date", field)
            self.assertEqual(list(actual), list(zip(DAYS, expected)))
        self.assertCountEqual(
            FactRevision.objects.filter(object_id=self.obj.pk).values_list("fact_date", "direction"),
            [(day, section) for day in DAYS for section in SECTIONS],
        )

    def test_blank_cells_skip_and_zero_writes_only_in_changed_sections(self):
        book = load_workbook(BytesIO(upload(work_names=[("Simple", "m", 2)]).read()))
        book.active["O5"] = 0       # Jan 1, work
        book.active["P5"] = None    # Jan 2, work
        book.active["Q8"] = None    # Feb 1, labor
        content = BytesIO()
        book.save(content)
        confirmed = timezone.now()
        for day in DAYS:
            scope = dict(company=self.company, construction_object=self.obj, date=day)
            for section in SECTIONS:
                FactSectionDay.objects.create(
                    **scope, section=section, revision=7, confirmed_at=confirmed, confirmed_by=self.admin
                )
            ProductionEntryDay.objects.create(**scope, dispatcher=self.admin, revision=3, confirmed_at=confirmed)
        data, lines = self.preview(SimpleUploadedFile("facts.xlsx", content.getvalue()))
        data[f"skip_{lines['equipment']['row']}"] = "on"
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertCountEqual(DailyFact.objects.values_list("date", "actual_quantity"), [(JAN, 0), (FEB, 999)])
        self.assertCountEqual(LaborFact.objects.values_list("date", "actual_workers"), [(JAN, 99), (DAYS[1], 99)])
        self.assertFalse(EquipmentFact.objects.exists())
        changed = {(JAN, "works"), (FEB, "works"), (JAN, "labor"), (DAYS[1], "labor")}
        self.assertEqual(FactSectionDay.objects.count(), 9)
        for status in FactSectionDay.objects.all():
            edited = (status.date, status.section) in changed
            with self.subTest(day=status.date, section=status.section):
                self.assertEqual(status.revision, 8 if edited else 7)
                self.assertEqual(status.confirmed_at, None if edited else confirmed)
                self.assertEqual(status.confirmed_by_id, None if edited else self.admin.pk)
        for entry in ProductionEntryDay.objects.all():
            edited = (entry.date, "works") in changed
            with self.subTest(dispatcher_day=entry.date):
                self.assertEqual(entry.confirmed_at, None if edited else confirmed)
                self.assertEqual(entry.revision, 4 if edited else 3)

    def test_apply_cannot_substitute_another_range(self):
        data, _ = self.preview()
        for field, value in (("start", "2026-01-02"), ("end", "2026-01-31")):
            with self.subTest(field=field):
                changed = {**data, "start": JAN.isoformat(), "end": FEB.isoformat(), field: value}
                self.assertEqual(self.client.post(self.url, changed).status_code, 403)
                self.assert_no_changes()

    @patch("core.fact_edit_window.timezone.localdate", return_value=date(2026, 3, 1))
    def test_apply_rechecks_edit_window_when_last_day_closes(self, _clock):
        dispatcher = User.objects.create_user(
            username="period-dispatcher", company=self.company, role=Role.objects.get(code="DISPATCHER")
        )
        dispatcher.assigned_objects.add(self.obj)
        self.client.force_login(dispatcher)
        period = OpenFactPeriod.objects.create(company=self.company, date_from=JAN, date_to=FEB)
        data, _ = self.preview(kinds=["work"])
        period.date_to = FEB - timedelta(days=1)
        period.save()
        response = self.client.post(self.url, data)
        self.assertContains(response, "01.02.2026")
        self.assertTrue(response.context["errors"])
        self.assert_no_changes()

    def test_last_day_edit_lock_rolls_back_earlier_days_and_confirmations(self):
        scope = dict(company=self.company, construction_object=self.obj)
        confirmed = timezone.now()
        status = FactSectionDay.objects.create(
            **scope, date=JAN, section="works", confirmed_by=self.admin, confirmed_at=confirmed, revision=4
        )
        data, _ = self.preview()
        ProductionEditLock.objects.create(
            **scope, date=FEB, user=self.planner, session_key=uuid4(), expires_at=confirmed + timedelta(minutes=5)
        )
        response = self.client.post(self.url, data)
        self.assertTrue(response.context["errors"])
        status.refresh_from_db()
        self.assertEqual((status.revision, status.confirmed_at, status.confirmed_by), (4, confirmed, self.admin))
        self.assertEqual(FactSectionDay.objects.count(), 1)
        for model in (DailyFact, LaborFact, EquipmentFact, FactRevision):
            self.assertFalse(model.objects.exists(), model.__name__)

    def test_concurrent_fact_on_last_day_invalidates_entire_preview_even_with_replace(self):
        data, _ = self.preview()
        existing = LaborFact.objects.create(
            company=self.company, construction_object=self.obj, date=FEB,
            brigade=self.brigade, actual_workers=17,
        )
        response = self.client.post(self.url, {**data, "replace": "on"})
        self.assertContains(response, "Данные изменились")
        self.assertEqual(list(LaborFact.objects.values_list("pk", "actual_workers")), [(existing.pk, 17)])
        self.assertFalse(DailyFact.objects.exists())
        self.assertFalse(EquipmentFact.objects.exists())
        self.assertFalse(FactSectionDay.objects.exists())
        self.assertEqual(list(FactRevision.objects.values_list("fact_date", flat=True)), [FEB])
