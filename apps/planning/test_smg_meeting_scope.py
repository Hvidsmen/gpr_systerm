from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Role, User
from apps.production.models import DailyFact
from apps.projects.models import ConstructionObject, Project
from apps.works.models import ProjectWork, ProjectWorkItem
from . import test_workspace as fixtures
from .daily_schedule_table import add_entry, add_work_branch
from .independent_smg import create
from .subobject_smg import local_work
from .test_meeting_import import upload


class ExternalMeetingScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(
            username="sheet-scope", company=cls.company, role=Role.objects.get(code="ADMIN"),
        )
        cls.child = ConstructionObject.objects.create(
            company=cls.company, project=cls.obj.project, parent=cls.obj,
            name="Бурводстрой", is_external=True,
        )
        cls.draft = create(cls.admin, cls.child, fixtures.JAN)
        cls.plan = reverse("planning:smg_meeting_import", args=[cls.draft.pk])
        cls.fact = reverse("production:day_meeting_import") + f"?construction_object={cls.child.pk}&date=2026-01-02"
        cls.copied = local_work(cls.admin, cls.draft, cls.simple)
        cls.package = local_work(cls.admin, cls.draft, cls.composite)
        cls.first = cls.package.items.get(name=cls.a.name)
        cls.second = cls.package.items.get(name=cls.b.name)
        cls.own = ProjectWork.objects.create(
            company=cls.company, section=cls.copied.section, name="Бурение", unit="m",
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def preview(self, url, name="Simple", **options):
        response = self.client.post(url, {
            "action": "preview", "sheet": "o", "kinds": ["work"],
            "file": upload(work_names=[(name, "m", 2)], variable=True), **options,
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get("errors"))
        return response.context

    def assert_directory(self, context, *targets):
        self.assertCountEqual(
            [(row["item"], row["label"].rsplit("#", 1)[-1]) for row in context["directory"]],
            [(isinstance(target, ProjectWorkItem), str(target.pk)) for target in targets],
        )

    def test_plan_uses_only_selected_draft_and_keeps_unplanned_local_works(self):
        other = create(self.admin, self.child, fixtures.JAN)
        add_entry(self.admin, other, {"kind": "work", "work": self.copied})
        add_work_branch(self.admin, self.draft, f"item:{self.first.pk}")
        page = self.preview(self.plan)
        self.assert_directory(page, self.own, self.first)
        line, = page["lines"]
        self.assertFalse(line["suggested"])
        self.assertTrue(page["issues"])
        page = self.preview(self.plan, self.own.name)
        line, = page["lines"]
        self.assertEqual(self.client.post(self.plan, {
            "action": "apply", "preview_token": page["token"], f"map_{line['row']}": line["selected"],
        }).status_code, 302)
        self.assertTrue(self.draft.entries.filter(key=f"work:{self.own.pk}").exists())

    def test_fact_uses_applied_schedule_and_facts_only_in_selected_dates(self):
        add_entry(self.admin, self.draft, {"kind": "work", "work": self.copied})
        self.assert_directory(self.preview(self.fact), self.own)
        self.draft.status = "APPLIED"
        self.draft.save(update_fields=["status"])
        DailyFact.objects.create(
            company=self.company, project_work=self.package, work_item=self.first,
            date=fixtures.JAN, actual_quantity=1, reported_by=self.admin,
        )
        self.assert_directory(self.preview(self.fact), self.own, self.copied)
        page = self.preview(self.fact, start="2026-01-01", end="2026-01-02")
        self.assert_directory(page, self.own, self.copied, self.first)
        feb = self.preview(self.fact, start="2026-02-01", end="2026-02-01")
        self.assert_directory(feb, self.own)

    def test_explicit_expansion_allows_local_copies_to_be_matched_and_saved(self):
        for url in (self.plan, self.fact):
            with self.subTest(url=url):
                page = self.preview(url, include_inherited="on")
                self.assert_directory(page, self.own, self.copied, self.first, self.second)
                line, = page["lines"]
                self.assertTrue(line["selected"].endswith(f"#{self.copied.pk}"))
                response = self.client.post(url, {
                    "action": "apply", "preview_token": page["token"], "include_inherited": "on",
                    f"map_{line['row']}": line["selected"],
                })
                self.assertEqual(response.status_code, 302)
        self.assertEqual(self.draft.entries.get().metadata["id"], self.copied.pk)
        self.assertEqual(DailyFact.objects.get().project_work, self.copied)

    def test_internal_plan_keeps_local_copies_available(self):
        self.child.is_external = False
        self.child.save(update_fields=["is_external"])
        self.assert_directory(self.preview(self.plan), self.own, self.copied, self.first, self.second)

    def test_expansion_excludes_copies_from_a_previous_project(self):
        add_entry(self.admin, self.draft, {"kind": "work", "work": self.copied})
        DailyFact.objects.create(
            company=self.company, project_work=self.copied, date=fixtures.JAN.replace(day=2),
            actual_quantity=1, reported_by=self.admin,
        )
        self.child.parent = None
        self.child.project = Project.objects.create(company=self.company, code="new", name="Новый проект")
        self.child.save(update_fields=["parent", "project"])
        for url in (self.plan, self.fact):
            self.assert_directory(self.preview(url), self.own)
            self.assert_directory(self.preview(url, include_inherited="on"), self.own)

    def test_toggle_on_existing_preview_preserves_manual_edits_without_saving(self):
        page = self.preview(self.plan, self.own.name)
        line, = page["lines"]
        field = line["values"][0]["field"]
        data = {
            "action": "toggle_inherited", "preview_token": page["token"],
            f"map_{line['row']}": line["selected"], field: "41",
        }
        response = self.client.post(self.plan, data)
        self.assertContains(response, 'name="include_inherited" value="on"')
        expanded = response.context
        self.assert_directory(expanded, self.own, self.copied, self.first, self.second)
        self.assertTrue(expanded["include_inherited"])
        response = self.client.post(self.plan, {**data, "include_inherited": "on"})
        self.assertContains(response, 'value="toggle_inherited"')
        self.assertNotContains(response, 'name="include_inherited"')
        collapsed = response.context
        self.assert_directory(collapsed, self.own)
        self.assertFalse(collapsed["include_inherited"])
        for state in (expanded, collapsed):
            edited, = state["lines"]
            self.assertEqual(edited["selected"], line["selected"])
            self.assertEqual(edited["values"][0]["raw"], "41")
        self.assertFalse(self.draft.entries.exists())

    def test_rejects_hidden_local_and_foreign_work_and_item_labels_on_apply(self):
        parent = create(self.admin, self.obj, fixtures.JAN)
        parent_page = self.preview(reverse("planning:smg_meeting_import", args=[parent.pk]))
        expanded = self.preview(self.plan, include_inherited="on")
        for options, source in (({}, expanded), ({"include_inherited": "on"}, parent_page)):
            # Use two valid labels in the same unit as the Excel row, one work and one item.
            source_line, = source["lines"]
            item_label, = (r["label"] for r in source["directory"] if r["item"] and r["symbol"] == self.own.unit)
            self.assertTrue(source_line["selected"])
            for url in (self.plan, self.fact):
                page = self.preview(url, self.own.name, **options)
                line, = page["lines"]
                for label in (source_line["selected"], item_label):
                    with self.subTest(url=url, label=label):
                        response = self.client.post(url, {
                            "action": "apply", "preview_token": page["token"],
                            f"map_{line['row']}": label, **options,
                        })
                        self.assertEqual(response.status_code, 200)
                        self.assertTrue(response.context["issues"])
                        self.assertFalse(response.context["resolved"])
                        rejected, = response.context["lines"]
                        self.assertFalse(rejected["selected"])
        self.assertFalse(self.draft.entries.exists())
        self.assertFalse(DailyFact.objects.exists())
