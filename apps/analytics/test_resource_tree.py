import json
from datetime import date

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from apps.projects.models import ConstructionObject
from .revenue import resource_group_totals, resource_sections, resource_totals


class ResourceTreeTests(SimpleTestCase):
    days = [date(2026, 12, 1), date(2026, 12, 2)]

    def site(self, pk, name, parent=None, plan=None, fact=None):
        site = ConstructionObject(pk=pk, name=name, project_id=1, parent_id=parent)
        groups, entries = [], []
        if plan is not None or fact is not None:
            current = {"plan": plan, "fact": fact, "delta": fact - plan if None not in (fact, plan) else None}
            row = {
                "label": "Рабочий", "unit": "чел.", "total": current,
                "cells": [current, {"plan": 1, "fact": 99}],
            }
            groups = resource_group_totals([{"label": "Персонал", "children": [], "rows": [row]}], "labor")
            entries = [{"kind": "labor", "cell": current}]
        return {
            "object": site, "name": name, "totals": resource_totals(entries), "rows": entries,
            "groups": [{"kind": "labor", "groups": groups}],
        }

    def section(self, sites, smg=True):
        totals = resource_totals([row for obj in sites for row in obj["rows"]])
        return resource_sections(sites, totals, self.days, self.days[0], smg=smg)[0]

    def test_smg_totals_use_each_site_once_and_keep_own_resources(self):
        sites = [
            self.site(1, "КТП"),
            self.site(2, "КТП-1", parent=1, plan=10, fact=8),
            self.site(3, "Участок", parent=2, plan=5, fact=3),
            self.site(4, "КТП-2", parent=1, plan=None, fact=4),
        ]
        section = self.section(sites)
        root, = section["objects"]
        self.assertEqual(root["name"], "КТП")
        self.assertIsNone(root["own"])
        self.assertEqual(root["total"], section["total"])
        self.assertEqual(root["total"]["plan"], 15)
        self.assertEqual(root["total"]["fact"], 15)
        self.assertEqual(json.loads(root["trend"])["plan"], [15, 3])
        self.assertEqual(json.loads(root["trend"])["fact"], [15, None])
        branch, sibling = root["children"]
        self.assertEqual(branch["total"]["plan"], 15)
        self.assertEqual(branch["total"]["fact"], 11)
        self.assertEqual(branch["own"]["total"]["fact"], 8)
        self.assertIsNone(sibling["total"]["plan"])
        html = render_to_string("analytics/resource_sections.html", {
            "resource_sections": [section], "resource_cutoff": self.days[0],
        })
        self.assertIn("<strong>КТП</strong>", html)
        self.assertIn("<strong>Собственные ресурсы</strong>", html)
        self.assertIn("<strong>Участок</strong>", html)
        self.assertIn("data-resource-search", html)
        self.assertEqual(html.count('<details class="resource-site mb-2" open>'), 1)
        self.assertLess(html.index('<details class="resource-site mb-2" open>'), html.index("<strong>КТП</strong>"))
        self.assertNotIn("children", sites[0])

    def test_gpr_groups_child_resources_and_keeps_own_values(self):
        sites = [self.site(1, "КТП", plan=10, fact=9), self.site(2, "КТП-1", parent=1, plan=4, fact=3)]
        section = self.section(sites, smg=False)
        root, = section["objects"]
        self.assertEqual(root["name"], "КТП")
        self.assertEqual([child["name"] for child in root["children"]], ["КТП-1"])
        self.assertEqual(root["own"]["total"]["fact"], 9)
        self.assertEqual(root["total"]["plan"], 14)
        self.assertEqual(root["total"]["fact"], 12)
