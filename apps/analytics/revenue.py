"""Revenue uses parent completion, frozen plan rates and effective dated actual rates."""

import logging
from time import perf_counter
from collections import defaultdict
from datetime import date, timedelta
import json
from decimal import Decimal
from django.utils import timezone
from core.object_tree import selected_branch_ids
from apps.planning.report_services import build_matrix, days_between, select_sources, selected_objects
from apps.planning.workspace_services import months_between
from apps.resources.group_order import normalized
from apps.works.models import ProjectWork, WorkPrice
from apps.works.prices import rate_on
from .revenue_components import AMOUNTS, attach_components

ZERO = Decimal(0)


def rows_in(groups):
    return [
        row for group in groups for row in [*group["rows"], *rows_in(group["children"])]
    ]


def metrics(daily, cutoff):
    p = [r["plan"] for r in daily if r["plan"] is not None]
    to_date = [r for r in daily if r["date"] <= cutoff]
    pd = [r["plan"] for r in to_date if r["plan"] is not None]
    f = sum((r["fact"] or ZERO for r in to_date), ZERO)
    full, current = (sum(p, ZERO) if p else None), (sum(pd, ZERO) if pd else None)
    if not p and any(r.get("unallocated_amount") for r in daily) and all(r["fact"] is None for r in to_date):
        f = None
    return {
        "plan": full,
        "plan_to_date": current,
        "fact": f,
        "percent_date": f / current * 100 if current else None,
        "percent_full": f / full * 100 if full else None,
        "delta": f - current if current is not None else None,
        "volume_delta": sum((r["volume_delta"] or ZERO for r in to_date), ZERO),
        "price_delta": sum((r["price_delta"] or ZERO for r in to_date), ZERO),
    }


def combined_daily(rows, dates, *, quantities=False):
    fields = AMOUNTS
    if quantities:
        fields += ("plan_quantity", "fact_quantity")
    index = defaultdict(list)
    for row in rows:
        for cell in row["daily"]:
            index[cell["date"]].append(cell)
    result = []
    for day in dates:
        cells = index[day]

        def total(key):
            values = [c[key] for c in cells if c.get(key) is not None]
            return sum(values, ZERO) if values else None

        summary = {"date": day, **{key: total(key) for key in fields}}
        if summary["plan"] is None and any(cell.get("unallocated_amount") for cell in cells):
            summary["unallocated_amount"] = True
        result.append(summary)
    return result


def object_tree(objects):
    """Link only the sites in the scoped report. Keep each site's own rows once."""
    nodes = {row["object"].pk: {**row, "children": []} for row in objects}
    roots = []
    for row in nodes.values():
        site = row["object"]
        parent = nodes.get(site.parent_id)
        if parent and parent["object"].project_id == site.project_id:
            parent["children"].append(row)
        else:
            roots.append(row)
    return roots


def walk_objects(objects):
    for obj in objects:
        yield obj
        yield from walk_objects(obj.get("children", []))


def branch_filters(user, filters):
    """Expand a selected macro-object without changing the GPR's source rules."""
    result = dict(filters)
    if filters.get("mode", "smg") == "smg":
        result.update(mode="smg", flat_objects=True, consolidated=None)
    if not filters.get("objects"):
        return result
    # Enumerate every site here. At matrix construction GPR subplans already
    # accounted for by their parent are excluded by selected_objects as usual.
    available = selected_objects(user, {**result, "objects": None, "flat_objects": True})
    selected = selected_branch_ids(available, (obj.pk for obj in filters["objects"]))
    from apps.projects.models import ConstructionObject
    result["objects"] = ConstructionObject.objects.filter(pk__in=selected, company=user.company)
    return result


def revenue_tree(objects, days, cutoff, *, smg, only_with_works=False):
    """Compute each subtotal from its own daily values and immediate children."""
    roots = object_tree(objects)

    def roll_up(nodes, depth=0):
        for node in nodes:
            node["depth"] = depth
            children = node["children"]
            if children:
                roll_up(children, depth + 1)
            if not children:
                continue
            daily = combined_daily([node, *children], days)
            node.update(metrics(daily, cutoff), daily=daily)
            node["missing_smg"] = [
                month for month in node["missing_smg"]
                if all(month in child["missing_smg"] for child in children)
            ]
            if smg or not node["plan_label"]:
                node["plan_label"] = "Макрообъект"
            if node["missing_smg"]:
                node["plan_label"] += " · Нет СМГ за " + ", ".join(node["missing_smg"])
        if only_with_works:
            nodes[:] = [node for node in nodes if node["rows"] or node["children"]]
        nodes.sort(key=lambda obj: (obj["plan"] is None, -(obj["plan"] or ZERO), obj["name"].casefold()))

    roll_up(roots)
    return roots


def resource_totals(rows):
    result = {}
    for kind in ["labor", "equipment", "fuel"]:
        values = [r["cell"] for r in rows if r["kind"] == kind]

        def total(key):
            known = [c[key] for c in values if c[key] is not None]
            return sum(known, ZERO) if known else None

        plan, fact = total("plan"), total("fact")
        result[kind] = {
            "plan": plan,
            "fact": fact,
            "delta": fact - plan if plan is not None and fact is not None else None,
            "known": sum(c["fact"] is not None for c in values),
            "count": len(values),
            "partial": any(c["fact"] is None for c in values),
        }
    return result


def support_staff(groups):
    """Classify by catalogue group, never by job title or the person's name."""
    for label in groups:
        name = normalized(label)
        if (name.startswith(("итр", "вспомогательн", "инженернотехническ"))
                or name.endswith("итр")):
            return True
    return False


def productivity(daily, resource_objects, cutoff):
    """Divide period revenue by person-days, using the same dates for both."""
    period = [cell for cell in daily if cell["date"] <= cutoff]
    labor = [
        row for obj in resource_objects for section in obj["groups"]
        if section["kind"] == "labor" for row in rows_in(section["groups"])
    ]
    direct = [row for row in labor if not support_staff(row["staff_groups"])]

    def rates(rows):
        result = {}
        for field in ("plan", "fact"):
            amounts = [day[field] for day in period if day[field] is not None]
            revenue = sum(amounts, ZERO) if amounts else None
            days = ZERO
            incomplete = False
            for index, day in enumerate(period):
                counts = [row["cells"][index][field] for row in rows]
                known = [count for count in counts if count is not None]
                if day[field] and not known:
                    incomplete = True
                days += sum(known, ZERO)
            result[field + "_days"] = days
            result[field + "_revenue"] = revenue
            result[field + "_incomplete"] = incomplete
            result[field] = revenue / days if days and revenue is not None else None
        plan, fact = result["plan"], result["fact"]
        result["percent"] = fact / plan * 100 if plan and fact is not None else None
        result["delta"] = fact - plan if plan is not None and fact is not None else None
        return result

    return {"all": rates(labor), "direct": rates(direct)}


def comparison_cutoff(report, start, end, today, work_items=None):
    """Use today's plan only after a fact was entered for a work in this report."""
    if not start <= today <= end:
        return min(today, end)
    index = (today - start).days
    # The daily matrix already applies permissions, work filters and rollups.
    # A recorded zero (including an unfinished package) counts as a fact.
    def has_fact(row):
        if not work_items:
            return row["cells"][index]["fact"] is not None
        return any(
            item["id"] in work_items and item["fact"].get(today) is not None
            for item in row.get("component_items", [])
        )

    if any(
        has_fact(row)
        for obj in report["objects"]
        for row in rows_in(obj["sections"][0]["groups"])
    ):
        return today
    return today - timedelta(days=1)


def build_dashboard(user, filters, today=None):
    started = perf_counter()
    log = logging.getLogger("gpr.report")
    log.warning("GPR revenue: work matrix %s — %s", filters["start"], filters["end"])
    start, end = filters["start"], filters["end"]
    current_day = today or timezone.localdate()
    days = days_between(start, end)
    smg = filters.get("mode", "smg") == "smg"
    filters = branch_filters(user, filters)
    overrides = None
    if smg:
        # Use the same applied schedules for both matrices, including standalone
        # schedules on subobjects. An empty mapping deliberately means no plan.
        overrides = select_sources(user, filters, selected_objects(user, filters))
    months = months_between(start, end) if smg else []
    report = build_matrix(
        user, {**filters, "daily": True, "month": None, "dashboard_compact": True, "dashboard_components": True, "sections": ["works"]},
        source_overrides=overrides,
    )
    log.warning("GPR revenue: work matrix ready %.1fs", perf_counter()-started)
    work_items = filters.get("work_items")
    work_filters = any(filters.get(key) for key in ("work_sections", "complex_objects", "packages", "work_items"))
    cutoff = comparison_cutoff(report, start, end, current_day, work_items)
    work_ids = {int(row["key"].split("-w")[1]) for obj in report["objects"]
                for row in rows_in(obj["sections"][0]["groups"])}
    catalog = {
        w.pk: w
        for w in ProjectWork.objects.filter(company=user.company, pk__in=work_ids)
        .select_related("section__construction_object", "work_group")
        .prefetch_related("items")
    }
    prices = defaultdict(list)
    for price in WorkPrice.objects.filter(company=user.company, work_id__in=work_ids).order_by(
        "effective_from", "pk"
    ):
        prices[price.work_id].append(price)
    all_rows, objects = [], []
    for obj in report["objects"]:
        rows = []
        sources = obj["sources"]
        covered_months = {source.start for source in sources}
        missing_smg = [month.strftime("%m.%Y") for month in months if month not in covered_months]
        if smg:
            plan_label = "СМГ" if sources else ""
            if len(sources) == 1:
                plan_label = f"СМГ {sources[0].start:%m.%Y} · ред. {sources[0].version.revision}"
            if missing_smg:
                plan_label = (plan_label + " · " if plan_label else "") + "Нет СМГ за " + ", ".join(missing_smg)
        else:
            versions = [f"v{s.version.version_number}" for s in sources if hasattr(s.version, "version_number")]
            plan_label = "ГПР · " + ", ".join(versions) if versions else ""
        chosen = {
            day: next((s for s in sources if s.start <= day <= s.end), None)
            for day in days
        }
        specs = {
            id(s): {spec["id"]: spec for spec in s.snapshot.get("works", [])}
            for s in sources
        }
        for row in rows_in(obj["sections"][0]["groups"]):
            work_id = int(row["key"].split("-w")[1])
            work = catalog.get(work_id)
            daily = []
            for day, cell in zip(days, row["cells"]):
                source = chosen[day]
                spec = specs[id(source)].get(work_id, {}) if source else {}
                fact_rate = rate_on(
                    prices[work_id],
                    day,
                    work.unit_price if work else spec.get("unit_price", 0),
                )
                plan_rate = rate_on(
                    spec.get("revenue_prices", []),
                    day,
                    spec.get("unit_price", fact_rate),
                )
                pq, fq = cell["plan"], cell["fact"] if day <= cutoff else None
                # A covered plan that omits this work means zero planned quantity.
                p = pq * plan_rate if pq is not None else None
                f = fq * fact_rate if fq is not None else None
                v = (
                    ((fq or ZERO) - pq) * plan_rate
                    if pq is not None and day <= cutoff
                    else None
                )
                price_diff = (
                    (fq or ZERO) * (fact_rate - plan_rate)
                    if pq is not None and day <= cutoff
                    else None
                )
                daily.append(
                    {
                        "date": day,
                        "plan": p,
                        "fact": f,
                        "plan_quantity": pq,
                        "fact_quantity": fq,
                        "plan_rate": plan_rate,
                        "fact_rate": fact_rate,
                        "volume_delta": v,
                        "price_delta": price_diff,
                    }
                )
            entry = {
                "id": work_id,
                "smg": smg,
                "name": row["label"],
                "unit": row["unit"],
                "work": work,
                "group": next((specs[id(source)][work_id].get("section_name") for source in sources if work_id in specs[id(source)] and specs[id(source)][work_id].get("section_name")), work.section.name if work else "Без раздела"),
                "volume_plan": sum((cell["plan_quantity"] for cell in daily if cell["plan_quantity"] is not None), ZERO) if any(cell["plan_quantity"] is not None for cell in daily) else None,
                "volume_plan_to_date": sum((cell["plan_quantity"] for cell in daily if cell["date"] <= cutoff and cell["plan_quantity"] is not None), ZERO) if any(cell["date"] <= cutoff and cell["plan_quantity"] is not None for cell in daily) else None,
                "volume_fact": sum((cell["fact_quantity"] for cell in daily if cell["date"] <= cutoff and cell["fact_quantity"] is not None), ZERO) if any(cell["date"] <= cutoff and cell["fact_quantity"] is not None for cell in daily) else None,
                "daily": daily,
                "has_price": any(cell["plan_rate"] > ZERO or cell["fact_rate"] > ZERO for cell in daily),
                "children": row["children"],
                "sources": sources,
            }
            entry["volume_deviation"] = (
                entry["volume_fact"] - entry["volume_plan_to_date"]
                if entry["volume_fact"] is not None and entry["volume_plan_to_date"] is not None else None
            )
            attach_components(entry, row, cutoff, work_items)
            if work_items and not entry["components"]:
                continue
            entry.update(metrics(daily, cutoff))
            rows.append(entry)
            all_rows.append(entry)
        daily = combined_daily(rows, days)
        # A resource-only approved snapshot still has a known zero work plan.
        if not rows and not work_filters:
            for cell in daily:
                cell["plan"] = ZERO if chosen[cell["date"]] else None
        rows.sort(key=lambda row: (row["plan"] is None, -(row["plan"] or ZERO), row["name"].casefold()))
        groups = defaultdict(list)
        for row in rows:
            groups[row["group"]].append(row)
        for section_rows in groups.values():
            section_rows[0]["section_total"] = metrics(combined_daily(section_rows, days), cutoff)
        objects.append(
            {
                "object": obj["object"],
                "name": obj["name"],
                "missing_smg": missing_smg,
                "plan_label": plan_label,
                "rows": rows,
                "groups": dict(sorted(groups.items(), key=lambda group: (-sum((row["plan"] or ZERO for row in group[1]), ZERO), group[0].casefold()))),
                "warnings": obj["warnings"],
                "warning_entries": obj["warning_entries"],
                "daily": daily,
                **metrics(daily, cutoff),
            }
        )
    objects = revenue_tree(objects, days, cutoff, smg=smg, only_with_works=work_filters)
    all_rows.sort(key=lambda row: (row["plan"] is None, -(row["plan"] or ZERO), row["name"].casefold()))
    total_daily = combined_daily(objects, days)
    data = {
        "objects": objects,
        "smg": smg,
        "partial_smg": smg and any(obj["missing_smg"] for obj in walk_objects(objects))
                       and any(obj["plan"] is not None for obj in objects),
        "works": all_rows,
        "start": start,
        "end": end,
        "cutoff": cutoff,
        "future": current_day < start,
        "waiting_for_today": start <= current_day <= end and cutoff < current_day,
        "daily": total_daily,
        **metrics(total_daily, cutoff),
    }
    # Release the detailed work matrix before building the resource matrix.
    del report
    log.warning("GPR revenue: work metrics ready %.1fs; works=%s", perf_counter()-started, len(all_rows))
    # Snapshot values, never sum headcounts or fuel balance across dates.
    resource_objects = []
    data["resource_cutoff"] = cutoff
    if current_day >= start:
        resource_report = build_matrix(
            user, {**filters, "start": start, "end": end, "daily": True,
                   "month": None, "dashboard_compact": True, "sections": ["labor", "equipment", "fuel"]},
            source_overrides=overrides,
        )
        cutoff_index = (cutoff - start).days
        for original in resource_report["objects"]:
            obj = {**original, "sections": [section for section in original["sections"] if section["kind"] != "works"]}
            for section in obj["sections"]:
                for row in rows_in(section["groups"]):
                    row["total"] = row["cells"][cutoff_index] if cutoff_index >= 0 else {"plan": None, "fact": None, "delta": None}
            entries = []
            for section in obj["sections"]:
                for row in rows_in(section["groups"]):
                    if section["kind"] == "fuel" and row["operation"] != "last":
                        continue
                    entries.append(
                        {
                            "kind": section["kind"],
                            "label": row["label"],
                            "unit": row["unit"],
                            "cell": row["total"],
                        }
                    )
            resource_objects.append(
                {
                    "object": obj["object"],
                    "name": obj["name"],
                    "rows": entries,
                    "groups": [
                        {
                            **section,
                            "groups": resource_group_totals((
                                balance_groups(section["groups"])
                                if section["kind"] == "fuel"
                                else section["groups"]
                            ), section["kind"]),
                        }
                        for section in obj["sections"]
                    ],
                    "totals": resource_totals(entries),
                }
            )
    log.warning("GPR revenue: resource matrix ready %.1fs", perf_counter()-started)
    data["resource_objects"] = resource_objects
    data["resources"] = resource_totals(
        [r for obj in resource_objects for r in obj["rows"]]
    )
    data["productivity"] = productivity(total_daily, resource_objects, cutoff)
    data["resource_sections"] = resource_sections(resource_objects, data["resources"], days, cutoff, smg=smg)
    log.warning("GPR revenue: dashboard data ready %.1fs", perf_counter()-started)
    return data


def balance_groups(groups):
    return [
        {
            **g,
            "rows": [r for r in g["rows"] if r["operation"] == "last"],
            "children": balance_groups(g["children"]),
        }
        for g in groups
    ]


def resource_group_totals(groups, kind):
    result = []
    for group in groups:
        totals = resource_totals([
            {"kind": kind, "cell": row["total"]}
            for row in rows_in([group])
        ])[kind]
        result.append({
            **group,
            "children": resource_group_totals(group["children"], kind),
            "total": totals,
        })
    return result


def resource_sections(objects, totals, days, cutoff, *, smg=False):
    labels = [day.strftime("%d.%m.%Y") for day in days]

    def trend(rows):
        plan, fact = [], []
        for index, day in enumerate(days):
            cells = [row["cells"][index] for row in rows]
            planned = [cell["plan"] for cell in cells if cell["plan"] is not None]
            actual = [cell["fact"] for cell in cells if cell["fact"] is not None] if day <= cutoff else []
            plan.append(float(sum(planned, ZERO)) if planned else None)
            fact.append(float(sum(actual, ZERO)) if actual else None)
        return json.dumps({"labels": labels, "plan": plan, "fact": fact}, ensure_ascii=False)

    def active(row):
        return any(cell.get("plan") or (day <= cutoff and cell.get("fact"))
                   for day, cell in zip(days, row["cells"]))

    def visible_groups(nodes):
        result = []
        for node in nodes:
            rows = [row for row in node["rows"] if active(row)]
            children = visible_groups(node["children"])
            if rows or children:
                result.append({**node, "rows": rows, "children": children})
        return result

    def groups(nodes):
        return [{
            **node, "trend": trend(rows_in([node])),
            "children": groups(node["children"]),
            "rows": [{**row, "trend": trend([row])} for row in node["rows"]],
        } for node in nodes]

    def summary(rows, kind):
        total = resource_totals([{"kind": kind, "cell": row["total"]} for row in rows])[kind]
        return {"total": total, "trend": trend(rows)}

    def combined_groups(nodes, kind, positions, path=()):
        # Build both layouts from the same raw site rows, before any parent
        # subtotals. Numbered machines already include the number in the label.
        by_name = defaultdict(list)

        def clean(text):
            return " ".join((text or "").split())

        for pk, node in nodes:
            by_name[clean(node["label"]).casefold()].append((pk, node))
        result = []
        for matches in by_name.values():
            label = clean(matches[0][1]["label"])
            names = (*path, label)
            children = combined_groups(
                [(pk, child) for pk, node in matches for child in node["children"]],
                kind, positions, names,
            )
            by_resource = defaultdict(lambda: defaultdict(list))
            for pk, node in matches:
                for row in node["rows"]:
                    key = clean(row["label"]).casefold(), clean(row["unit"]).casefold()
                    by_resource[key][pk].append(row)
            rows = []
            for _, by_site in sorted(by_resource.items()):
                parts = [part for site_rows in by_site.values() for part in site_rows]
                if not any(active(part) for part in parts):
                    continue
                values = summary(parts, kind)
                item = {"label": clean(parts[0]["label"]), "unit": clean(parts[0]["unit"]), **values}
                rows.append(item)
                sites = [
                    {"label": site_names[pk], **(values if len(by_site) == 1 else summary(site_rows, kind))}
                    for pk, site_rows in by_site.items()
                ]
                sites.sort(key=lambda site: site["label"].casefold())
                positions.append({**item, "group": " → ".join(names), "sites": sites})
            if rows or children:
                result.append({
                    "label": label, "children": children, "rows": rows,
                    **summary(rows_in([node for _, node in matches]), kind),
                })
        return result

    def resource_sites(nodes, kind):
        sites, all_rows = [], []
        for obj in nodes:
            section = next((section for section in obj["groups"] if section["kind"] == kind), None)
            original = section["groups"] if section else []
            visible = visible_groups(original)
            children, nested_rows = resource_sites(obj["children"], kind) if obj["children"] else ([], [])
            own_rows = rows_in(original)
            # Only pass raw rows up the tree. Reusing the displayed subtotals
            # would count grandchildren twice and lose missing vs zero values.
            rows = own_rows + nested_rows
            all_rows.extend(rows)
            if not visible and not children:
                continue
            name = obj["name"]
            own = None
            if visible:
                own = {
                    "name": f"{name} · Собственные ресурсы" if children else name,
                    "label": "Собственные ресурсы" if children else name,
                    "total": obj["totals"][kind], "trend": trend(own_rows),
                    "groups": groups(visible), "children": [],
                }
            if children:
                sites.append({
                    "name": name, "label": name, **summary(rows, kind),
                    "children": children, "own": own, "groups": [],
                })
            else:
                sites.append(own)
        return sites, all_rows

    roots = object_tree(objects)
    site_names = {obj["object"].pk: obj["name"] for obj in objects}
    sections = []
    for kind, label in [("labor", "Должность"), ("equipment", "Техника"), ("fuel", "ГСМ: остаток")]:
        sites, all_rows = resource_sites(roots, kind)
        if not sites:
            continue
        source_groups = [(obj["object"].pk, group) for obj in objects for section in obj["groups"]
                         if section["kind"] == kind for group in section["groups"]]
        positions = []
        merged = combined_groups(source_groups, kind, positions)
        positions.sort(key=lambda row: (row["label"].casefold(), row["group"].casefold(), row["unit"].casefold()))
        sections.append({"kind": kind, "label": label, "total": totals[kind],
                         "trend": trend(all_rows), "objects": sites,
                         "groups": merged, "positions": positions})
    return sections
