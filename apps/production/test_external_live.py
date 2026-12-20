from uuid import uuid4

from django.core import signing
from django.test import TestCase
from django.urls import reverse

from . import test_external_fact as fixtures
from .entry_concurrency import SALT
from .models import DailyFact


class ExternalLiveTests(TestCase):
    setUpTestData = classmethod(fixtures.ExternalFactTests.setUpTestData.__func__)

    def test_external_work_snapshot_refreshes_by_key_without_employee_formset(self):
        user = self.users["ADMIN"]
        self.client.force_login(user)
        fact = DailyFact.objects.create(
            company=self.company, date=self.day, project_work=self.work,
            actual_quantity=3, reported_by=user,
        )
        scope = {"construction_object": self.obj.pk, "date": str(self.day)}
        page = self.client.get(self.url, {**scope, "section": "works"})
        self.assertEqual(page.status_code, 200)
        snapshot = page.context["production_snapshot"]
        self.assertEqual(set(signing.loads(snapshot, salt=SALT)["rows"]), {"works"})
        payload = {
            **scope, "protocol": "compact-v1", "actor_id": user.pk, "company_id": self.company.pk,
            "session": str(uuid4()), "step": 1, "visible_works": [fact.pk], "visible_people": [],
        }

        def poll(**data):
            response = self.client.post(
                reverse("production:production_live"), {**payload, **data}, content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()

        first = poll(production_snapshot=snapshot)
        self.assertEqual(first["rows"]["works"][0]["values"]["actual_quantity"], "3")
        # A change forces the next compact request to rebase the cached snapshot.
        DailyFact.objects.filter(pk=fact.pk).update(actual_quantity=4)
        changed = poll(snapshot_key=first["snapshot_key"], digest=first["digest"])
        self.assertEqual(changed["rows"]["works"][0]["values"]["actual_quantity"], "4")
        refreshed = signing.loads(changed["production_snapshot"], salt=SALT)
        self.assertEqual(set(refreshed["rows"]), {"works"})
        self.assertEqual(refreshed["rows"]["works"][f"pk:{fact.pk}"]["values"]["actual_quantity"], "4")
