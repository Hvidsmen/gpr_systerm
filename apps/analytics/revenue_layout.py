"""Presentation trees for the same filtered set of revenue entries."""

from decimal import Decimal
from .revenue import combined_daily, metrics

LAYOUTS = {
    "project": ("По проектам", "Проект → Раздел → Комплексный объект → Комплексная работа → Работа в комплексе"),
    "work": ("По работам", "Работа в комплексе → Комплексная работа → Комплексный объект → Раздел → Проект"),
    "section": ("По разделам", "Раздел → Комплексный объект → Комплексная работа → Работа в комплексе"),
}
LABELS = {
    "project": "Проект", "section": "Раздел", "facility": "Комплексный объект",
    "package": "Комплексная работа", "work": "Работа",
}
ZERO = Decimal(0)


def normalized(text):
    return " ".join(text.split()).casefold()


def branch(container, level, name, *, unit="", identity=None, key=""):
    identity = identity if identity is not None else (normalized(name), normalized(unit))
    return container.setdefault((level, identity), {
        "name": name, "level": level, "unit": unit, "key": key, "parts": [],
        "branches": {}, "links": {}, "expanded": False, "plan_label": "",
    })


def site_node(container, obj, *, summary, unit=""):
    site = obj["object"]
    result = branch(container, "project", obj["name"], identity=site.pk, unit=unit,
                    key=f"object-{site.pk}" if summary else "")
    result["plan_label"] = obj["plan_label"]
    if summary:
        result.update(parts=[obj], expanded=bool(obj["children"]), url=obj.get("url", ""))
    return result


def add_link(node, row, path):
    node["links"][row["id"]] = {
        "id": row["id"], "name": " → ".join(path), "url": row.get("url", ""),
    }


def add_work(container, sites, row, layout):
    # A package contributes its full revenue once to each forward subtotal.
    # In the reverse layout each branch receives just its constituent's share.
    section = row["group"]
    facility = row["facility"] or "Без комплексного объекта"
    site_id = sites[-1]["object"].pk
    original_key = f"work-{site_id}-{row['id']}" if layout == "project" else ""
    composite = bool(row["components"]) and not row["collapse_package"]
    path = [site["name"] for site in sites]
    parts = row["components"] or [row]
    if layout != "work":
        section_node = branch(container, "section", section)
        section_node["parts"].append(row)
        facility_node = branch(section_node["branches"], "facility", facility,
                               identity=row["facility_id"] if layout == "project" else None)
        facility_node["parts"].append(row)
        container = facility_node["branches"]
        if composite:
            package = branch(container, "package", row["name"], unit=row["unit"],
                             identity=row["id"] if layout == "project" else None, key=original_key)
            package["parts"].append(row)
            add_link(package, row, path)
            container = package["branches"]

    if row["unallocated"] and row["has_price"]:
        # A missing distribution is not an implicit 0% or an equal split.
        parts = [*parts, {**row, "name": "Нераспределённая стоимость", "unit": "", "residual": True}]
    for part in parts:
        name, unit = part["name"], part["unit"]
        if layout == "work":
            node = branch(container, "work", name, unit=unit)
            node["parts"].append(part)
            if composite:
                # Down this branch all quantities measure the work at the root.
                node = branch(node["branches"], "package", row["name"], unit=unit,
                              identity=(normalized(row["name"]), normalized(row["unit"])))
                node["parts"].append(part)
            for level, label in [("facility", facility), ("section", section)]:
                node = branch(node["branches"], level, label, unit=unit)
                node["parts"].append(part)
            for site in sites:
                node = site_node(node["branches"], site, summary=False, unit=unit)
                node["parts"].append(part)
        else:
            node = branch(container, "work", name, unit=unit,
                          identity=(row["id"], part["id"], bool(part.get("residual"))) if layout == "project" else None,
                          key=original_key if not composite else "")
            node["parts"].append(part)
        add_link(node, row, path + [facility, row["name"]])


def layout_rows(objects, layout, days, cutoff):
    """Yield ordered rows sharing the same daily figures for charts and subtotals."""
    roots = {}

    def visit(sites, container, ancestors):
        for obj in sites:
            path = [*ancestors, obj]
            target = container
            if layout == "project":
                target = site_node(container, obj, summary=True)["branches"]
            visit(obj["children"], target, path)
            for row in obj["rows"]:
                add_work(target, path, row, layout)

    visit(objects, roots, [])
    index = 0

    def flatten(nodes, parent="", depth=0, visible=True, path=()):
        nonlocal index
        for node in nodes.values():
            parts = node.pop("parts")
            volume = bool(node["unit"]) and not any(part.get("has_price") for part in parts)
            daily = parts[0]["daily"] if len(parts) == 1 else combined_daily(parts, days, quantities=volume)
            node.update(metrics(daily, cutoff), daily=daily, volume=volume)
            unknown = sum(bool(part.get("unallocated_amount")) for part in parts)
            node["partial_amount"] = 0 < unknown < len(parts)
            if unknown == len(parts):
                node.update(fact=None, delta=None, percent_full=None, percent_date=None)
            if node["unit"]:
                for key in ("volume_plan", "volume_plan_to_date", "volume_fact"):
                    values = [part[key] for part in parts if part.get(key) is not None]
                    node[key] = sum(values, ZERO) if values else None
                fact, plan = node["volume_fact"], node["volume_plan_to_date"]
                node["volume_deviation"] = fact - plan if fact is not None and plan is not None else None
        ordered = sorted(nodes.values(), key=lambda node: (
            node["plan"] is None, -(node["plan"] or ZERO), normalized(node["name"]),
        ))
        for node in ordered:
            index += 1
            children = node.pop("branches")
            links = list(node["links"].values())
            node.update(
                key=node["key"] or f"node-{index}", parent=parent, depth=depth,
                visible=visible, has_children=bool(children), links=links,
                level_label=LABELS[node["level"]], caption=" · ".join((*path, node["name"])),
            )
            yield node
            yield from flatten(children, node["key"], depth + 1,
                               visible and node["expanded"], (*path, node["name"]))

    yield from flatten(roots)
