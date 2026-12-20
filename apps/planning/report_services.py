"""Plan/fact matrices. Calendar averages and cumulative composite completion."""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from calendar import monthrange
from django.urls import reverse
from apps.accounts.uat_sync import UNCLASSIFIED
from apps.projects.models import ConstructionObject
from apps.works.models import ProjectWork, WorkPrice
from apps.works.progress import work_specification, cumulative_fact_series, quantity_from_totals
from apps.works.prices import rate_on
from apps.resources.models import Brigade, EquipmentType
from apps.production.models import DailyFact, LaborFact, EquipmentFact, FuelFact
from .models import GlobalPlanVersion
from .workspace_services import months_between
from .valuation import add_valuations, current_cost_shares, share_total

ZERO = Decimal(0)
UAT_WAYBILL_NUMBER = re.compile(r"UAT-(?:[0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})", re.I)


def days_between(start, end):
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


@dataclass
class Source:
    version: GlobalPlanVersion
    snapshot: dict
    start: date
    end: date
    member: object = None


def selected_objects(user, filters):
    from core.permissions import scope_queryset
    query = scope_queryset(ConstructionObject.objects.all(), user).select_related(
        "project"
    )
    if filters.get("consolidated"):
        query = query.filter(
            pk__in=filters["consolidated"].members.values("construction_object_id")
        )
    elif filters.get("project"):
        query = query.filter(project=filters["project"])
    if filters.get("objects"):
        query = query.filter(pk__in=filters["objects"].values("pk"))
    result = list(query.order_by("project__name", "name", "pk"))
    if filters.get("flat_objects"):
        return result
    from .models import PlanningWorkspace
    selected_ids = {obj.pk for obj in result}
    subobjects = set(PlanningWorkspace.objects.filter(company=user.company, parent_gpr__construction_object_id__in=selected_ids, start_date__lte=filters['end'], end_date__gte=filters['start']).values_list('construction_object_id', flat=True))
    return [obj for obj in result if obj.pk not in subobjects or obj.parent_id not in selected_ids]


def schedule_sources(user, object_ids, start, end, *, selected=None):
    """One applied SMG per object and month, or the pivot's explicitly selected revision."""
    from .daily_schedule import bounds, overlay_schedules
    from .models import DailySchedule

    query = [selected] if selected else (
        DailySchedule.objects.filter(
            company=user.company, construction_object_id__in=object_ids,
            status="APPLIED", month__gte=start.replace(day=1), month__lte=end,
        ).prefetch_related("entries").order_by("construction_object_id", "month", "-revision", "-pk")
    )
    result = defaultdict(list)
    seen = set()
    for schedule in query:
        key = (schedule.construction_object_id, schedule.month)
        if key in seen:
            continue
        seen.add(key)
        snapshot = overlay_schedules({"works": [], "resources": {}}, [schedule], start, end)
        labels = {e.metadata.get("id"): e.label for e in schedule.entries.all() if e.kind == "work"}
        for spec in snapshot.get("works", []):
            if not spec.get("name"):
                spec["name"] = labels.get(spec.get("id"), "Работа")
        result[schedule.construction_object_id].append(Source(schedule, snapshot, *bounds(schedule.month)))
    return result


def select_sources(user, filters, objects):
    if filters.get("mode") == "smg":
        return schedule_sources(user, [obj.pk for obj in objects], filters["start"], filters["end"])
    from .report_projection import period_snapshot
    result = defaultdict(list)
    if filters.get("consolidated"):
        parent = filters["consolidated"]
        for member in parent.members.filter(
            construction_object__in=objects
        ).select_related("version", "review").defer("snapshot", "version__snapshot", "review__snapshot"):
            result[member.construction_object_id].append(
                Source(
                    member.version,
                    period_snapshot(member.version, filters["start"], filters["end"], member=member,
                                    source_key=f"member-{member.pk}-{member.review_id}-{parent.fixed_at}"),
                    parent.start_date,
                    parent.end_date,
                    member,
                )
            )
        return result
    candidates = GlobalPlanVersion.objects.filter(
        company=user.company,
        construction_object__in=objects,
        status__in=["APPROVED", "COMPLETED"],
        start_date__lte=filters["end"],
        end_date__gte=filters["start"],
    ).exclude(workspace__is_archived=True).defer("snapshot").order_by("-approved_at", "-pk")
    if filters["mode"] == "baseline":
        candidates = candidates.filter(version_kind="BASELINE")
    remaining = {obj.pk: set(days_between(filters["start"], filters["end"])) for obj in objects}
    explicit_objects = {obj.pk for obj in objects if filters.get(f"version_{obj.pk}")}
    for version in candidates:
        object_id = version.construction_object_id
        if object_id in explicit_objects:
            continue
        selected_days = {day for day in remaining[object_id]
                         if version.start_date <= day <= version.end_date}
        if not selected_days:
            continue
        remaining[object_id].difference_update(selected_days)
        result[object_id].append(
            Source(version, period_snapshot(version, filters["start"], filters["end"]), version.start_date, version.end_date)
        )
    for obj in objects:
        explicit = filters.get(f"version_{obj.pk}")
        if explicit:
            result[obj.pk] = [
                Source(
                    explicit, period_snapshot(explicit, filters["start"], filters["end"]), explicit.start_date, explicit.end_date
                )
            ]
    if filters.get('mode') not in {'baseline', 'gpr'}:
        from .models import DailySchedule
        from .daily_schedule import overlay_schedules, bounds
        schedules = DailySchedule.objects.filter(company=user.company,construction_object__in=objects,status='APPLIED',month__lte=filters['end'],month__gte=filters['start'].replace(day=1)).select_related('source').defer('source__snapshot').prefetch_related('entries')
        for schedule in schedules:
            object_id=schedule.construction_object_id
            if filters.get(f'version_{object_id}'):continue
            start,end=bounds(schedule.month)
            from .subobject_smg import parent_reference
            own_reference=bool(schedule.source_id) and not parent_reference(schedule)
            base=period_snapshot(schedule.source,start,end) if own_reference else {'works':[],'resources':{},'standalone_smg':True}
            snapshot=overlay_schedules(base,[schedule],filters['start'],filters['end'])
            result[object_id].insert(0,Source(schedule.source if own_reference else schedule,snapshot,start,end))
    return result


def empty_plan_value(source, day):
    if source is None:
        return None
    snapshot = source.snapshot
    if (
        snapshot.get("version_kind") == "FORECAST"
        and snapshot.get("scenario") in {"REMAINING", "ENTERED"}
    ):
        target = snapshot.get("planning_month")
        if target and day < date.fromisoformat(target):
            return None  # Missing historical facts are not zero planned headcount.
    return ZERO


def resource_plan_value(index, chosen, kind, key, day):
    source = chosen[day]
    if source is None:
        return None
    return index[kind][id(source)][key].get(day, empty_plan_value(source, day))


def aggregate(values, dates, operation):
    present = [(day, values[day]) for day in dates if values.get(day) is not None]
    if not present:
        return None, 0, None
    if operation == "average":
        value = sum((value for _, value in present), ZERO) / len(present)
    elif operation == "last":
        value = present[-1][1]
    else:
        value = sum((value for _, value in present), ZERO)
    return value, len(present), present[-1][0]


def make_cell(plan, fact, dates, operation):
    p, p_days, _ = aggregate(plan, dates, operation)
    f, f_days, last = aggregate(fact, dates, operation)
    return {
        "plan": p,
        "fact": f,
        "delta": f - p if p is not None and f is not None else None,
        "plan_days": p_days,
        "fact_days": f_days,
        "days": len(dates),
        "stock_date": last if operation == "last" and last != dates[-1] else None,
    }


def make_row(key, label, unit, plan, fact, buckets, operation="sum", children=None):
    all_days = [day for bucket in buckets for day in bucket["dates"]]
    return {
        "key": key,
        "label": label,
        "unit": unit,
        "operation": operation,
        "cells": [
            make_cell(plan, fact, bucket["dates"], operation) for bucket in buckets
        ],
        "total": make_cell(plan, fact, all_days, operation),
        "children": children or [],
    }


def reorder_work_rows(rows, order, money_basis="real"):
    """Rearrange leaf rows, retaining dated cells and counting each leaf once."""
    from copy import deepcopy
    levels = order.split(",") if order else []
    if len(levels) != 3 or set(levels) != {"complex_object", "package", "work"}:
        return rows
    result = []
    for _, package in rows:
        dims = package.get("decomposition", {})
        composite = dims.get("kind") == "COMPOSITE"
        for leaf in package.get("children") or [package]:
            row = deepcopy(leaf)
            row["children"] = []
            row["key"] = package["key"] + "-leaf-" + row["key"]
            row["has_amount"] = package.get("has_amount", False)
            row["decomposition"] = dims
            dimensions = {
                "complex_object": dims.get("complex_object_name") or ("Без комплексного объекта" if composite else "Самостоятельные работы"),
                "package": dims.get("package_name", package["label"]) if composite else "Самостоятельные работы",
                "work": row["label"] + " · " + row["unit"],
            }
            prefix = "estimated" if money_basis == "estimated" else "real"
            for cell in [row["total"], *row["cells"]]:
                if prefix + "_amount" in cell:
                    cell["amount"] = cell[prefix + "_amount"]
                    cell["fact_amount"] = cell.get(prefix + "_fact_amount")
                    cell["delta_amount"] = cell["fact_amount"] - cell["amount"] if cell["fact_amount"] is not None and cell["amount"] is not None else None
            result.append(([dimensions[level] for level in levels], row))
    return result


def grouped(rows):
    root = {}
    for path, row in rows:
        branch = root
        for name in path:
            key=name['key'] if isinstance(name,dict) else name
            label=name['label'] if isinstance(name,dict) else name
            node = branch.setdefault(key, {"label": label, "rows": [], "nodes": {}})
            branch = node["nodes"]
        node["rows"].append(row)

    def finish(nodes):
        return [
            {**node, "children": finish(node["nodes"])}
            for _, node in sorted(nodes.items(), key=lambda pair: (pair[1]['label'].casefold(),str(pair[0])))
        ]

    return finish(root)


def work_matches(spec, filters, work=None):
    query = filters.get("works_q", "").casefold().strip()
    text = " ".join([spec["name"], *[i["name"] for i in spec.get("items", [])]])
    return (
        (not query or query in text.casefold())
        and (not filters.get("work_sections") or (work and work.section_id in filters["work_sections"]))
        and (not filters.get("complex_objects") or (spec.get("complex_object_id") or
             (work and work.complex_object_id)) in filters["complex_objects"])
        and (not filters.get("packages") or spec["id"] in filters["packages"])
        and (not filters.get("work_items") or any(
            item["id"] in filters["work_items"] for item in spec.get("items", [])
        ))
        and (not filters.get("work_kind") or filters["work_kind"] == spec["kind"])
        and (
            not filters.get("work_group")
            or filters["work_group"].pk == spec.get("group_id")
        )
    )


def build_matrix(user, filters, *, source_overrides=None, plan_only=False):
    from .resource_catalogue_links import catalogue_links

    def equipment_number(row):
        number = row.get("equipment_number", "")
        number = "" if number is None else str(number)
        # A UAT waybill ID substitutes for a missing plate/inventory number/VIN.
        # It changes between trips and must not create one dashboard row per trip.
        if filters.get("dashboard_compact") and UAT_WAYBILL_NUMBER.fullmatch(number.strip()):
            return ""
        return number

    start, end = filters["start"], filters["end"]
    if filters.get("month"):
        month = filters["month"]
        start, end = max(start, month), min(
            end, month.replace(day=monthrange(month.year, month.month)[1])
        )
    if filters.get("month") or filters.get("daily"):
        buckets = [
            {"label": day.strftime("%d.%m"), "date": day, "dates": [day]}
            for day in days_between(start, end)
        ]
    else:
        buckets = []
        for month in months_between(start, end):
            a, b = max(start, month), min(
                end, month.replace(day=monthrange(month.year, month.month)[1])
            )
            buckets.append(
                {
                    "label": month.strftime("%m.%Y"),
                    "date": month,
                    "dates": days_between(a, b),
                }
            )
    all_days = [day for bucket in buckets for day in bucket["dates"]]
    objects = selected_objects(user, filters)
    if source_overrides is None:
        sources = select_sources(user, filters, objects)
    else:
        # Only internal detail views supply drafts; ordinary reports still require approval.
        from django.core.exceptions import PermissionDenied
        from apps.works.live_catalogue import overlay_snapshot

        allowed = {obj.pk for obj in objects}
        for object_id, entries in source_overrides.items():
            if object_id not in allowed or any(
                source.version.company_id != user.company_id
                or source.version.construction_object_id != object_id
                for source in entries
            ):
                raise PermissionDenied
        # A document-local matrix must follow the same catalogue rule as the
        # general plan/fact report: work identity, names, norms and cost shares
        # are current; only prices retain effective-dated history.  Previously
        # this path read the frozen snapshot directly, so a corrected 100%
        # distribution still produced a stale warning in the GPR card.
        sources = {
            object_id: [
                Source(
                    source.version,
                    overlay_snapshot(source.snapshot, user.company, start=start, end=end)
                    if "works" in filters["sections"] else source.snapshot,
                    source.start,
                    source.end,
                    source.member,
                )
                for source in entries
            ]
            for object_id, entries in source_overrides.items()
        }
    from .macro_history import history_coverage
    suppressed_days = history_coverage(objects,sources,all_days)
    if filters.get("applied_smg_only"):
        # A pivot can span several months. Only compare actuals in months
        # covered by the applied schedule of this particular site.
        for obj in objects:
            months = {source.version.month for source in sources.get(obj.pk, [])}
            suppressed_days.setdefault(obj.pk, set()).update(
                day for day in all_days if day.replace(day=1) not in months
            )
    history_objects = {link['object_id'] for entries in sources.values() for source in entries for link in source.snapshot.get('macro_history_sources',[])}
    fact_object_ids = {obj.pk for obj in objects} | history_objects
    from apps.resources.equipment_merge import equipment_aliases, normalize_equipment_snapshot
    aliases = equipment_aliases(user.company)
    from apps.resources.brigade_merge import brigade_aliases, normalize_brigade_snapshot
    labor_aliases = brigade_aliases(user.company)
    if aliases or labor_aliases:
        sources = {pk: [Source(source.version, normalize_brigade_snapshot(normalize_equipment_snapshot(source.snapshot, aliases), labor_aliases), source.start, source.end, source.member) for source in entries] for pk, entries in sources.items()}
    work_catalog = {
        w.pk: w
        for w in ProjectWork.objects.filter(
            company=user.company, section__construction_object_id__in=fact_object_ids
        )
        .select_related("work_group", "section", "complex_object")
        .prefetch_related("items")
    }
    actual_prices = defaultdict(list)
    if not plan_only:
        for price in WorkPrice.objects.filter(company=user.company, work_id__in=work_catalog).order_by("effective_from", "pk"):
            actual_prices[price.work_id].append(price)
    brigade_catalog = {
        r.pk: r
        for r in Brigade.objects.filter(company=user.company).select_related(
            "group", "macro_group"
        )
    }
    equipment_catalog = {
        r.pk: r
        for r in EquipmentType.objects.filter(company=user.company).select_related(
            "category", "parent__category"
        )
    }
    from apps.works.models import WorkMergeSource
    merge_links = list(WorkMergeSource.objects.filter(company=user.company).select_related('item'))
    item_sources = {link.item_id: link.source_work_id for link in merge_links}
    source_parents = {link.source_work_id: link.item.project_work_id for link in merge_links}
    parent_sources = defaultdict(set)
    for source_id, parent_id in source_parents.items():
        parent_sources[parent_id].add(source_id)
    work_facts = defaultdict(list)
    for row in (DailyFact.objects.none() if plan_only else DailyFact.objects.filter(
        company=user.company,
        project_work__section__construction_object_id__in=fact_object_ids,
        date__lte=end,
    )).values("project_work_id", "date", "work_item_id", "actual_quantity"):
        work_facts[row["project_work_id"]].append(
            (row["date"], row["work_item_id"], row["actual_quantity"])
        )
        if row['work_item_id'] in item_sources:
            work_facts[item_sources[row['work_item_id']]].append((row['date'], None, row['actual_quantity']))
    from apps.production.work_opening import opening_rows
    work_openings = defaultdict(list)
    for wid, day, item, qty in ([] if plan_only else opening_rows(user.company, work_catalog, end)):
        work_openings[wid].append((day, item, qty))
        if item in item_sources:
            work_openings[item_sources[item]].append((day, None, qty))
    resource_facts = {
        kind: defaultdict(lambda: defaultdict(lambda: ZERO))
        for kind in ["labor", "equipment", "fuel", "balance"]
    }
    for row in (LaborFact.objects.none() if plan_only else LaborFact.objects.filter(
        company=user.company, construction_object__in=objects, date__range=(start, end)
    )).values("construction_object_id", "brigade_id", "date", "actual_workers"):
        if row["actual_workers"] is not None:
            resource_facts["labor"][(row["construction_object_id"], row["brigade_id"])][
                row["date"]
            ] += Decimal(row["actual_workers"])
    for row in (EquipmentFact.objects.none() if plan_only else EquipmentFact.objects.filter(
        company=user.company, construction_object__in=objects, date__range=(start, end)
    )).values(
        "construction_object_id",
        "equipment_type_id",
        "equipment_number",
        "date",
        "actual_count",
    ):
        resource_facts["equipment"][
            (
                row["construction_object_id"],
                row["equipment_type_id"],
                equipment_number(row),
            )
        ][row["date"]] += Decimal(row["actual_count"])
    for row in (FuelFact.objects.none() if plan_only else FuelFact.objects.filter(
        company=user.company, construction_object__in=objects, date__range=(start, end)
    )).values(
        "construction_object_id", "fuel_type", "date", "actual_liters", "actual_balance"
    ):
        key = (row["construction_object_id"], row["fuel_type"])
        resource_facts["fuel"][key][row["date"]] += row["actual_liters"]
        resource_facts["balance"][key][row["date"]] += row["actual_balance"]
    # Each SMG has its own facts. Rolling them into a parent GPR as well
    # would double count subobjects on the dashboard.
    if not plan_only and filters.get("mode") != "smg":
        from .hierarchy_services import rollup_subobject_facts
        rollup_subobject_facts(user, objects, sources, start, end, work_facts, resource_facts, work_openings)
    if not plan_only:
        from .macro_history import rollup_history_resources
        rollup_history_resources(user,sources,start,end,resource_facts)
    for kind, values in resource_facts.items():
        for key, by_day in list(values.items()):
            for day in suppressed_days.get(key[0], ()):
                by_day.pop(day, None)
            if filters.get("applied_smg_only") and not by_day:
                del values[key]
    result = []
    for obj in objects:
        suppressed = suppressed_days.get(obj.pk,set())
        if set(all_days)<=suppressed:continue
        available = sources.get(obj.pk, [])
        chosen = {
            day: next(
                (source for source in available if source.start <= day <= source.end and day not in suppressed),
                None,
            )
            for day in all_days
        }
        covered = {day for day, source in chosen.items() if source is not None}
        available = [
            source
            for source in available
            if any(selected is source for selected in chosen.values())
        ]
        work_specs = {}
        plan_index = {}
        resource_meta = {"labor": {}, "equipment": {}}
        resource_index = {"labor": {}, "equipment": {}, "fuel": {}, "balance": {}}
        resource_keys = {kind: set() for kind in ["labor", "equipment", "fuel"]}
        for source in available:
            idx = id(source)
            plan_index[idx] = {}
            for spec in source.snapshot.get("works", []):
                spec = current_cost_shares(spec, work_catalog.get(spec["id"]))
                work_specs.setdefault(spec["id"], spec)
                plan_index[idx][spec["id"]] = {
                    "spec": spec,
                    "daily": {
                        date.fromisoformat(r["date"]): Decimal(r["quantity"])
                        for r in spec.get("daily", [])
                    },
                    "items": defaultdict(lambda: defaultdict(lambda: ZERO)),
                }
                for row in spec.get("plans", []):
                    plan_index[idx][spec["id"]]["items"][row["item_id"]][
                        date.fromisoformat(row["date"])
                    ] += Decimal(row["quantity"])
            for kind in ["labor", "equipment"]:
                for key, meta in (
                    source.snapshot.get("catalogs", {}).get(kind, {}).items()
                ):
                    resource_meta[kind].setdefault(int(key), meta)
            for kind in ["labor", "equipment", "fuel"]:
                data = defaultdict(lambda: defaultdict(lambda: ZERO))
                balances = defaultdict(lambda: defaultdict(lambda: ZERO))
                for row in source.snapshot.get("resources", {}).get(kind, []):
                    if kind=="labor" and row.get('position_id'):
                        key=row['brigade_id'];meta=dict(resource_meta[kind].get(key,{}))
                        starred=row.get('is_replacement') or meta.get('is_replacement')
                        meta.update(name=row['label'].rstrip(' *')+(' *' if starred else ''),unit='чел.',is_replacement=starred)
                        resource_meta[kind][key]=meta
                    day = date.fromisoformat(row["date"])
                    key = (
                        row["brigade_id"]
                        if kind == "labor"
                        else (
                            (row["equipment_type_id"], equipment_number(row))
                            if kind == "equipment"
                            else row["fuel_type"]
                        )
                    )
                    field = (
                        "planned_workers"
                        if kind == "labor"
                        else (
                            "planned_count" if kind == "equipment" else "planned_liters"
                        )
                    )
                    value=row.get(field,row.get('planned_count') if kind=='labor' else None)
                    if value is not None:
                        data[key][day] += Decimal(str(value))
                    if kind == "fuel":
                        balances[key][day] += Decimal(
                            str(row.get("planned_balance") or 0)
                        )
                    resource_keys[kind].add(key)
                for row in source.snapshot.get("monthly_inputs", {}).get(
                    "resources", []
                ):
                    if row["kind"] == kind:
                        resource_keys[kind].add(
                            row["brigade_id"]
                            if kind == "labor"
                            else (
                                (
                                    row["equipment_type_id"],
                                    equipment_number(row),
                                )
                                if kind == "equipment"
                                else row["fuel_type"]
                            )
                        )
                resource_index[kind][idx] = data
                if kind == "fuel":
                    resource_index["balance"][idx] = balances
        selected_work_ids = {idx: set(entries) for idx, entries in plan_index.items()}
        def actual_visible(work_id, day):
            if day in suppressed:return False
            historical = work_specs.get(work_id,{})
            if historical.get('history_end') and day > date.fromisoformat(historical['history_end']):return False
            selected=chosen.get(day)
            ids=selected_work_ids[id(selected)] if selected else set()
            parent=source_parents.get(work_id)
            if parent:
                return work_id in ids or bool(parent not in ids and ids.intersection(parent_sources[parent]))
            if work_id in parent_sources:
                return work_id in ids or not ids.intersection(parent_sources[work_id])
            return True

        for work_id, work in work_catalog.items():
            historical_link = next((link for source in available for link in source.snapshot.get('macro_history_sources',[]) if link['object_id']==work.section.construction_object_id),None)
            if historical_link and work_id not in work_specs and any(start<=day<=end and historical_link['start']<=day.isoformat()<=historical_link['end'] for day,_,_ in work_facts[work_id]):
                inherited=work_specification(work)
                inherited.update(history_source_object_id=historical_link['object_id'],history_end=historical_link['end'])
                work_specs[work_id] = current_cost_shares(inherited, work)
            if work.section.construction_object_id == obj.pk and any(
                start <= day <= end and actual_visible(work_id, day) for day, _, _ in work_facts[work_id]
            ):
                if work_id not in work_specs:
                    spec = work_specification(work, items=work.items.all(), prices=actual_prices[work_id])
                    work_specs[work_id] = current_cost_shares(spec, work)
        valuation_warnings=[]
        sections = []
        if "works" in filters["sections"]:
            rows = []
            for work_id, stored in work_specs.items():
                spec = dict(stored)
                work = work_catalog.get(work_id)
                if "group_name" not in spec:
                    spec.update(
                        group_id=work.work_group_id if work else None,
                        group_name=work.work_group.name if work and work.work_group_id else "Без группы",
                    )
                if not work_matches(spec, filters, work):
                    continue
                if spec['kind']=='COMPOSITE' and Decimal(str(spec.get('unit_price') or 0))>0 and share_total(spec) != 100:
                    percent = format(share_total(spec), '.2f').replace('.', ',')
                    valuation_warnings.append({
                        'text': (f"{spec['name']}: сумма долей стоимости работ должна быть 100%. "
                                 f"Сейчас распределено {percent}%. Оценочная стоимость рассчитана "
                                 "по введённым долям. Реальная стоимость по составляющим пока не распределена."),
                        'url':reverse('works:work_detail',args=[work_id]) if work else '',
                        'facility':spec.get('complex_object_name') or (
                            work.complex_object.name if work and work.complex_object_id else ''),
                        'work_id':work_id,
                    })
                actual_rows = work_facts[work_id]
                actual_by_item = defaultdict(dict)
                actual_days = set()
                for day, item, quantity in actual_rows:
                    if start <= day <= end and actual_visible(work_id, day):
                        actual_by_item[item][day] = (
                            actual_by_item[item].get(day, ZERO) + quantity
                        )
                        actual_days.add(day)
                series_cache = {}
                plan, fact, money, actual_money = {}, {}, {}, {}
                priced = False
                for day in all_days:
                    source = chosen[day]
                    entry = plan_index[id(source)].get(work_id) if source else None
                    plan[day] = (
                        entry["daily"].get(day, empty_plan_value(source, day))
                        if entry
                        else empty_plan_value(source, day)
                    )
                    day_spec = entry["spec"] if entry else spec
                    rate = rate_on(day_spec.get("revenue_prices", []), day, Decimal(day_spec.get("unit_price") or 0))
                    priced = priced or rate > ZERO
                    money[day] = plan[day] * rate if plan[day] is not None else None
                    if plan_only:
                        continue
                    fingerprint = (
                        day_spec["kind"],
                        day_spec["allow_fractional"],
                        tuple((i["id"], i["norm"]) for i in day_spec.get("items", [])),
                    )
                    if fingerprint not in series_cache:
                        series_cache[fingerprint] = cumulative_fact_series(
                            day_spec, actual_rows, work_openings[work_id]
                        )
                    if day in actual_days:
                        fact[day] = (
                            series_cache[fingerprint].get(day, {}).get("daily", ZERO)
                        )
                    if day in fact:
                        fact_rate = rate_on(actual_prices[work_id], day, work.unit_price if work else Decimal(day_spec.get("unit_price") or 0))
                        priced = priced or fact_rate > ZERO
                        actual_money[day] = fact[day] * fact_rate
                children = []
                items = {item["id"]: item for item in spec.get("items", [])}
                for source in available:
                    entry = plan_index[id(source)].get(work_id)
                    if entry:
                        for item in entry["spec"].get("items", []):
                            items.setdefault(item["id"], item)
                if spec["kind"] == "COMPOSITE" and not filters.get("dashboard_compact"):
                    for item_id, item in items.items():
                        item_plan = {}
                        for day in all_days:
                            source = chosen[day]
                            entry = (
                                plan_index[id(source)].get(work_id) if source else None
                            )
                            item_plan[day] = (
                                entry["items"][item_id].get(
                                    day, empty_plan_value(source, day)
                                )
                                if entry
                                else empty_plan_value(source, day)
                            )
                        children.append(
                            make_row(
                                f"w{work_id}-i{item_id}",
                                item["name"],
                                item["unit"],
                                item_plan,
                                actual_by_item[item_id],
                                buckets,
                            )
                        )
                row = make_row(
                    f"o{obj.pk}-w{work_id}", spec["name"], spec["unit"],
                    plan, fact, buckets, children=children,
                )
                if filters.get("dashboard_components") and spec["kind"] == "COMPOSITE":
                    # Preserve sparse, item-level quantities for the dashboard's
                    # different layouts without building a second full matrix.
                    item_plans = defaultdict(dict)
                    for source in available:
                        entry = plan_index[id(source)].get(work_id)
                        if entry:
                            for item_id, values in entry["items"].items():
                                item_plans[item_id].update(
                                    (day, qty) for day, qty in values.items() if chosen.get(day) is source
                                )
                    # Keep historical entries even when archived. A sibling with
                    # no quantities is relevant only if it receives revenue.
                    has_revenue = any(money.values()) or any(actual_money.values())
                    row["component_items"] = [
                        {**item, "plan": item_plans[item_id], "fact": actual_by_item[item_id]}
                        for item_id, item in items.items()
                        if filters.get("work_items") or item_plans[item_id] or actual_by_item[item_id]
                        or (has_revenue and Decimal(str(item["weight"])) > 0)
                    ]
                    row["catalog_item_count"] = len(work.items.all()) if work else len(items)
                    row["weight_total"] = share_total(spec)
                if work_openings[work_id] and not plan_only:
                    initial_totals = defaultdict(lambda: ZERO)
                    for _, item_id, qty in work_openings[work_id]:
                        initial_totals[item_id] += qty
                    row['incoming_quantity'] = quantity_from_totals(spec, initial_totals)
                    accumulated = cumulative_fact_series(spec, actual_rows, work_openings[work_id])
                    row['completed_quantity'] = next(reversed(accumulated.values()))['cumulative'] if accumulated else ZERO
                row["has_amount"] = priced
                if priced:
                    for cell, bucket in zip(row["cells"], buckets):
                        amount, _, _ = aggregate(money, bucket["dates"], "sum")
                        cell["amount"] = amount.quantize(Decimal("0.01")) if amount is not None else None
                    amount, _, _ = aggregate(money, all_days, "sum")
                    row["total"]["amount"] = amount.quantize(Decimal("0.01")) if amount is not None else None
                    if not plan_only:
                        for cell, dates in [*[(cell, bucket["dates"]) for cell, bucket in zip(row["cells"], buckets)], (row["total"], all_days)]:
                            fact_amount, _, _ = aggregate(actual_money, dates, "sum")
                            cell["fact_amount"] = fact_amount
                            cell["delta_amount"] = fact_amount - cell["amount"] if fact_amount is not None and cell["amount"] is not None else None
                add_valuations(row,children,spec,chosen,plan_index,work_id,actual_by_item,actual_prices,work,all_days,buckets,money,actual_money,plan_only,filters.get('money_basis','real'))
                row['decomposition']={'complex_object_id':spec.get('complex_object_id') or (work.complex_object_id if work else None),'complex_object_name':spec.get('complex_object_name') or (work.complex_object.name if work and work.complex_object_id else None),'package_id':work_id,'package_name':spec['name'],'kind':spec['kind']}
                group_label = (
                    spec.get("section_name") or (work.section.name if work else "Без раздела")

                )
                if filters.get('work_order')=='catalogue':
                    from types import SimpleNamespace
                    from .plan_workbench import locate_hierarchy
                    entry=SimpleNamespace(metadata=spec,label=row['label'])
                    locate_hierarchy(entry,work)
                    path=[{'key':entry.hierarchy_section_key,'label':entry.hierarchy_section_name},
                          {'key':entry.hierarchy_object_key,'label':entry.hierarchy_object_name}]
                else:
                    path = [row["label"], group_label] if filters.get("work_order") == "work_section" else [group_label]
                rows.append((path, row))
            rows = reorder_work_rows(rows, filters.get("work_levels"), filters.get("money_basis", "real"))
            work_groups = grouped(rows)
            def work_totals(node):
                all_rows = list(node['rows'])
                for child in node['children']: all_rows.extend(work_totals(child))
                attach_money_totals(node, all_rows)
                node['calendar_totals']=calendar_work_totals(all_rows)
                volumes = {}
                for row in all_rows:
                    value = row['total'].get('plan')
                    if value is not None:
                        unit = row.get('unit') or 'ед.'
                        volumes[unit] = volumes.get(unit, ZERO) + value
                node['work_volumes'] = [{'unit': unit, 'quantity': quantity} for unit, quantity in sorted(volumes.items())]
                return all_rows
            for node in work_groups:
                work_totals(node)
            work_section = {"kind": "works", "label": "Работы", "groups": work_groups}
            attach_money_totals(work_section, [row for _, row in rows])
            work_section['calendar_totals']=calendar_work_totals([row for _,row in rows])
            sections.append(work_section)
        for kind, label in [
            ("labor", "Должность"),
            ("equipment", "Техника"),
            ("fuel", "ГСМ"),
        ]:
            if kind not in filters["sections"]:
                continue
            rows = []
            for fact_key in resource_facts[kind]:
                if fact_key[0] == obj.pk:
                    resource_keys[kind].add(
                        fact_key[1] if kind != "equipment" else fact_key[1:]
                    )
            ids = {key[0] for key in resource_keys[kind]} if kind == 'equipment' else resource_keys[kind]
            catalogue = catalogue_links(user.company, resource_ids={kind: ids})
            for key in sorted(resource_keys[kind], key=str):
                if kind == "labor":
                    row = brigade_catalog.get(key)
                    meta = dict(resource_meta[kind].get(key) or (
                        {
                            "name": row.name,
                            "unit": row.unit,
                            "macro_group_id": row.macro_group_id,
                            "macro_group_name": (
                                row.macro_group.name
                                if row.macro_group_id
                                else "Без макрогруппы"
                            ),
                            "group_id": row.group_id,
                            "group_name": (
                                row.group.name if row.group_id else "Без группы"
                            ),
                        }
                        if row
                        else {"name": "Удалённая бригада", "unit": "чел."}
                    ))
                    if plan_only and not filters.get('consolidated') and row:
                        # Classification is a current catalogue property; approved
                        # quantities, labels, units and prices stay in the snapshot.
                        meta.update(group_id=row.group_id,group_name=row.group.name if row.group_id else 'Без группы')
                    if (
                        filters.get("labor_q", "").casefold().strip()
                        not in meta["name"].casefold()
                    ):
                        continue
                    if (
                        filters.get("macro_group")
                        and filters["macro_group"].pk != meta.get("macro_group_id")
                        or filters.get("brigade_group")
                        and filters["brigade_group"].pk != meta.get("group_id")
                        or filters.get("brigade_group_ids")
                        and meta.get("group_id") not in filters["brigade_group_ids"]
                    ):
                        continue
                    path = [meta.get("group_name") or "Без группы"]
                    identity = (obj.pk, key)
                    row_label, unit = meta["name"], meta.get("unit", "чел.")
                elif kind == "equipment":
                    pk, number = key
                    row = equipment_catalog.get(pk)
                    meta = dict(resource_meta[kind].get(pk) or (
                        {
                            "name": row.name,
                            "unit": row.unit,
                            "category_id": row.category_id,
                            "category_name": (
                                row.category.name
                                if row.category_id
                                else "Без группы"
                            ),
                        }
                        if row
                        else {"name": "Удалённый вид техники", "unit": "ед."}
                    ))
                    if plan_only and not filters.get('consolidated') and row:
                        from apps.resources.equipment_catalogue import category_for
                        category=category_for(row,user.company)
                        meta.update(category_id=category.pk if category else None,category_name=category.name if category else 'Без группы')
                    display_name = meta["name"]
                    if filters.get("dashboard_compact") and display_name == UNCLASSIFIED:
                        display_name = "Техника УАТ без категории"
                    row_label, unit = (display_name + " " + number).strip(), meta.get(
                        "unit", "ед."
                    )
                    query = filters.get("equipment_q", "").casefold().strip()
                    original_label = (meta["name"] + " " + number).strip()
                    if query not in row_label.casefold() and query not in original_label.casefold():
                        continue
                    if filters.get("equipment_category") and filters["equipment_category"].pk != meta.get("category_id"):
                        continue
                    if filters.get("equipment_category_ids") and meta.get("category_id") not in filters["equipment_category_ids"]:
                        continue
                    path, identity = [meta.get("category_name") or "Без группы"], (
                        obj.pk,
                        pk,
                        number,
                    )
                else:
                    if filters.get("fuel_type") and filters["fuel_type"] != key:
                        continue
                    row_label, unit = (
                        str(dict(FuelFact.FUEL_TYPE_CHOICES).get(key, key)),
                        "л",
                    )
                    path, identity = [row_label], (obj.pk, key)
                plan = {
                    day: resource_plan_value(resource_index, chosen, kind, key, day)
                    for day in all_days
                }
                fact = resource_facts[kind].get(identity, {})
                operation = "sum" if kind == "fuel" else "average"
                resource_row=make_row(f"o{obj.pk}-{kind}-{key}",row_label if kind != "fuel" else "Расход",unit,plan,fact,buckets,operation)
                if kind == "labor" and filters.get("dashboard_compact"):
                    # SMG position rows can have only a label in the snapshot.
                    # Use the same current classification for planned and actual days.
                    resource_row["staff_groups"] = (
                        row.group.name if row and row.group_id else meta.get("group_name"),
                        row.macro_group.name if row and row.macro_group_id else meta.get("macro_group_name"),
                    )
                resource_row.update(catalogue(kind,key if kind=='labor' else pk if kind=='equipment' else None))
                rows.append((path,resource_row))
                if kind == "fuel":
                    balance = {
                        day: resource_plan_value(
                            resource_index, chosen, "balance", key, day
                        )
                        for day in all_days
                    }
                    rows.append(
                        (
                            path,
                            make_row(
                                f"o{obj.pk}-balance-{key}",
                                "Остаток",
                                unit,
                                balance,
                                resource_facts["balance"].get(identity, {}),
                                buckets,
                                "last",
                            ),
                        )
                    )
            groups=grouped(rows)
            from apps.resources.group_order import order_key
            order=order_key(user.company,kind) if kind in {'labor','equipment'} else None
            if order:groups.sort(key=lambda node:order(node['label']))
            sections.append({"kind": kind, "label": label, "groups": groups})
        for section in sections:
            if section["kind"] != "works" and not filters.get("dashboard_compact"):
                section["subtotals"] = add_resource_subtotals(section["groups"])
                section["calendar_totals"]=section["subtotals"]
                section["total_node"] = {
                    "label": "Итого: " + section["label"], "children": [],
                    "rows": section["subtotals"],
                } if section["subtotals"] else None
        used = [s for s in available if any(chosen[day] is s for day in all_days)]
        warning_entries = list(valuation_warnings)
        warnings = [warning['text'] for warning in warning_entries]
        for source in used:
            if source.member:
                if source.version.status not in ["APPROVED", "COMPLETED"]:
                    text=f"План объекта v{source.version.version_number} возвращён на доработку. Используется сохранённый снимок сводной версии."
                    warnings.append(text);warning_entries.append({'text':text,'url':''})
                elif (
                    source.member.review_id
                    and source.member.review.number != source.version.approval_round
                ):
                    text=f"План объекта v{source.version.version_number} пересогласован. Используется сохранённый раунд сводной версии."
                    warnings.append(text);warning_entries.append({'text':text,'url':''})
        # The dashboard labels the missing SMG months next to each object.
        if len(covered) < len(all_days) and filters.get("mode") != "smg":
            text = (f"План покрывает {len(covered)} из {len(all_days)} дней периода." if covered
                    else "Согласованный план для выбранного периода отсутствует; план показан прочерком.")
            warnings.append(text)
            warning_entries.append({"text": text, "url": ""})
        result.append(
            {
                "object": obj,
                "name": (
                    used[0].snapshot.get("object_name", obj.name)
                    if used and used[0].member
                    else obj.name
                ),
                "sections": sections,
                "sources": used,
                "warnings": warnings,
                "warning_entries": warning_entries,
            }
        )
    return {
        "objects": result,
        "columns": buckets,
        "daily": bool(filters.get("month")),
        "start": start,
        "end": end,
        "column_count": 1 + (1 if plan_only else 3) * (len(buckets) + 1),
        "plan_only": plan_only,
        "money_basis": filters.get("money_basis") or "real",
        "money_basis_label": "Оценочная стоимость — по долям стоимости работ" if filters.get("money_basis")=="estimated" else "Реальная стоимость — по выполненному объёму комплекса",
    }


def add_resource_subtotals(nodes):
    rows = []
    for node in nodes:
        child_rows = add_resource_subtotals(node["children"])
        node["subtotals"] = resource_subtotal_rows(node["rows"] + child_rows)
        node["calendar_totals"]=node["subtotals"]
        rows.extend(node["rows"] + child_rows)
    return resource_subtotal_rows(rows)


def resource_subtotal_rows(rows):
    by_type = defaultdict(list)
    for row in rows:
        by_type[(row["operation"], row["unit"])].append(row)
    result = []
    for (operation, unit), entries in by_type.items():
        def cell_sum(cells):
            values = {}
            for key in ("plan", "fact"):
                known = [cell[key] for cell in cells if cell[key] is not None]
                values[key] = sum(known, ZERO) if known else None
            values["delta"] = values["fact"] - values["plan"] if all(values[key] is not None for key in ("plan", "fact")) else None
            values["partial"] = any(cell.get("partial") or cell["fact"] is None for cell in cells)
            return values
        result.append({
            "label": "Итого: остаток" if operation == "last" else "Итого: расход" if unit == "л" else "Итого",
            "unit": unit, "operation": operation, "children": [],
            "cells": [cell_sum([row["cells"][index] for row in entries]) for index in range(len(entries[0]["cells"]))],
            "total": cell_sum([row["total"] for row in entries]),
        })
    return result


def attach_money_totals(target, rows):
    priced_rows = [row for row in rows if row.get("has_amount")]
    target['money_precision']='2g' if any(row.get('money_precision')=='2g' for row in priced_rows) else '0g'
    target["has_amount"] = any(cell.get("amount") or cell.get("fact_amount") for row in priced_rows for cell in row["cells"])
    for key in ("amount", "fact_amount"):
        values = [row["total"].get(key) for row in priced_rows if row["total"].get(key) is not None]
        target[key] = sum(values, ZERO) if values else None
    target["delta_amount"] = target["fact_amount"] - target["amount"] if all(target[key] is not None for key in ("amount", "fact_amount")) else None


def calendar_work_totals(rows):
    """Work-group headers contain money only; physical units stay in work rows."""
    if not rows:return []
    priced=[row for row in rows if row.get('has_amount')]
    def money(cells):
        values={}
        for target,source in [('plan','amount'),('fact','fact_amount')]:
            known=[cell[source] for cell in cells if cell.get(source) is not None]
            values[target]=sum(known,ZERO) if known else None
        values['delta']=values['fact']-values['plan'] if all(values[key] is not None for key in ['plan','fact']) else None
        return values
    return [{'label':'Стоимость','unit':'₽','operation':'sum','children':[],
        'cells':[money([row['cells'][index] for row in priced]) for index in range(len(rows[0]['cells']))],
        'total':money([row['total'] for row in priced])}]
