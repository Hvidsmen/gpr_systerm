from decimal import Decimal
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from apps.accounts.models import AccessGroup, Role, User
from apps.production.models import DailyFact
from apps.projects.models import ConstructionObject
from apps.resources.models import Brigade
from apps.works.models import ProjectWork, ProjectWorkItem
from core.models import OpenFactPeriod
from . import test_workspace as fixtures
from .daily_schedule_table import add_entry
from .independent_smg import create
from .models import SmgImportChoices
from .suzun_mapping import resource_label
from .test_meeting_import import upload


class MeetingMappingMemoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(
            username="sheet-memory", company=cls.company, role=Role.objects.get(code="ADMIN"),
        )
        cls.obj.is_external = True
        cls.obj.save(update_fields=["is_external"])
        cls.draft = create(cls.admin, cls.obj, fixtures.JAN)
        cls.plan = reverse("planning:smg_meeting_import", args=[cls.draft.pk])
        cls.fact = reverse("production:day_meeting_import") + f"?construction_object={cls.obj.pk}&date=2026-02-01"

    def setUp(self):
        self.client.force_login(self.admin)

    def preview(self, url, kinds=("work", "labor", "equipment"), file=None):
        response = self.client.post(url, {
            "action": "preview", "sheet": "o", "kinds": kinds, "file": file or upload(variable=True),
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("errors"))
        self.assertCountEqual({line["kind"] for line in response.context["lines"]}, kinds)
        return response.context

    def work_label(self, page, target):
        return next(
            row["label"] for row in page["directory"]
            if row["item"] == isinstance(target, ProjectWorkItem) and row["label"].endswith(f"#{target.pk}")
        )

    def targets(self, page):
        choices = {
            "labor": resource_label("labor", self.brigade),
            "equipment": resource_label("equipment", self.equipment),
        }
        if any(line["kind"] == "work" for line in page["lines"]):
            choices["work"] = self.work_label(page, self.simple)
        return choices

    def post_choices(self, url, page, targets, **extra):
        choices = {f"map_{line['row']}": targets[line["kind"]] for line in page["lines"]}
        return self.client.post(url, {
            "action": "apply", "preview_token": page["token"], **choices, **extra,
        })

    def selections(self, page):
        return {line["kind"]: line["selected"] for line in page["lines"]}

    def test_plan_and_fact_share_choices_across_months_files_and_row_numbers(self):
        plan = self.preview(self.plan)
        self.assertFalse(any(self.selections(plan).values()))
        targets = self.targets(plan)
        self.assertEqual(self.post_choices(self.plan, plan, targets).status_code, 302)
        self.assertEqual(self.draft.entries.count(), 3)

        renamed = upload(sections=["s"])
        renamed.name = "Совещание 01.02.xlsx"
        fact = self.preview(self.fact, file=renamed)
        self.assertNotEqual([r["row"] for r in plan["lines"]], [r["row"] for r in fact["lines"]])
        self.assertEqual(self.selections(fact), targets)
        self.assertTrue(all(line["remembered"] for line in fact["lines"]))
        self.assertFalse(fact["issues"])

        # Correct the work to a component with the same unit, then return to the plan.
        targets["work"] = self.work_label(fact, self.a)
        self.assertEqual(self.post_choices(self.fact, fact, targets).status_code, 302)
        self.assertEqual(DailyFact.objects.get().work_item, self.a)
        self.assertEqual(self.selections(self.preview(self.plan)), targets)

    def test_works_are_distinguished_by_section_name_and_unit(self):
        page = self.preview(self.plan, ["work"])
        self.assertEqual(self.post_choices(self.plan, page, self.targets(page)).status_code, 302)
        for name, unit, section in [
            ("Imported work", "м", "Другой раздел"),
            ("Другой вид работ", "м", "s"),
            ("Imported work", "m3", "s"),
        ]:
            with self.subTest(name=name, unit=unit, section=section):
                file = upload(work_names=[(name, unit, 2)], sections=[section])
                self.assertFalse(self.selections(self.preview(self.plan, ["work"], file))["work"])

    def test_conflicting_choices_for_identical_rows_require_review_even_with_exact_name(self):
        source = (self.simple.name, "m", 2)
        duplicate = upload(work_names=[source, source])
        page = self.preview(self.plan, ["work"], duplicate)
        first, second = page["lines"]
        work = self.targets(page)["work"]
        item = self.work_label(page, self.a)
        self.assertEqual(first["selected"], work)
        saved = self.client.post(self.plan, {
            "action": "apply", "preview_token": page["token"],
            f"map_{first['row']}": work, f"map_{second['row']}": item,
        })
        self.assertEqual(saved.status_code, 302)
        fact = self.preview(self.fact, ["work"], upload(work_names=[source]))
        line, = fact["lines"]
        self.assertFalse(line["selected"])
        self.assertTrue(line["errors"])
        self.assertEqual(self.post_choices(self.fact, fact, {"work": item}).status_code, 302)
        revised = self.preview(self.plan, ["work"], upload(work_names=[source]))
        self.assertEqual(self.selections(revised)["work"], item)

    def test_recalled_count_unit_conversion_still_needs_confirmation(self):
        work = ProjectWork.objects.create(
            company=self.company, section=self.simple.section, name="Штучная работа", unit="шт",
        )
        source = [("Работа подрядчика", "компл", 2)]
        page = self.preview(self.plan, ["work"], upload(work_names=source))
        line, = page["lines"]
        target = self.work_label(page, work)
        confirmed = self.post_choices(
            self.plan, page, {"work": target}, **{f"confirm_set_{line['row']}": target},
        )
        self.assertEqual(confirmed.status_code, 302)
        fact = self.preview(self.fact, ["work"], upload(work_names=source))
        recalled, = fact["lines"]
        self.assertEqual(recalled["selected"], target)
        self.assertFalse(recalled["confirmed"])
        self.assertTrue(fact["issues"])

    def test_plan_choices_reach_planner_observer_importing_fact_on_same_site(self):
        page = self.preview(self.plan)
        targets = self.targets(page)
        self.assertEqual(self.post_choices(self.plan, page, targets).status_code, 302)
        planning = AccessGroup.objects.create(company=self.company, name="Planning", role=self.planner.role)
        observer = AccessGroup.objects.create(
            company=self.company, name="Observers", role=Role.objects.get(code="OBSERVER"),
        )
        self.planner.access_groups.set([planning, observer])
        OpenFactPeriod.objects.create(company=self.company, date_from=fixtures.JAN, date_to=fixtures.FEB)
        self.client.force_login(self.planner)
        fact = self.preview(self.fact, file=upload(sections=["s"]))
        self.assertEqual(self.selections(fact), targets)
        self.assertTrue(all(line["shared_choice"] for line in fact["lines"]))
        self.assertFalse(fact["issues"])
        self.assertEqual(self.post_choices(self.fact, fact, targets).status_code, 302)
        later = self.preview(self.plan)
        self.assertEqual(self.selections(later), targets)
        self.assertFalse(any(line["shared_choice"] for line in later["lines"]))

    def test_shared_resources_only_recall_choices_for_same_object(self):
        kinds = ["labor", "equipment"]
        page = self.preview(self.plan, kinds)
        self.assertEqual(self.post_choices(self.plan, page, self.targets(page)).status_code, 302)
        self.assertTrue(all(self.selections(self.preview(self.plan, kinds)).values()))
        other = ConstructionObject.objects.create(
            company=self.company, project=self.obj.project, name="Другой подрядчик", is_external=True,
        )
        other_url = reverse("planning:smg_meeting_import", args=[create(self.admin, other, fixtures.JAN).pk])
        self.assertEqual(self.selections(self.preview(other_url, kinds)), {"labor": "", "equipment": ""})
        self.client.force_login(self.planner)
        self.assertEqual(self.selections(self.preview(self.plan, kinds)), self.targets(page))

    def test_personal_overrides_and_disagreements_are_per_source(self):
        kinds = ["labor", "equipment"]
        page = self.preview(self.plan, kinds)
        targets = self.targets(page)
        self.assertEqual(self.post_choices(self.plan, page, targets).status_code, 302)
        self.client.force_login(self.planner)
        other = Brigade.objects.create(company=self.company, name="Другая должность")
        revised = {**targets, "labor": resource_label("labor", other)}
        self.assertEqual(self.post_choices(self.plan, self.preview(self.plan, kinds), revised).status_code, 302)
        self.assertEqual(self.selections(self.preview(self.plan, kinds)), revised)
        self.client.force_login(self.admin)
        self.assertEqual(self.selections(self.preview(self.fact, kinds)), targets)
        third = User.objects.create_user(username="third-importer", company=self.company, role=self.admin.role)
        self.client.force_login(third)
        fresh = self.preview(self.fact, kinds)
        self.assertEqual(self.selections(fresh), {**targets, "labor": ""})
        self.assertEqual(fresh["issues"], 1)
        labor = next(line for line in fresh["lines"] if line["kind"] == "labor")
        self.assertIn("Ранее выбраны разные позиции", labor["errors"][0])
        # A stale personal choice must not be silently replaced by the administrator's.
        Brigade.objects.filter(pk=other.pk).update(is_active=False)
        self.client.force_login(self.planner)
        self.assertFalse(self.selections(self.preview(self.plan, kinds))["labor"])

    def test_older_saved_spelling_with_hyphen_spaces_survives_and_can_be_corrected(self):
        def sheet(name):
            book = load_workbook(upload())
            book.active["G7"] = name
            content = BytesIO()
            book.save(content)
            return SimpleUploadedFile("staff.xlsx", content.getvalue())

        old_key = '["labor", "", "", "инженер -геодезист", "чел"]'
        memory = SmgImportChoices.objects.create(
            user=self.admin, company=self.company, project=self.obj.project, construction_object=self.obj,
            choices={old_key: ["labor", self.brigade.pk]},
        )
        page = self.preview(self.fact, ["labor"], sheet("Инженер-геодезист"))
        self.assertEqual(self.selections(page)["labor"], resource_label("labor", self.brigade))
        revised = Brigade.objects.create(company=self.company, name="Новая должность")
        label = resource_label("labor", revised)
        self.assertEqual(self.post_choices(self.fact, page, {"labor": label}).status_code, 302)
        memory.refresh_from_db()
        self.assertEqual(len(memory.choices), 1)
        self.client.force_login(self.planner)
        for spelling in ["Инженер -Геодезист", "Инженер‑геодезист"]:
            self.assertEqual(self.selections(self.preview(self.plan, ["labor"], sheet(spelling)))["labor"], label)
        self.assertFalse(self.selections(self.preview(self.plan, ["labor"], sheet("Инженер-геодезист 4 разряда")))["labor"])

    def test_uses_current_catalogue_labels_and_ignores_unavailable_targets(self):
        page = self.preview(self.plan)
        self.assertEqual(self.post_choices(self.plan, page, self.targets(page)).status_code, 302)
        ProjectWork.objects.filter(pk=self.simple.pk).update(is_archived=True)
        Brigade.objects.filter(pk=self.brigade.pk).update(is_active=False)
        self.equipment.name = "Экскаватор после переименования"
        self.equipment.save(update_fields=["name"])
        self.assertEqual(self.selections(self.preview(self.fact)), {
            "work": "", "labor": "", "equipment": resource_label("equipment", self.equipment),
        })

    def test_check_stale_apply_and_skipped_row_do_not_store_choices(self):
        page = self.preview(self.plan)
        targets = self.targets(page)
        checked = self.post_choices(self.plan, page, targets, action="check")
        self.assertFalse(checked.context["issues"])
        self.assertFalse(any(self.selections(self.preview(self.plan)).values()))

        add_entry(self.admin, self.draft, {"kind": "work", "work": self.simple})
        failed = self.post_choices(self.plan, page, targets)
        self.assertContains(failed, "Данные изменились")
        fresh = self.preview(self.plan)
        self.assertFalse(any(self.selections(fresh).values()))
        labor = next(line for line in fresh["lines"] if line["kind"] == "labor")
        saved = self.post_choices(self.plan, fresh, targets, **{f"skip_{labor['row']}": "on"})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.selections(self.preview(self.fact)), {**targets, "labor": ""})

    def test_existing_fact_kept_without_replacement_does_not_confirm_a_new_choice(self):
        fact = DailyFact.objects.create(
            company=self.company, project_work=self.simple, date=fixtures.FEB,
            actual_quantity=13, reported_by=self.admin,
        )
        page = self.preview(self.fact, ["work"])
        targets = self.targets(page)
        self.assertEqual(self.post_choices(self.fact, page, targets).status_code, 302)
        fact.refresh_from_db()
        self.assertEqual(fact.actual_quantity, 13)
        fresh = self.preview(self.fact, ["work"])
        self.assertFalse(self.selections(fresh)["work"])
        self.assertEqual(self.post_choices(self.fact, fresh, targets, replace="on").status_code, 302)
        fact.refresh_from_db()
        self.assertEqual(fact.actual_quantity, 999)
        self.assertEqual(self.selections(self.preview(self.plan, ["work"]))["work"], targets["work"])

    def test_each_excel_name_is_remembered_when_equipment_quantities_are_combined(self):
        def sheet():
            book = load_workbook(upload())
            plan, actual = list(book.active.values)[-2:]
            second = list(plan)
            second[second.index("Imported equipment")] = "Вторая машина"
            book.active.append(second)
            book.active.append(actual)
            content = BytesIO()
            book.save(content)
            return SimpleUploadedFile("two-machines.xlsx", content.getvalue())

        page = self.preview(self.plan, ["equipment"], sheet())
        targets = self.targets(page)
        self.assertEqual(self.post_choices(self.plan, page, targets).status_code, 302)
        self.assertEqual(Decimal(self.draft.entries.get().rows[0]["planned_count"]), 2)
        fact = self.preview(self.fact, ["equipment"], sheet())
        self.assertCountEqual([row["name"] for row in fact["lines"]], ["Imported equipment", "Вторая машина"])
        self.assertEqual([row["selected"] for row in fact["lines"]], [targets["equipment"]] * 2)
        self.assertEqual(len(fact["resolved"]), 1)
        self.assertEqual(Decimal(fact["resolved"][0]["quantity"]), 198)
