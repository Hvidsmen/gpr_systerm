from core.permissions import require_roles, PLAN_ROLES
"""Period planning from monthly inputs, with immutable baseline and forecasts."""

from collections import defaultdict
from itertools import chain
from copy import deepcopy
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Max
from django.utils import timezone

from apps.projects.models import ConstructionObject
from apps.works.models import ProjectWork
from apps.works.progress import (
    cumulative_series,
    work_specification,
    quantity_from_totals,
)
from apps.production.models import (
    DailyFact,
    LaborFact,
    EquipmentFact,
    FuelFact,
    LegacyResourceRecord,
)
from .approval_workflow import baseline_snapshot, current_review
from .models import (
    PlanningWorkspace,
    GlobalPlanVersion,
    WorkMonthAllocation,
    ResourceMonthAllocation,
    CalendarDay,
    ProductionCalendar,
    LoadProfile,
)
from .global_services import json_copy, json_ready_in_place

ZERO = Decimal("0")


def month_start(day):
    return day.replace(day=1)


def months_between(start, end):
    cursor = month_start(start)
    result = []
    while cursor <= end:
        result.append(cursor)
        if (cursor.year, cursor.month) == (end.year, end.month):
            break
        cursor = date(cursor.year + cursor.month // 12, cursor.month % 12 + 1, 1)
    return result


def month_bounds(workspace, month):
    return max(workspace.start_date, month), min(
        workspace.end_date,
        date(month.year, month.month, monthrange(month.year, month.month)[1]),
    )


def allocate(total, weights, quantum=Decimal(".001")):
    """Round downward and put the exact remainder on the last nonzero weight."""
    total = Decimal(total).quantize(quantum)
    weights = [Decimal(str(w)) for w in weights]
    if total < 0 or any(not w.is_finite() or w < 0 for w in weights):
        raise ValidationError(
            "Объёмы и веса распределения должны быть неотрицательными."
        )
    if not weights or sum(weights) == 0:
        if total:
            raise ValidationError(
                "Невозможно распределить ненулевой остаток по нулевым пропорциям."
            )
        return [ZERO for _ in weights]
    result = [
        (total * w / sum(weights)).quantize(quantum, rounding=ROUND_DOWN)
        for w in weights
    ]
    result[max(i for i, w in enumerate(weights) if w)] += total - sum(result)
    return result


def working_days(workspace, month):
    start, end = month_bounds(workspace, month)
    calendar = ProductionCalendar.objects.filter(
        company=workspace.company, year=month.year, is_default=True
    ).first()
    if not calendar:
        raise ValidationError(f"Нужен календарь по умолчанию на {month.year} год.")
    days = list(
        CalendarDay.objects.filter(
            company=workspace.company,
            calendar=calendar,
            date__range=(start, end),
            is_working=True,
        )
        .order_by("date")
        .values_list("date", flat=True)
    )
    if not days:
        raise ValidationError(
            f"В {month:%m.%Y} нет рабочих дней внутри периода. Настройте календарь."
        )
    return days


def captured_profile(profile):
    if not profile:
        return []
    percentages = [row.percentage for row in profile.items.all()]
    if not percentages or sum(percentages) <= 0 or any(p < 0 for p in percentages):
        raise ValidationError(
            f"Профиль «{profile}» должен содержать положительную сумму неотрицательных процентов."
        )
    return [str(value) for value in percentages]


def profile_weights(percentages, count):
    if not percentages:
        return [Decimal("1")] * count
    return [
        Decimal(percentages[min(i * len(percentages) // count, len(percentages) - 1)])
        for i in range(count)
    ]


def work_rows(workspace, spec, month, quantity, override_profile=None, item_quantities=None, *, day_cache=None, selected_item_ids=None):
    quantity = Decimal(str(quantity))
    if quantity == 0 and not any(Decimal(str(value)) for value in (item_quantities or {}).values()):
        return []
    if day_cache is None:
        days = working_days(workspace, month)
    else:
        if month not in day_cache:
            day_cache[month] = working_days(workspace, month)
        days = day_cache[month]
    override = captured_profile(override_profile) if override_profile else None
    items = (
        spec["items"]
        if spec["kind"] == "COMPOSITE"
        else [{"id": None, "norm": "1", "weight": "100"}]
    )
    rows = []
    for item in items:
        if selected_item_ids and item["id"] not in selected_item_ids:continue
        percentages = (
            override
            if override is not None
            else spec.get("profiles", {}).get(str(item["id"]), [])
        )
        weights = profile_weights(percentages, len(days))
        item_total = Decimal(item_quantities[str(item["id"])]) if item_quantities else quantity * Decimal(item["norm"])
        quantities = allocate(
            item_total,
            weights,
            Decimal(".000001") if spec["kind"] == "COMPOSITE" else Decimal(".001"),
        )
        values = allocate(
            item_total / Decimal(item["norm"]) * Decimal(spec["unit_price"]) * Decimal(item["weight"]) / 100,
            weights,
            Decimal(".01"),
        )
        rows += [
            {
                "date": day.isoformat(),
                "item_id": item["id"],
                "quantity": str(qty),
                "value": str(value),
                "origin": "PLAN",
            }
            for day, qty, value in zip(days, quantities, values)
        ]
    return rows


def specification(work, selected_item_ids=None, *, prices=None):
    from .work_selection import select_spec
    items = list(work.items.all())
    spec = select_spec(work_specification(work, items=items, prices=prices),selected_item_ids)
    quantity_from_totals(spec, {})
    spec["profiles"] = (
        {str(item.pk): captured_profile(item.load_profile) for item in items if not selected_item_ids or item.pk in selected_item_ids}
        if work.kind == "COMPOSITE"
        else {"None": captured_profile(work.load_profile)}
    )
    spec["versions"] = []
    return spec


def work_fact_rows(version, spec, before):
    rows = DailyFact.objects.filter(
        company=version.company, project_work_id=spec["id"], date__lt=before
    ).order_by("date", "pk")
    return work_opening_rows(version, spec, before - timedelta(days=1)) + [
        {
            "date": r.date.isoformat(),
            "item_id": r.work_item_id,
            "quantity": str(r.actual_quantity),
            "value": str(r.actual_value),
            "origin": "FACT",
            "fact_id": r.pk,
        }
        for r in rows
    ]


def work_openings_by_id(version, work_ids, until):
    from apps.production.work_opening import opening_rows
    result = defaultdict(list)
    for work_id, day, item, qty in opening_rows(version.company, work_ids, until):
        result[work_id].append({"date": day.isoformat(), "item_id": item, "quantity": str(qty),
                                "value": "0", "origin": "OPENING"})
    return result


def work_opening_rows(version, spec, until):
    return work_openings_by_id(version, [spec["id"]], until)[spec["id"]]


def finalize_work(spec, rows, workspace, context=None):
    spec = deepcopy(spec)
    rows = sorted(rows, key=lambda r: (r["date"], r["item_id"] or 0))
    context = context or []
    from apps.works.progress import cumulative_fact_series
    def tuples(records):
        return [(date.fromisoformat(r['date']), r['item_id'], Decimal(r['quantity'])) for r in records]
    incoming = [r for r in context + rows if r.get('origin') == 'OPENING']
    ordinary = [r for r in context + rows if r.get('origin') != 'OPENING']
    series = cumulative_fact_series(spec, tuples(ordinary), tuples(incoming))
    ordinary_days = {r["date"] for r in ordinary}
    spec["plans"] = [r for r in rows if r.get("origin") != "OPENING"]
    spec["context_plans"] = context + [r for r in rows if r.get("origin") == "OPENING"]
    spec["daily"] = [
        {
            "date": day.isoformat(),
            "quantity": str(values["daily"]),
            "cumulative": str(values["cumulative"]),
        }
        for day, values in series.items()
        if workspace.start_date <= day <= workspace.end_date and day.isoformat() in ordinary_days
    ]
    return spec


RESOURCE_CONFIG = {
    "labor": (
        "planned_hours",
        "actual_hours",
        LaborFact,
        ["brigade_id"],
        "planned_workers",
        "actual_workers",
    ),
    "equipment": (
        "planned_machine_hours",
        "machine_hours",
        EquipmentFact,
        ["equipment_type_id", "equipment_number"],
        "planned_count",
        "actual_count",
    ),
    "fuel": (
        "planned_liters",
        "actual_liters",
        FuelFact,
        ["fuel_type", "equipment_ref"],
        None,
        None,
    ),
}


def resource_identity(row, kind):
    return tuple(row.get(key) for key in RESOURCE_CONFIG[kind][3])


def resource_input(row):
    result = {
        "profile": [],
        "crew_data": deepcopy(row.crew_data),
        "month": row.month.isoformat(),
        "kind": row.kind,
        "brigade_id": row.brigade_id,
        "equipment_type_id": row.equipment_type_id,
        "equipment_number": row.equipment_number,
        "fuel_type": row.fuel_type,
        "equipment_ref": row.equipment_ref,
        "count": row.count,
        "hours": str(row.hours),
        "liters": str(row.liters),
        "balance": str(row.balance),
        "rate": str(row.rate),
        "label": (
            str(row.brigade)
            if row.kind == "labor"
            else (
                str(row.equipment_type)
                if row.kind == "equipment"
                else row.get_fuel_type_display()
            )
        ),
    }

    if row.kind!='fuel':
        selected=[{'work_id':link.work_id,'work_item_id':link.work_item_id} for link in row.graph_links.all()]
        if selected:result['work_targets']=selected
    return result


def resource_rows(workspace, source, month, total=None, days=None, rate=None):
    kind = source["kind"]
    amount = (
        Decimal(source["liters"] if kind == "fuel" else source["hours"])
        if total is None
        else total
    )
    count = source["count"] if kind != "fuel" else 0
    if not amount and not count and not Decimal(str(source.get("balance") or 0)):
        return []
    start, end = month_bounds(workspace, month)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    amounts = allocate(amount, [Decimal("1")] * len(days), Decimal(".01"))
    field = RESOURCE_CONFIG[kind][0]
    result = []
    for day, value in zip(days, amounts):
        row = {key: source[key] for key in RESOURCE_CONFIG[kind][3]}
        row.update(
            date=day.isoformat(), label=source["label"], comment="", origin="PLAN"
        )
        row[field] = str(value)
        if kind == "fuel":
            row["planned_balance"] = str(source.get("balance") or 0)
        row["price_per_liter" if kind == "fuel" else "hourly_rate"] = (
            source["rate"] if rate is None else rate
        )
        if kind != "fuel":
            row[RESOURCE_CONFIG[kind][4]] = count
        if source.get('work_targets'):
            row['work_targets']=deepcopy(source['work_targets'])
            row['work_id']=source['work_targets'][0]['work_id'];row['work_item_id']=source['work_targets'][0].get('work_item_id')
        if kind=='equipment' and source.get('crew_data',{}).get('shifts_per_day'):
            row['shifts_per_day']=source['crew_data']['shifts_per_day']
        if kind=='equipment' and 'members' in source.get('crew_data',{}):row['table_crew']=deepcopy(source['crew_data']['members'])
        if kind=='labor' and 'count' in source.get('crew_data',{}):row['table_crew_count']=source['crew_data']['count']
        result.append(row)
    return result


def resource_facts(version, before):
    result = {kind: [] for kind in RESOURCE_CONFIG}
    for kind, (
        plan_field,
        actual_field,
        model,
        identity,
        plan_count,
        actual_count,
    ) in RESOURCE_CONFIG.items():
        for fact in model.objects.filter(
            company=version.company,
            construction_object=version.construction_object,
            date__gte=version.start_date,
            date__lt=before,
        ).order_by("date", "pk"):
            row = {key: getattr(fact, key) for key in identity}
            row.update(
                date=fact.date.isoformat(),
                label=(
                    str(fact.brigade)
                    if kind == "labor"
                    else (
                        str(fact.equipment_type)
                        if kind == "equipment"
                        else fact.get_fuel_type_display()
                    )
                ),
                comment=fact.comment,
                origin="FACT",
                fact_id=fact.pk,
            )
            row[plan_field] = str(getattr(fact, actual_field) or 0)
            if kind == "fuel":
                row["planned_balance"] = str(fact.actual_balance)
            row["price_per_liter" if kind == "fuel" else "hourly_rate"] = str(
                getattr(fact, "price_per_liter" if kind == "fuel" else "hourly_rate")
                or 0
            )
            if plan_count:
                row[plan_count] = getattr(fact, actual_count) or 0
            result[kind].append(row)
    return result


def check_inputs(version):
    if LegacyResourceRecord.objects.filter(
        company=version.company, resolved=False
    ).exists():
        raise ValidationError(
            "Сначала завершите перенос ресурсных записей без объекта."
        )
    # Persisted rows already satisfy database foreign keys and unique constraints.
    # Validate their contents and ownership without repeating existence queries.
    status = GlobalPlanVersion.objects.values_list("status", flat=True).get(pk=version.pk)
    for row in chain(
        version.work_allocations.select_related(
            "company", "work__section", "work__complex_object", "load_profile"
        ).prefetch_related("work__items").iterator(chunk_size=1000),
        version.resource_allocations.select_related(
            "company", "brigade", "equipment_type", "load_profile"
        ).iterator(chunk_size=1000),
    ):
        # Every row comes from this version; do not join its potentially huge JSON
        # snapshot into every allocation row or reload the baseline per allocation.
        row.version = version
        foreign_keys = [field for field in row._meta.fields if field.many_to_one]
        for field in foreign_keys:
            models.Field.validate(field, getattr(row, field.attname), row)
        row._validated_workspace_status = status
        row.full_clean(
            exclude=[field.name for field in foreign_keys],
            validate_unique=False,
            validate_constraints=False,
        )


def build_workspace_snapshot(version, *, validate_inputs=True):
    from apps.works.prices import freeze_prices
    from apps.resources.brigade_merge import normalize_resource_snapshot
    snapshot = _build_workspace_snapshot(version, validate_inputs=validate_inputs)
    from .work_resources import apply_snapshot
    snapshot = apply_snapshot(version,snapshot)
    snapshot = freeze_prices(normalize_resource_snapshot(snapshot, version.company, in_place=True), version.company, in_place=True)
    from apps.works.prices import reprice_plan_rows
    from .estimate_review import review_period
    start,end=review_period(version)
    for spec in snapshot.get('works',[]):
        reprice_plan_rows(spec,spec.get('plans',[]),start=start,end=end)
    if version.workspace.continued_from_review_id:
        from .continuation import merge_history
        snapshot = merge_history(version, snapshot)
    if version.workspace.is_macro_consolidation:
        from .macro_history import merge_macro_history
        snapshot = merge_macro_history(version,snapshot)
    return json_ready_in_place(snapshot)


def _build_workspace_snapshot(version, *, validate_inputs=True):
    workspace = version.workspace
    if validate_inputs:
        check_inputs(version)
    from apps.works.models import WorkMergePlanRevision
    from apps.works.merge_planning import input_fingerprint
    revision=WorkMergePlanRevision.objects.filter(company=version.company,target_version=version).first()
    if revision and revision.seed_snapshot and revision.seed_snapshot.get('_merge_input_fingerprint') == input_fingerprint(version):
        return deepcopy(revision.seed_snapshot)
    inputs = version.work_allocations.select_related("work", "load_profile")
    if version.version_kind == "BASELINE":
        from apps.works.models import ProjectWorkItem
        inputs = inputs.select_related("work__load_profile","work__complex_object").prefetch_related(
            models.Prefetch("work__items", queryset=ProjectWorkItem.objects.select_related("load_profile")),
            "work__items__load_profile__items", "work__load_profile__items", "load_profile__items"
        )
    inputs = list(inputs)
    resources = [
        resource_input(r)
        for r in version.resource_allocations.select_related(
            "brigade", "equipment_type"
        ).prefetch_related("graph_links")
    ]
    if version.version_kind == "BASELINE":
        if not inputs and not resources and not version.resource_assignments.exists() and not workspace.continued_from_review_id and not workspace.is_macro_consolidation:
            raise ValidationError("Добавьте месячные планы работ или ресурсов.")
        works = []
        day_cache = {}
        allocations_by_work = defaultdict(list)
        for allocation in inputs:
            allocations_by_work[allocation.work_id].append(allocation)
        from .plan_finance import prices_for
        prices = prices_for(version.company, allocations_by_work.keys())
        openings = work_openings_by_id(version, allocations_by_work.keys(), workspace.end_date)
        for work_id, allocations in sorted(allocations_by_work.items()):
            work = allocations[0].work
            from .work_selection import union_selection
            spec = specification(work,union_selection(allocations),prices=prices[work_id])
            rows = []
            for allocation in allocations:
                if allocation.work_id == work_id:
                    rows += allocation.daily_override if allocation.daily_override is not None else work_rows(
                        workspace,
                        spec,
                        allocation.month,
                        allocation.quantity,
                        allocation.load_profile,
                        allocation.item_quantities,
                        day_cache=day_cache, selected_item_ids=allocation.selected_item_ids,
                    )
            works.append(finalize_work(spec, rows, workspace, openings[work_id]))
        resource_plans = {kind: [] for kind in RESOURCE_CONFIG}
        for source in resources:
            resource_plans[source["kind"]] += resource_rows(
                workspace, source, date.fromisoformat(source["month"])
            )
        warnings = []
    else:
        baseline = workspace.baseline_version
        if not baseline or (not version.baseline_review_id and not baseline.is_immutable):
            raise ValidationError("Сначала утвердите базовую версию периода.")
        from apps.works.merge_planning import transform_snapshot
        base = transform_snapshot(baseline_snapshot(version), version.company)
        # Captured, dated work-resource assignments are not monthly proportional inputs.
        # Forecast ordinary resources, then restore untouched future assignments by date.
        from .estimate_review import review_period
        edit_start,edit_end=review_period(version)
        future_assigned={kind:[r for r in base.get('resources',{}).get(kind,[]) if r.get('assignment_key') and r['date']>edit_end.isoformat()] for kind in ['labor','equipment']}
        for kind in ['labor','equipment']:
            base.get('resources',{}).setdefault(kind,[])[:]=[r for r in base.get('resources',{}).get(kind,[]) if not r.get('assignment_key')]
        works, resource_plans, warnings = build_forecast(version, inputs, resources, base)
        for kind,rows in future_assigned.items():resource_plans[kind].extend(rows)
    from .hierarchy_services import smg_warnings
    warnings.extend(smg_warnings(workspace))
    return json_ready_in_place(
        {
            "parent_gpr_id": workspace.parent_gpr_id,
            "gpr_work_mappings": list(workspace.gpr_work_mappings.values("gpr_work_id", "smg_work_id")),
            "schema": 2,
            "workspace_id": workspace.pk,
            "object_id": workspace.construction_object_id,
            "object_name": workspace.construction_object.name,
            "start": workspace.start_date.isoformat(),
            "end": workspace.end_date.isoformat(),
            "version_kind": version.version_kind,
            "planning_month": version.planning_month,
            "scenario": version.scenario,
            "baseline_id": workspace.baseline_version_id,
            "built_at": timezone.now(),
            "works": works,
            "resources": resource_plans,
            "warnings": warnings,
            "monthly_inputs": {
                "works": [
                    {
                        "work_id": r.work_id,
                        "month": r.month.isoformat(),
                        "quantity": str(r.quantity),
                        "item_quantities": r.item_quantities,
                        "selected_item_ids": r.selected_item_ids,
                        "daily_override": r.daily_override,
                        "load_profile_id": r.load_profile_id,
                        "profile": (
                            captured_profile(r.load_profile)
                            if r.load_profile_id
                            else None
                        ),
                    }
                    for r in inputs
                ],
                "resources": resources,
            },
        }
    )


def build_forecast(version, inputs, resources, base):
    workspace = version.workspace
    target = version.planning_month
    future = [
        m
        for m in months_between(workspace.start_date, workspace.end_date)
        if m > target
    ]
    works = []
    warnings = []
    base_inputs = base.get("monthly_inputs", {}).get("works", [])
    base_specs = {spec["id"]: spec for spec in base["works"]}
    from .estimate_review import merge_volume_adjustments
    merge_adjustments=merge_volume_adjustments(version)
    if workspace.is_macro_consolidation:
        # Connected history is immutable and reattached by merge_macro_history;
        # it must not become a new remainder in the macro object's catalog.
        base_specs = {key:spec for key,spec in base_specs.items() if not spec.get('history_source_object_id')}
    for row in inputs:
        if row.work_id not in base_specs:
            new_spec = specification(row.work,row.selected_item_ids)
            new_spec.update(plans=[], daily=[])
            base_specs[row.work_id] = new_spec
        elif row.selected_item_ids or base_specs[row.work_id].get('valuation_items'):
            previous_spec=base_specs[row.work_id]
            additional=specification(row.work,row.selected_item_ids)
            known={item['id'] for item in previous_spec['items']}
            previous_spec['items'] += [item for item in additional['items'] if item['id'] not in known]
            previous_spec.setdefault('valuation_items',additional.get('valuation_items',deepcopy(additional['items'])))
            previous_spec.setdefault('profiles',{}).update(additional.get('profiles',{}))
    if any(r.month != target for r in inputs) and version.scenario not in {"REMAINING", "ENTERED"}:
        raise ValidationError(
            "В сценарии сохранения базы редактируется только выбранный месяц."
        )
    for work_id, spec in base_specs.items():
        current = next(
            (r for r in inputs if r.work_id == work_id and r.month == target), None
        )
        if not current:
            if version.scenario in {'REMAINING','ENTERED'}:
                current = WorkMonthAllocation(company=version.company,version=version,work_id=work_id,month=target,quantity=ZERO)
            else:
                raise ValidationError(f'Укажите план на выбранный месяц для работы «{spec["name"]}», включая нулевой объём.')
        rows = deepcopy(current.daily_override) if current.daily_override is not None else work_rows(
            workspace, spec, target, current.quantity, current.load_profile, current.item_quantities, selected_item_ids=current.selected_item_ids
        )
        context = []
        if version.scenario == "BASELINE":
            context = work_opening_rows(version, spec, workspace.end_date)
            rows += [
                deepcopy(r)
                for r in spec["plans"]
                if month_start(date.fromisoformat(r["date"])) != target
            ]
        elif version.scenario == 'ENTERED':
            facts = work_fact_rows(version, spec, target)
            context = [r for r in facts if r.get('origin') == 'OPENING' or date.fromisoformat(r['date']) < workspace.start_date]
            rows += [r for r in facts if r.get('origin') != 'OPENING' and date.fromisoformat(r['date']) >= workspace.start_date]
            for allocation in inputs:
                if allocation.work_id == work_id and allocation.month > target:
                    rows += deepcopy(allocation.daily_override) if allocation.daily_override is not None else work_rows(workspace,spec,allocation.month,allocation.quantity,allocation.load_profile,allocation.item_quantities,selected_item_ids=allocation.selected_item_ids)
        else:
            if spec.get('valuation_items'):
                from .work_selection import partial_remainder_rows
                rows,context=partial_remainder_rows(version,spec,rows,inputs,future)
                works.append(finalize_work(spec,rows,workspace,context))
                continue
            facts = work_fact_rows(version, spec, target)
            past = [
                r
                for r in facts
                if r.get("origin") != "OPENING" and date.fromisoformat(r["date"]) >= workspace.start_date
            ]
            context = [
                r for r in facts if r.get("origin") == "OPENING" or date.fromisoformat(r["date"]) < workspace.start_date
            ]
            from apps.works.progress import cumulative_fact_series
            def fact_tuples(records, opening):
                return [(date.fromisoformat(r['date']), r['item_id'], Decimal(r['quantity']))
                    for r in records if (r.get('origin') == 'OPENING') == opening]
            series = cumulative_fact_series(spec, fact_tuples(facts, False), fact_tuples(facts, True))
            past_total = sum(
                v["daily"] for d, v in series.items() if d >= workspace.start_date
            )
            goal = sum(Decimal(r["quantity"]) for r in spec["daily"]) + merge_adjustments.get(work_id,ZERO)
            current_series = cumulative_fact_series(spec, fact_tuples(facts + rows, False), fact_tuples(facts + rows, True))
            current_total = sum(v["daily"] for day, v in current_series.items() if day >= target)
            rest = goal - past_total - current_total
            if rest < 0:
                warnings.append(
                    f'{spec["name"]}: превышение общего объёма {abs(rest)} {spec["unit"]}; будущий остаток равен нулю.'
                )
            rest = max(ZERO, rest)
            weights = [
                sum(
                    Decimal(r["quantity"])
                    for r in base_inputs
                    if r["work_id"] == work_id and r["month"] == m.isoformat()
                )
                for m in future
            ]
            manual = {
                r.month: r for r in inputs if r.work_id == work_id and r.month > target
            }
            if manual and sum(weights) > 0 and len(future) != 1:
                raise ValidationError(
                    f'{spec["name"]}: будущие месяцы распределяются по базовым пропорциям; ручные строки удалите.'
                )
            if rest and not future:
                raise ValidationError(
                    f'{spec["name"]}: остаток {rest} {spec["unit"]} не помещается в период. Увеличьте план последнего месяца.'
                )
            if len(future) == 1:
                quantities = [rest.quantize(Decimal('.001'),rounding=ROUND_HALF_UP)]
            elif sum(weights) == 0 and rest:
                quantities = [
                    manual[m].quantity if m in manual else ZERO for m in future
                ]
                if sum(quantities) != rest:
                    raise ValidationError(
                        f'{spec["name"]}: базовые пропорции будущих месяцев нулевые. Распределите вручную остаток {rest} {spec["unit"]}.',
                        code='manual_work_remainder',
                        params={'work_id':work_id,'name':spec['name'],'remaining':str(rest),'unit':spec['unit'],'months':[m.isoformat() for m in future]},
                    )
            else:
                if manual and any(r.quantity for r in manual.values()):
                    raise ValidationError(
                        f'{spec["name"]}: ручной объём задан при нулевом остатке.'
                    )
                quantities = allocate(rest, weights)
            for month, qty in zip(future, quantities):
                future_spec = deepcopy(spec)
                base_month = next(
                    (
                        r
                        for r in base_inputs
                        if r["work_id"] == work_id and r["month"] == month.isoformat()
                    ),
                    None,
                )
                if base_month and base_month.get("profile") is not None:
                    future_spec["profiles"] = (
                        {
                            str(item["id"]): base_month["profile"]
                            for item in spec["items"]
                        }
                        if spec["kind"] == "COMPOSITE"
                        else {"None": base_month["profile"]}
                    )
                item_quantities = manual[month].item_quantities if month in manual and len(future) != 1 else {}
                rows += work_rows(
                    workspace,
                    future_spec,
                    month,
                    qty,
                    manual[month].load_profile if month in manual else None,
                    item_quantities,
                    selected_item_ids=manual[month].selected_item_ids if month in manual else None,
                )
            rows += past
        works.append(finalize_work(spec, rows, workspace, context))
    if version.scenario in {"REMAINING", "ENTERED"}:
        extra_works = (
            ProjectWork.objects.filter(
                company=version.company,
                section__construction_object=version.construction_object,
                daily_facts__date__gte=workspace.start_date,
                daily_facts__date__lt=target,
            )
            .exclude(pk__in=base_specs)
            .distinct()
        )
        for work in extra_works:
            spec = work_specification(work)
            spec["versions"] = []
            facts = work_fact_rows(version, spec, target)
            past = [
                r
                for r in facts
                if r.get("origin") != "OPENING" and date.fromisoformat(r["date"]) >= workspace.start_date
            ]
            context = [
                r for r in facts if r.get("origin") == "OPENING" or date.fromisoformat(r["date"]) < workspace.start_date
            ]
            works.append(finalize_work(spec, past, workspace, context))
            warnings.append(
                f"{work.name}: в базовом плане отсутствует; прошлый факт включён в новую версию."
            )
    resource_plans = forecast_resources(version, resources, base, future, warnings)
    return works, resource_plans, warnings


def forecast_resources(version, inputs, base, future, warnings):
    target = version.planning_month
    workspace = version.workspace
    if (
        any(date.fromisoformat(r["month"]) != target for r in inputs)
        and version.scenario not in {"REMAINING", "ENTERED"}
    ):
        raise ValidationError(
            "В сценарии сохранения базы ресурсы редактируются только в выбранном месяце."
        )
    result = (
        resource_facts(version, target)
        if version.scenario in {"REMAINING", "ENTERED"}
        else {
            kind: [
                deepcopy(r)
                for r in base["resources"].get(kind, [])
                if month_start(date.fromisoformat(r["date"])) != target
            ]
            for kind in RESOURCE_CONFIG
        }
    )
    for source in inputs:
        if date.fromisoformat(source["month"]) == target:
            result[source["kind"]] += resource_rows(workspace, source, target)
    if version.scenario == "BASELINE":
        return result
    if version.scenario == 'ENTERED':
        for source in inputs:
            month = date.fromisoformat(source['month'])
            if month > target:
                result[source['kind']] += resource_rows(workspace,source,month)
        return result
    base_sources = base.get("monthly_inputs", {}).get("resources", [])
    for kind, config in RESOURCE_CONFIG.items():
        field = config[0]
        identities = (
            {resource_identity(r, kind) for r in base_sources if r["kind"] == kind}
            | {resource_identity(r, kind) for r in inputs if r["kind"] == kind}
            | {
                resource_identity(r, kind)
                for r in result[kind]
                if date.fromisoformat(r["date"]) < target
            }
        )
        for identity in identities:
            sources = [
                r
                for r in base_sources
                if r["kind"] == kind and resource_identity(r, kind) == identity
            ]
            current_sources = [
                r
                for r in inputs
                if r["kind"] == kind and resource_identity(r, kind) == identity
            ]
            past = [
                r
                for r in result[kind]
                if resource_identity(r, kind) == identity
                and date.fromisoformat(r["date"]) < target
            ]
            representative = (sources + current_sources + past)[0]
            current = next(
                (
                    r
                    for r in current_sources
                    if date.fromisoformat(r["month"]) == target
                ),
                None,
            )
            input_field = "liters" if kind == "fuel" else "hours"
            goal = sum(Decimal(r[input_field]) for r in sources)
            spent = sum(Decimal(r[field]) for r in past)
            chosen = Decimal(current[input_field]) if current else ZERO
            remaining = goal - spent - chosen
            if remaining < 0:
                warnings.append(
                    f'{representative["label"]}: превышение бюджета {abs(remaining)} {"л" if kind=="fuel" else "ч"}; будущий остаток равен нулю.'
                )
            remaining = max(ZERO, remaining)
            base_months = {date.fromisoformat(r["month"]): r for r in sources}
            weights = [
                Decimal(base_months[m][input_field]) if m in base_months else ZERO
                for m in future
            ]
            manual = {
                date.fromisoformat(r["month"]): r
                for r in current_sources
                if date.fromisoformat(r["month"]) > target
            }
            if manual and sum(weights):
                raise ValidationError(
                    f'{representative["label"]}: будущие ресурсы распределяются по базовым пропорциям; ручные строки удалите.'
                )
            if remaining and not future:
                raise ValidationError(
                    f'{representative["label"]}: остаток {remaining} не помещается в период. Увеличьте план последнего месяца.'
                )
            if not sum(weights) and remaining:
                quantities = [
                    Decimal(manual[m][input_field]) if m in manual else ZERO
                    for m in future
                ]
                if sum(quantities) != remaining:
                    raise ValidationError(
                        f'{representative["label"]}: будущие базовые пропорции нулевые. Распределите вручную остаток {remaining} {"л" if kind=="fuel" else "ч"}.'
                    )
            else:
                if manual and any(Decimal(r[input_field]) for r in manual.values()):
                    raise ValidationError(
                        "Ручной ресурсный объём задан при нулевом остатке."
                    )
                quantities = allocate(remaining, weights, Decimal(".01"))
            for month, amount in zip(future, quantities):
                source = manual.get(month) or base_months.get(month)
                if source:
                    result[kind] += resource_rows(workspace, source, month, amount)
    return result


class WorkspaceService:
    @staticmethod
    @transaction.atomic
    def create(user, obj, name, start, end):
        from core.permissions import require_planning_object
        from .plan_names import gpr_name
        require_planning_object(user, obj.pk)
        require_roles(user, PLAN_ROLES)
        if user.company_id != obj.company_id:
            raise PermissionDenied("Объект другой компании.")
        obj = ConstructionObject.objects.select_for_update().get(pk=obj.pk, company=user.company)
        next_number = (
            GlobalPlanVersion.objects.filter(construction_object=obj).aggregate(
                n=Max("version_number")
            )["n"]
            or 0
        ) + 1
        name = (name or "").strip()
        if not name:
            name = gpr_name(obj, start, end, next_number)
        workspace = PlanningWorkspace(
            company=user.company,
            construction_object=obj,
            name=name,
            start_date=start,
            end_date=end,
        )
        workspace.full_clean()
        workspace.save()
        version = WorkspaceService.new_version(workspace, user, "BASELINE")
        workspace.baseline_version = version
        workspace.save(update_fields=["baseline_version"])
        return workspace

    @staticmethod
    def new_version(workspace, user, kind, month=None, scenario="", previous=None):
        if PlanningWorkspace.objects.filter(pk=workspace.pk,is_archived=True).exists():
            raise PermissionDenied("План в архиве. Сначала восстановите его.")
        from core.permissions import require_planning_object
        require_planning_object(user, workspace.construction_object_id)
        require_roles(user, PLAN_ROLES)
        if workspace.company_id != user.company_id:
            raise PermissionDenied("План другой компании.")
        if month and workspace.continuation_start and month < workspace.continuation_start:
            raise ValidationError("Унаследованные месяцы не уточняются в продолжении ГПР.")
        ConstructionObject.objects.select_for_update().get(
            pk=workspace.construction_object_id
        )
        number = (
            GlobalPlanVersion.objects.filter(
                construction_object=workspace.construction_object
            ).aggregate(n=Max("version_number"))["n"]
            or 0
        ) + 1
        from .plan_ownership import default_planner
        inherited = previous.planner if previous and previous.planner_id else (
            workspace.baseline_version.planner if workspace.baseline_version_id and workspace.baseline_version.planner_id else None)
        version = GlobalPlanVersion(
            company=workspace.company,
            workspace=workspace,
            construction_object=workspace.construction_object,
            start_date=workspace.start_date,
            end_date=workspace.end_date,
            version_kind=kind,
            planning_month=month,
            scenario=scenario,
            version_number=number,
            title=workspace.name,
            created_by=user,
            planner=default_planner(user, workspace.construction_object, inherited),
            previous_version=previous,
        )
        version.full_clean(exclude=["snapshot"])
        version.save()
        if previous and previous.resource_assignments.exists():
            from .work_resources import copy_assignments
            copy_assignments(previous,version)
        return version

    @staticmethod
    @transaction.atomic
    def forecast(workspace, user, month, scenario, previous=None):
        require_roles(user, PLAN_ROLES)
        workspace = PlanningWorkspace.objects.select_for_update().get(pk=workspace.pk)
        if workspace.company_id != user.company_id:
            raise PermissionDenied("План другой компании.")
        if (
            not workspace.baseline_version
            or not workspace.baseline_version.is_immutable
        ):
            raise ValidationError("Сначала утвердите базовый план.")
        if month.day != 1 or month not in months_between(
            workspace.start_date, workspace.end_date
        ):
            raise ValidationError("Выберите месяц внутри периода.")
        if scenario not in ["BASELINE", "REMAINING", "ENTERED"]:
            raise ValidationError("Неизвестный сценарий.")
        if previous and (
            previous.workspace_id != workspace.pk
            or not previous.is_immutable
            or previous.version_kind != "FORECAST"
        ):
            raise ValidationError(
                "Исходная версия должна быть утверждённым месячным уточнением этого плана."
            )
        version = WorkspaceService.new_version(
            workspace, user, "FORECAST", month, scenario, previous
        )
        version.baseline_review = previous.baseline_review if previous else current_review(workspace.baseline_version)
        if version.baseline_review is None:
            raise ValidationError("У утверждённой базы отсутствует раунд согласования. Выполните миграции базы.")
        version.save(update_fields=["baseline_review"])
        source = previous or workspace.baseline_version
        from .work_resources import copy_assignments
        copy_assignments(source,version)
        from apps.works.merge_planning import transform_snapshot
        base = transform_snapshot(baseline_snapshot(version),workspace.company)
        specs={s['id']:s for s in base['works']}
        if previous:
            specs.update({s['id']:s for s in transform_snapshot(previous.snapshot,workspace.company).get('works',[])})
        from apps.works.models import WorkMergeSource
        for spec in specs.values():
            if workspace.is_macro_consolidation and spec.get('history_source_object_id'):
                continue
            prior=source.work_allocations.filter(work_id=spec['id'],month=month).first()
            quantities=deepcopy(prior.item_quantities) if prior else {}
            quantity=prior.quantity if prior else ZERO
            daily=deepcopy(prior.daily_override) if prior else None
            if not prior:
                links=list(WorkMergeSource.objects.filter(company=workspace.company,item__project_work_id=spec['id']))
                if links:
                    values={link.item_id: (source.work_allocations.filter(work_id=link.source_work_id,month=month).values_list('quantity',flat=True).first() or ZERO) for link in links}
                    quantities={str(k):str(v) for k,v in values.items()}
                    quantity=quantity_from_totals(spec,values)
                    daily=[deepcopy(r) for r in spec['plans'] if r['date'][:7]==month.isoformat()[:7]]
            WorkMonthAllocation.objects.create(company=workspace.company,version=version,work_id=spec['id'],month=month,
                quantity=quantity,item_quantities=quantities,daily_override=daily,load_profile=prior.load_profile if prior else None,selected_item_ids=prior.selected_item_ids if prior else [i['id'] for i in spec['items']] if spec.get('valuation_items') else [])
        from apps.resources.equipment_merge import equipment_aliases
        aliases = equipment_aliases(workspace.company)
        from apps.resources.brigade_merge import brigade_aliases
        labor_aliases = brigade_aliases(workspace.company)
        for row in source.resource_allocations.filter(month=month):
            fields = {
                f.name: getattr(row, f.name)
                for f in ResourceMonthAllocation._meta.fields
                if f.name
                not in ["id", "created_at", "updated_at", "version", "company"]
            }
            if row.kind == 'equipment' and aliases or row.kind == 'labor' and labor_aliases:
                fk = 'equipment_type' if row.kind == 'equipment' else 'brigade'
                mapping = aliases if row.kind == 'equipment' else labor_aliases
                fields.pop(fk)
                original_id = getattr(row, fk+'_id')
                fields[fk+'_id'] = mapping.get(original_id, original_id)
                identity = {fk+'_id': fields[fk+'_id']}
                if row.kind == 'equipment': identity['equipment_number'] = row.equipment_number
                existing = version.resource_allocations.filter(kind=row.kind, month=month, **identity).first()
                if existing:
                    total_hours = existing.hours + row.hours
                    if total_hours:
                        existing.rate = ((existing.rate * existing.hours + row.rate * row.hours) / total_hours).quantize(Decimal("0.01"))
                    existing.count += row.count
                    if row.kind=='labor':existing.crew_data={'count':existing.crew_data.get('count',0)+row.crew_data.get('count',0)}
                    existing.hours = total_hours
                    existing.save()
                    from .resource_links import copy_links
                    copy_links(row,existing,version)
                    continue
            copied=ResourceMonthAllocation.objects.create(
                company=workspace.company, version=version, **fields
            )
            from .resource_links import copy_links
            copy_links(row,copied,version)
        return version

    @staticmethod
    @transaction.atomic
    def refresh(version, user):
        require_roles(user, PLAN_ROLES)
        version = GlobalPlanVersion.objects.select_for_update().get(pk=version.pk)
        if version.company_id != user.company_id:
            raise PermissionDenied("Версия другой компании.")
        if version.status not in ["DRAFT", "REJECTED"]:
            raise ValidationError("Версия уже отправлена или утверждена.")
        version.snapshot = build_workspace_snapshot(version)
        if version.version_kind == 'FORECAST' and version.scenario == 'REMAINING':
            future = [m for m in months_between(version.start_date,version.end_date) if m > version.planning_month]
            if len(future) == 1:
                month = future[0]
                for spec in version.snapshot.get('works',[]):
                    quantity = sum((Decimal(str(r['quantity'])) for r in spec.get('daily',[]) if str(r['date'])[:7] == month.isoformat()[:7]),ZERO).quantize(Decimal('.001'),rounding=ROUND_HALF_UP)
                    items = defaultdict(lambda: ZERO)
                    if spec['kind'] == 'COMPOSITE':
                        for row in spec.get('plans',[]):
                            if str(row['date'])[:7] == month.isoformat()[:7] and row.get('item_id') is not None:
                                items[str(row['item_id'])] += Decimal(str(row['quantity']))
                        items = {str(item['id']):str(items[str(item['id'])].quantize(Decimal('.000001'),rounding=ROUND_HALF_UP)) for item in spec['items']}
                    if quantity or any(Decimal(v) for v in items.values()) or version.work_allocations.filter(work_id=spec['id'],month=month).exists():
                        existing=version.work_allocations.filter(work_id=spec['id'],month=month).first()
                        selected=existing.selected_item_ids if existing else [i['id'] for i in spec['items']] if spec.get('valuation_items') else []
                        if selected:items={key:value for key,value in items.items() if int(key) in selected}
                        WorkMonthAllocation.objects.update_or_create(company=version.company,version=version,work_id=spec['id'],month=month,defaults={'quantity':quantity,'item_quantities':dict(items),'daily_override':None,'selected_item_ids':selected})
        version.save(update_fields=["snapshot"])
        return version


def current_workspace_version(company, obj, day):
    """The latest approved period version covering a date is the current plan."""
    return (
        GlobalPlanVersion.objects.exclude(workspace__is_archived=True).filter(
            company=company,
            construction_object=obj,
            workspace__isnull=False,
            status__in=["APPROVED", "COMPLETED"],
            start_date__lte=day,
            end_date__gte=day,
        )
        .order_by("-approved_at", "-pk")
        .first()
    )


def virtual_resource_plan(version, kind, index, model):
    rows = version.snapshot.get("resources", {}).get(kind, [])
    if index < 0 or index >= len(rows):
        raise ValidationError("Строка плана не существует.")
    data = rows[index]
    fields = {field.attname for field in model._meta.fields} - {
        "id",
        "company_id",
        "construction_object_id",
        "created_at",
        "updated_at",
    }
    values = {name: value for name, value in data.items() if name in fields}
    values["date"] = date.fromisoformat(data["date"])
    row = model(
        company=version.company,
        construction_object=version.construction_object,
        **values,
    )
    row.pk = f"ws:{version.pk}:{index}"
    return row
