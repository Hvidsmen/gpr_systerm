"""Present the precomputed pivot as periods containing measure columns."""
from collections import defaultdict
from itertools import groupby

from django.core.exceptions import ValidationError

from .pivot_engine import BASE


def _columns(grid, config):
    source = grid["columns"]
    details = [i for i, col in enumerate(source) if col["kind"] == "detail"]
    indexes = list(range(len(source)))
    # A single period normally has an identical grand total. Keep a distinct
    # period value if supplied by the source (e.g. a different stock cutoff).
    if len(details) == 1 and source[-1]["kind"] == "grand" and all(
        row["values"][details[0]] == row["values"][-1] for row in grid["rows"]
    ):
        indexes.pop()

    labels = {**BASE, **{f["id"]: f["name"] for f in config["formulas"]}}
    present = {row.get("measure") for row in grid["rows"]}
    measures = [key for key in config["measures"] if key in present]
    left = 2 if grid["view"] == "hierarchy" else max(1, len(grid["row_labels"])) + 1
    if left + len(indexes) * len(measures) > 16384:
        raise ValidationError("Слишком много столбцов для Excel. Сократите период или число показателей.")

    columns = [
        {**source[i], "measure": key, "measure_label": labels[key]}
        for i in indexes for key in measures
    ]
    headers = [
        [{**cell, "colspan": cell["colspan"] * len(measures)} for cell in level
         if cell["kind"] != "grand" or len(indexes) == len(source)]
        for level in grid["headers"]
    ]
    headers.append([
        {"label": col["measure_label"], "measure": col["measure"],
         "kind": col["kind"], "colspan": 1, "rowspan": 1}
        for col in columns
    ])
    return indexes, measures, columns, headers


def _duplicate_packages(rows, axes):
    """Only an adjacent, one-to-one package/work pair can lose a level."""
    if "package" not in axes or "work" not in axes:
        return set()
    package, work = axes.index("package"), axes.index("work")
    if abs(package - work) != 1:
        return set()

    def normalized(name):
        return " ".join(name.split()).casefold()

    outer = min(package, work)
    children, members = defaultdict(set), defaultdict(set)
    matches = {}
    for row in rows:
        path = tuple(row.get("levels", ()))
        if row["kind"] not in {"detail", "group"} or len(path) != len(axes):
            continue
        # Node ids remain stable when earlier headings have localized dates.
        key = row["ancestors"].split()[outer] if row["kind"] == "group" else path[:outer + 1]
        package_key = path[:outer] + (path[package],)
        children[key].add(path[outer + 1])
        members[package_key].add(path[work])
        if normalized(path[work]) == normalized(path[package]):
            matches[key] = package_key
    return {key for key, group in matches.items() if len(children[key]) == len(members[group]) == 1}


def _positions(grid, config):
    """Yield one heading/path and its original measure rows in display order."""
    hierarchy = grid["view"] == "hierarchy"
    axes = config["rows"]
    duplicates = _duplicate_packages(grid["rows"], axes)
    if duplicates:
        package, work = axes.index("package"), axes.index("work")
        outer = min(package, work)
    paths = {}
    removed = {}

    def identity(row):
        return (row["kind"], row["depth"], row["ancestors"], tuple(row.get("levels", ())),
                row["label"] if row["kind"] == "group" else "")

    for _, members in groupby(grid["rows"], identity):
        source = list(members)
        first = source[0]
        kind, depth = first["kind"], first["depth"]
        field = first.get("field", "")
        ancestors = first["ancestors"].split()
        node_id = first.get("node_id", "")
        levels = tuple(first.get("levels", ()))
        leaf = kind == "detail" or (kind == "group" and depth + 1 == len(axes))
        if kind == "group":
            label = first["label"]
            if not levels:  # Parent heading with subtotals switched off.
                levels = (paths[ancestors[-1]] if ancestors else ()) + (label,)
            if node_id:
                paths[node_id] = levels
            if node_id in duplicates:
                removed[node_id] = source
                continue
            if removed and ancestors:
                # If only the suppressed package had a subtotal, carry it to
                # the surviving work heading. Keep the work toggle and children.
                if ancestors[-1] in removed and "measure" not in first:
                    source = removed[ancestors[-1]]
                ancestors = [key for key in ancestors if key not in removed]
                if len(ancestors) < depth:
                    if depth == package:
                        label, field = levels[work], grid["row_labels"][work]
                    levels = levels[:package] + levels[package + 1:]
                    depth -= 1
        elif kind == "grand":
            label = "Общий итог"
        else:
            label = levels[depth - 1] if depth else "Итого"
            if duplicates and not hierarchy:
                if kind == "subtotal" and depth == outer + 1:
                    path = levels[:outer] + (label.removeprefix("Итого: "),)
                    if path in duplicates and (depth + 1 == len(axes) or axes[depth] in config["totals"]["row_levels"]):
                        continue
                if depth > outer + 1 and levels[:outer + 1] in duplicates:
                    if kind == "subtotal" and depth == package + 1:
                        levels = levels[:work] + (label,) + levels[work + 1:]
                    levels = levels[:package] + ("",) + levels[package + 1:]
        yield {
            "kind": kind, "field": field, "levels": levels,
            "label": label, "depth": depth, "leaf": leaf, "node_id": node_id,
            "ancestors": " ".join(ancestors), "inline_total": source[0].get("inline_total", False),
        }, source


def _units(source):
    # The engine's indicator identifies the original resource, physical unit
    # and aggregation rule even for percentages and calculated columns.
    by_indicator = defaultdict(dict)
    for row in source:
        if "measure" in row:
            by_indicator[row["indicator"]][row["measure"]] = row
    if not by_indicator:
        yield "", "", {}
        return
    # Currency-only measures are already grouped over all physical units.
    # Align them with a unique quantity row, otherwise show them exactly once.
    if "" in by_indicator and len(by_indicator) == 2:
        money = by_indicator.pop("")
        next(iter(by_indicator.values())).update(money)
    for indicator, measures in by_indicator.items():
        if indicator:
            unit = indicator.partition(" · ")[2]
            if len(by_indicator) == 1:
                # Most resource sheets use a single aggregation rule. Keep
                # the suffix only where different rules need distinguishing.
                unit = unit.removesuffix(" · среднее").removesuffix(" · остаток")
        else:
            units = {row["unit"] for row in measures.values()}
            unit = units.pop() if len(units) == 1 else ("₽" if "₽" in units else "")
        yield indicator, unit, measures


def compact_layout(grid, config):
    """Transpose the measure axis without re-aggregating values or formulas."""
    indexes, measures, columns, headers = _columns(grid, config)
    no_row_axes = grid["view"] == "table" and not grid["row_labels"]
    rows = []
    for meta, source in _positions(grid, config):
        if no_row_axes:
            meta["levels"] = (meta["label"],)
        for number, (indicator, unit, values) in enumerate(_units(source)):
            cells = [
                {"measure": key, "value": values[key]["values"][i] if key in values else None,
                 "unit": values[key]["unit"] if key in values else ""}
                for i in indexes for key in measures
            ]
            rows.append({
                **meta, "unit": unit, "indicator": indicator, "resource_label": indicator.partition(" · ")[0],
                "node_id": "" if number else meta["node_id"], "continuation": bool(number), "cells": cells,
            })
    return {
        **grid, "rows": rows, "columns": columns, "headers": headers,
        "row_labels": ["Наименование"] if no_row_axes else grid["row_labels"],
        "header_depth": len(headers), "column_count": len(columns),
    }
