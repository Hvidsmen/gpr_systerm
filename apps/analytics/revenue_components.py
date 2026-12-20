"""Work breakdowns for the revenue dashboard, using the parent's actual value."""

from decimal import Decimal

from apps.planning.plan_workbench import duplicate_package_label


ZERO = Decimal(0)
AMOUNTS = ("plan", "fact", "volume_delta", "price_delta")


def _quantity(daily, field, until=None):
    values = [
        cell[field] for cell in daily
        if cell[field] is not None and (until is None or cell["date"] <= until)
    ]
    return sum(values, ZERO) if values else None


def _allocate(target, parent, share):
    for field in AMOUNTS:
        amount = parent.get(field)
        target[field] = amount * share if amount is not None and share is not None else None


def _component(item, entry, share, cutoff):
    daily = []
    for parent in entry["daily"]:
        day = parent["date"]
        cell = {
            "date": day,
            "plan_quantity": item["plan"].get(day, ZERO if parent["plan_quantity"] is not None else None),
            "fact_quantity": item["fact"].get(day) if day <= cutoff else None,
        }
        # A component has its own physical volume, but revenue is recognized
        # on completed packages. Do not price these quantities a second time.
        _allocate(cell, parent, share)
        daily.append(cell)
    plan_to_date = _quantity(daily, "plan_quantity", cutoff)
    fact = _quantity(daily, "fact_quantity")
    return {
        "id": item["id"],
        "name": item["name"],
        "unit": item["unit"],
        "unallocated_amount": share is None,
        "has_price": bool(entry["has_price"] and share is not None),
        "daily": daily,
        "volume_plan": _quantity(daily, "plan_quantity"),
        "volume_plan_to_date": plan_to_date,
        "volume_fact": fact,
        "volume_deviation": fact - plan_to_date if fact is not None and plan_to_date is not None else None,
    }


def attach_components(entry, matrix_row, cutoff, work_items=None):
    dims = matrix_row["decomposition"]
    entry.update(
        facility=dims.get("complex_object_name") or "",
        facility_id=dims.get("complex_object_id"),
        components=[],
        collapse_package=False,
        unallocated=False,
    )
    items = matrix_row.get("component_items", [])
    if not items:
        return
    collapsed = len(items) == 1 and duplicate_package_label(
        entry["name"], entry["unit"], matrix_row["catalog_item_count"],
        items[0]["name"], items[0]["unit"],
    )
    weights = [Decimal(str(item["weight"])) for item in items]
    allocated = matrix_row["weight_total"] == 100 and sum(weights, ZERO) == 100
    entry["collapse_package"] = collapsed
    entry["unallocated"] = not work_items and not (collapsed or allocated)
    selected_weight = ZERO
    for item, weight in zip(items, weights):
        if work_items and item["id"] not in work_items:
            continue
        selected_weight += weight
        share = weight / 100 if allocated else None
        if collapsed and not work_items:
            share = Decimal(1)
        entry["components"].append(_component(item, entry, share, cutoff))

    if work_items:
        # Validate against the full package, then restrict each subtotal once.
        # An incomplete split cannot be assigned to the selected items.
        share = selected_weight / 100 if allocated else None
        entry["unallocated_amount"] = not allocated
        entry["has_price"] = entry["has_price"] and allocated
        for cell in entry["daily"]:
            _allocate(cell, cell, share)
            if not allocated:
                cell["unallocated_amount"] = True
