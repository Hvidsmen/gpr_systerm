"""Hierarchy filters shared by both dashboard entry points and Excel."""
from django import forms

from apps.planning.report_forms import MatrixReportForm
from apps.projects.models import Section
from apps.works.models import ComplexObject, ProjectWork, ProjectWorkItem
from core.object_tree import selected_branch_ids


WORK_FIELDS = {
    "work_sections": "Раздел",
    "complex_objects": "Комплексный объект",
    "packages": "Комплексная работа",
    "work_items": "Работа в комплексе",
}
RESOURCE_FIELDS = ("brigade_group", "equipment_category")
EXTRA_FIELDS = ("works_q", "work_group", "work_kind", "labor_q", "macro_group", "equipment_q", "fuel_type")


class HierarchySelect(forms.SelectMultiple):
    """Expose parent keys so changes within a site require no extra requests."""

    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        obj = value.instance
        attrs = option["attrs"]
        if name == "work_items":
            attrs["data-package"] = obj.project_work_id
            obj = obj.project_work
        if name in {"packages", "work_items"}:
            attrs["data-facility"] = obj.complex_object_id or ""
        if name != "work_sections":
            attrs["data-section"] = obj.section_id
        return option


def work_label(obj):
    """Keep the name first and distinguish identical names on different sites."""
    path = [obj.name]
    if isinstance(obj, ProjectWorkItem):
        obj = obj.project_work
        if path[0] != obj.name:
            path.append(obj.name)
    if isinstance(obj, ProjectWork) and obj.complex_object_id:
        path.append(obj.complex_object.name)
    section = obj if isinstance(obj, Section) else obj.section
    if section != obj:
        path.append(section.name)
    path.append(section.construction_object.name)
    return " · ".join(path)


class RevenueFilterForm(MatrixReportForm):
    def configure_filters(self):
        sites = self.fields["objects"].queryset
        selected = self.data.getlist("objects")
        if selected:
            ids = {int(pk) for pk in selected if pk.isdecimal() and len(pk) <= 19}
            ids = selected_branch_ids(sites, ids)
            sites = sites.filter(pk__in=ids)
        sections = Section.objects.filter(company=self.user.company, construction_object__in=sites)
        facilities = ComplexObject.objects.filter(
            company=self.user.company, construction_object__in=sites, section__in=sections,
        )
        packages = ProjectWork.objects.filter(company=self.user.company, section__in=sections, kind="COMPOSITE")
        items = ProjectWorkItem.objects.filter(company=self.user.company, project_work__in=packages)
        # Labels only need names and parent keys, even for large project catalogues.
        section_path = ("section__name", "section__construction_object__name")
        package_path = ("name", "complex_object__name", *section_path)
        choices = {
            "work_sections": sections.select_related("construction_object").only("name", "construction_object__name"),
            "complex_objects": facilities.select_related("section__construction_object").only("name", *section_path),
            "packages": packages.select_related("section__construction_object", "complex_object").only(*package_path),
            "work_items": items.select_related(
                "project_work__section__construction_object", "project_work__complex_object",
            ).only("name", *(f"project_work__{field}" for field in package_path)),
        }
        attrs = {"class": "form-select form-select-sm", "data-placeholder": "Все"}
        for name, queryset in choices.items():
            field = forms.ModelMultipleChoiceField(
                label=WORK_FIELDS[name], required=False, queryset=queryset.order_by("name", "pk"),
                widget=HierarchySelect(attrs=attrs),
            )
            field.label_from_instance = work_label
            self.fields[name] = field
        for name in RESOURCE_FIELDS:
            original = self.fields[name]
            self.fields[name] = forms.ModelMultipleChoiceField(
                label=original.label, required=False, queryset=original.queryset,
                widget=forms.SelectMultiple(attrs=attrs),
            )
        self.work_fields = [self[key] for key in WORK_FIELDS]
        self.resource_fields = [self[key] for key in RESOURCE_FIELDS]
        self.extra_fields = [self[key] for key in EXTRA_FIELDS]
        self.extra_active = any(self.data.get(key) for key in EXTRA_FIELDS)
        self.filters_active = self.extra_active or any(self.data.get(key) for key in (*WORK_FIELDS, *RESOURCE_FIELDS))

    def clean(self):
        values = super().clean()
        for key in WORK_FIELDS:
            if key in values:
                values[key] = {obj.pk for obj in values[key]}
        # Matrix reports outside the dashboard still use a single model instance.
        for key in RESOURCE_FIELDS:
            if key in values:
                values[key + "_ids"] = {obj.pk for obj in values.pop(key)}
        return values
