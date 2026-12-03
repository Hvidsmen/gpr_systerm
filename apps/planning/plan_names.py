"""Automatic human-readable names for GPR and SMG plans."""


def _month(value):
    return value.strftime("%m.%Y")


def automatic_plan_name(plan_type, object_name, start, version, *, end=None, max_length=255):
    """Build a stable default name while preserving the period and version suffix."""
    period = _month(start) if end is None else f"{_month(start)}–{_month(end)}"
    prefix = f"{plan_type} · "
    suffix = f" · {period} · версия №{version}"
    available = max(1, max_length - len(prefix) - len(suffix))
    clean_object_name = " ".join(str(object_name).split())
    if len(clean_object_name) > available:
        clean_object_name = clean_object_name[: max(1, available - 1)].rstrip() + "…"
    return f"{prefix}{clean_object_name}{suffix}"[:max_length]


def gpr_name(obj, start, end, version):
    return automatic_plan_name("ГПР", obj.name, start, version, end=end, max_length=255)


def smg_name(obj, month, revision):
    return automatic_plan_name("СМГ", obj.name, month, revision, max_length=150)
