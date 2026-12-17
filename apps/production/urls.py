from django.urls import path
from . import views
from .meeting_import import FactMeetingImportView
from .dispatch import DispatcherDayView
from .work_claims import claims
from .collaboration import live, links
from .report_export import download as production_report_download
from .equipment_operations_views import assignments as equipment_assignments, history as equipment_history
from .dispatcher_work_items import create as dispatcher_work_item_create
from .crew_views import crews as production_crews
from .operational_matching import matches as operational_matches
from .batch_save import save_batch as production_batch_save
from .employee_search import search as production_employee_search
from .day_scope_views import summary as production_day_summary

app_name = "production"
from . import actuation_views, smg_period_views

urlpatterns = [
    path('batch-save/', production_batch_save, name='production_batch_save'),
    path('employees/search/', production_employee_search, name='production_employee_search'),
    path('day-summary/', production_day_summary, name='production_day_summary'),
    path('operational-matches/', operational_matches, name='operational_matches'),
    path('crews/', production_crews, name='production_crews'),
    path('dispatcher-work-items/create/', dispatcher_work_item_create, name='dispatcher_work_item_create'),
    path('equipment-report/', smg_period_views.equipment_page, name='equipment_report'),
    path('smg-period/', smg_period_views.detail, name='smg_period_detail'),
    path('smg-period.xlsx', smg_period_views.export, name='smg_period_export'),
    path('actuation/reasons/propose/',actuation_views.propose,name='actuation_reason_propose'),
    path('actuation/reasons/',actuation_views.reviews,name='actuation_reason_reviews'),
    path('actuation/reasons/<int:pk>/',actuation_views.review,name='actuation_reason_review'),
    path('actuation/documents/',actuation_views.documents,name='actuation_documents'),
    path('actuation/documents/<int:pk>/download/',actuation_views.download,name='actuation_document_download'),
    path('actuation/documents/<int:pk>/remove/',actuation_views.remove,name='actuation_document_remove'),
    path('report.xlsx', production_report_download, name='production_report_download'),
    path('collaboration/', live, name='production_live'),
    path('links/', links, name='production_links'),
    path('work-claims/', claims, name='work_claims'),
    path(
        "meeting-import/", FactMeetingImportView.as_view(), name="fact_meeting_import"
    ),
    path("day-workspace/", DispatcherDayView.as_view(), name="fact_day_workspace"),
    path('equipment-assignments/', equipment_assignments, name='equipment_assignment_list'),
    path('equipment-assignments/<int:pk>/history/', equipment_history, name='equipment_history_detail'),
    path("", views.FactListView.as_view(), name="fact_list"),
    path("create/", views.FactCreateView.as_view(), name="fact_create"),
    path("facts/<int:pk>/update/", views.FactUpdateView.as_view(), name="fact_update"),
    path("facts/<int:pk>/delete/", views.FactDeleteView.as_view(), name="fact_delete"),
    path("labor/", views.LaborFactListView.as_view(), name="labor_list"),
    path("labor/create/", views.LaborFactCreateView.as_view(), name="labor_create"),
    path(
        "labor/<int:pk>/update/",
        views.LaborFactUpdateView.as_view(),
        name="labor_update",
    ),
    path(
        "labor/<int:pk>/delete/",
        views.LaborFactDeleteView.as_view(),
        name="labor_delete",
    ),
    path("labor-facts/", views.LaborFactListView.as_view(), name="labor_fact_list"),
    path(
        "labor-facts/create/",
        views.LaborFactCreateView.as_view(),
        name="labor_fact_create",
    ),
    path(
        "labor-facts/<int:pk>/update/",
        views.LaborFactUpdateView.as_view(),
        name="labor_fact_update",
    ),
    path(
        "labor-facts/<int:pk>/delete/",
        views.LaborFactDeleteView.as_view(),
        name="labor_fact_delete",
    ),
    path(
        "labor-facts/inline-update/",
        views.labor_fact_inline_update,
        name="labor_fact_inline_update",
    ),
    path(
        "labor-facts/daily-input/",
        views.LaborFactDailyInputView.as_view(),
        name="labor_fact_daily_input",
    ),
    path(
        "equipment-facts/daily-input/",
        views.EquipmentFactDailyInputView.as_view(),
        name="equipment_fact_daily_input",
    ),
    path(
        "fuel-facts/daily-input/",
        views.FuelFactDailyInputView.as_view(),
        name="fuel_fact_daily_input",
    ),
    path(
        "labor-facts/date/<str:date_str>/edit/",
        views.LaborFactEditByDateView.as_view(),
        name="labor_fact_edit_by_date",
    ),
    path(
        "labor-facts/date/<str:date_str>/delete/",
        views.LaborFactDeleteByDateView.as_view(),
        name="labor_fact_delete_by_date",
    ),
    path(
        "labor-facts/range/edit/",
        views.LaborFactEditRangeView.as_view(),
        name="labor_fact_edit_range",
    ),
    path(
        "labor-facts/brigade/<int:brigade_id>/delete/",
        views.LaborFactDeleteByBrigadeView.as_view(),
        name="labor_fact_delete_by_brigade",
    ),
    path("equipment/", views.EquipmentFactListView.as_view(), name="equipment_list"),
    path(
        "equipment/create/",
        views.EquipmentFactCreateView.as_view(),
        name="equipment_create",
    ),
    path(
        "equipment/<int:pk>/update/",
        views.EquipmentFactUpdateView.as_view(),
        name="equipment_update",
    ),
    path(
        "equipment/<int:pk>/delete/",
        views.EquipmentFactDeleteView.as_view(),
        name="equipment_delete",
    ),
    path(
        "equipment-facts/",
        views.EquipmentFactListView.as_view(),
        name="equipment_fact_list",
    ),
    path(
        "equipment-facts/create/",
        views.EquipmentFactCreateView.as_view(),
        name="equipment_fact_create",
    ),
    path(
        "equipment-facts/<int:pk>/update/",
        views.EquipmentFactUpdateView.as_view(),
        name="equipment_fact_update",
    ),
    path(
        "equipment-facts/<int:pk>/delete/",
        views.EquipmentFactDeleteView.as_view(),
        name="equipment_fact_delete",
    ),
    path(
        "equipment-facts/inline-update/",
        views.equipment_fact_inline_update,
        name="equipment_fact_inline_update",
    ),
    path(
        "equipment-facts/date/<str:date_str>/edit/",
        views.EquipmentFactEditByDateView.as_view(),
        name="equipment_fact_edit_by_date",
    ),
    path(
        "equipment-facts/date/<str:date_str>/delete/",
        views.EquipmentFactDeleteByDateView.as_view(),
        name="equipment_fact_delete_by_date",
    ),
    path(
        "equipment-facts/range/edit/",
        views.EquipmentFactEditRangeView.as_view(),
        name="equipment_fact_edit_range",
    ),
    path(
        "equipment-facts/type/<int:equipment_type_id>/delete/",
        views.EquipmentFactDeleteByTypeView.as_view(),
        name="equipment_fact_delete_by_type",
    ),
    path("fuel/", views.FuelFactListView.as_view(), name="fuel_list"),
    path("fuel/create/", views.FuelFactCreateView.as_view(), name="fuel_create"),
    path(
        "fuel/<int:pk>/update/", views.FuelFactUpdateView.as_view(), name="fuel_update"
    ),
    path(
        "fuel/<int:pk>/delete/", views.FuelFactDeleteView.as_view(), name="fuel_delete"
    ),
    path("fuel-facts/", views.FuelFactListView.as_view(), name="fuel_fact_list"),
    path(
        "fuel-facts/create/",
        views.FuelFactCreateView.as_view(),
        name="fuel_fact_create",
    ),
    path(
        "fuel-facts/<int:pk>/update/",
        views.FuelFactUpdateView.as_view(),
        name="fuel_fact_update",
    ),
    path(
        "fuel-facts/<int:pk>/delete/",
        views.FuelFactDeleteView.as_view(),
        name="fuel_fact_delete",
    ),
    path(
        "fuel-facts/inline-update/",
        views.fuel_fact_inline_update,
        name="fuel_fact_inline_update",
    ),
    path(
        "fuel-facts/date/<str:date_str>/edit/",
        views.FuelFactEditByDateView.as_view(),
        name="fuel_fact_edit_by_date",
    ),
    path(
        "fuel-facts/date/<str:date_str>/delete/",
        views.FuelFactDeleteByDateView.as_view(),
        name="fuel_fact_delete_by_date",
    ),
    path(
        "fuel-facts/range/edit/",
        views.FuelFactEditRangeView.as_view(),
        name="fuel_fact_edit_range",
    ),
    path(
        "fuel-facts/type/<str:fuel_type>/delete/",
        views.FuelFactDeleteByTypeView.as_view(),
        name="fuel_fact_delete_by_type",
    ),
    path("labor-plans/", views.LaborPlanListView.as_view(), name="labor_plan_list"),
    path(
        "labor-plans/create/",
        views.LaborPlanCreateView.as_view(),
        name="labor_plan_create",
    ),
    path(
        "labor-plans/create/range/",
        views.LaborPlanRangeCreateView.as_view(),
        name="labor_plan_create_range",
    ),
    path(
        "labor-plans/<int:pk>/update/",
        views.LaborPlanUpdateView.as_view(),
        name="labor_plan_update",
    ),
    path(
        "labor-plans/<int:pk>/delete/",
        views.LaborPlanDeleteView.as_view(),
        name="labor_plan_delete",
    ),
    path(
        "labor-plans/inline-update/",
        views.labor_plan_inline_update,
        name="labor_plan_inline_update",
    ),
    path(
        "labor-plans/date/<str:date_str>/delete/",
        views.LaborPlanDeleteByDateView.as_view(),
        name="labor_plan_delete_by_date",
    ),
    path(
        "labor-plans/date/<str:date_str>/edit/",
        views.LaborPlanEditByDateView.as_view(),
        name="labor_plan_edit_by_date",
    ),
    path(
        "labor-plans/brigade/<int:brigade_id>/delete/",
        views.LaborPlanDeleteByBrigadeView.as_view(),
        name="labor_plan_delete_by_brigade",
    ),
    path(
        "labor-plans/range/edit/",
        views.LaborPlanEditRangeView.as_view(),
        name="labor_plan_edit_range",
    ),
    path(
        "equipment-plans/",
        views.EquipmentPlanListView.as_view(),
        name="equipment_plan_list",
    ),
    path(
        "equipment-plans/create/",
        views.EquipmentPlanCreateView.as_view(),
        name="equipment_plan_create",
    ),
    path(
        "equipment-plans/create/range/",
        views.EquipmentPlanRangeCreateView.as_view(),
        name="equipment_plan_create_range",
    ),
    path(
        "equipment-plans/<int:pk>/update/",
        views.EquipmentPlanUpdateView.as_view(),
        name="equipment_plan_update",
    ),
    path(
        "equipment-plans/<int:pk>/delete/",
        views.EquipmentPlanDeleteView.as_view(),
        name="equipment_plan_delete",
    ),
    path("fuel-plans/", views.FuelPlanListView.as_view(), name="fuel_plan_list"),
    path(
        "fuel-plans/create/",
        views.FuelPlanCreateView.as_view(),
        name="fuel_plan_create",
    ),
    path(
        "fuel-plans/create/range/",
        views.FuelPlanRangeCreateView.as_view(),
        name="fuel_plan_create_range",
    ),
    path(
        "fuel-plans/<int:pk>/update/",
        views.FuelPlanUpdateView.as_view(),
        name="fuel_plan_update",
    ),
    path(
        "fuel-plans/<int:pk>/delete/",
        views.FuelPlanDeleteView.as_view(),
        name="fuel_plan_delete",
    ),
    path("daily/", views.fact_daily_view, name="fact_daily"),
    path(
        "work/<int:work_pk>/labor/create/",
        views.LaborFactCreateView.as_view(),
        name="labor_create_for_work",
    ),
    path(
        "work/<int:work_pk>/equipment/create/",
        views.EquipmentFactCreateView.as_view(),
        name="equipment_create_for_work",
    ),
    path(
        "work/<int:work_pk>/fuel/create/",
        views.FuelFactCreateView.as_view(),
        name="fuel_create_for_work",
    ),
    path(
        "equipment-plans/inline-update/",
        views.equipment_plan_inline_update,
        name="equipment_plan_inline_update",
    ),
    path(
        "equipment-plans/date/<str:date_str>/edit/",
        views.EquipmentPlanEditByDateView.as_view(),
        name="equipment_plan_edit_by_date",
    ),
    path(
        "equipment-plans/date/<str:date_str>/delete/",
        views.EquipmentPlanDeleteByDateView.as_view(),
        name="equipment_plan_delete_by_date",
    ),
    path(
        "equipment-plans/range/edit/",
        views.EquipmentPlanEditRangeView.as_view(),
        name="equipment_plan_edit_range",
    ),
    path(
        "equipment-plans/type/<int:equipment_type_id>/delete/",
        views.EquipmentPlanDeleteByTypeView.as_view(),
        name="equipment_plan_delete_by_type",
    ),
    path(
        "fuel-plans/inline-update/",
        views.fuel_plan_inline_update,
        name="fuel_plan_inline_update",
    ),
    path(
        "fuel-plans/date/<str:date_str>/edit/",
        views.FuelPlanEditByDateView.as_view(),
        name="fuel_plan_edit_by_date",
    ),
    path(
        "fuel-plans/date/<str:date_str>/delete/",
        views.FuelPlanDeleteByDateView.as_view(),
        name="fuel_plan_delete_by_date",
    ),
    path(
        "fuel-plans/range/edit/",
        views.FuelPlanEditRangeView.as_view(),
        name="fuel_plan_edit_range",
    ),
    path(
        "fuel-plans/type/<str:fuel_type>/delete/",
        views.FuelPlanDeleteByTypeView.as_view(),
        name="fuel_plan_delete_by_type",
    ),
    path("fact-input/", views.FactInputView.as_view(), name="fact_input"),
    path("legacy-resources/", views.LegacyList.as_view(), name="legacy_resources"),
    path(
        "legacy-resources/<int:pk>/",
        views.LegacyResolve.as_view(),
        name="legacy_resolve",
    ),
]

from .journal_delete import JournalBulkDelete
urlpatterns += [
    path('journal/facts/<str:kind>/delete/', JournalBulkDelete.as_view(
        allowed_kinds=('work_facts', 'labor_fact', 'equipment_fact', 'fuel_fact')),
        name='journal_fact_bulk_delete'),
    path('journal/plans/<str:kind>/delete/', JournalBulkDelete.as_view(
        allowed_kinds=('labor_plan', 'equipment_plan', 'fuel_plan')),
        name='journal_plan_bulk_delete'),
]

from . import transport_views
urlpatterns += [
    path('transport/', transport_views.board, name='transport_board'),
    path('transport/maintenance/', transport_views.board, {'area': 'maintenance'}, name='transport_maintenance'),
    path('transport/claims/', transport_views.claims, name='transport_claims'),
    path('transport/equipment-options/', transport_views.equipment_choices, name='transport_equipment_choices'),
    path('transport/create/', transport_views.create_machine, name='transport_create'),
    path('transport/<int:pk>/history/', transport_views.history, name='transport_history'),
]

from .history_views import history as fact_history
urlpatterns += [path('fact-history/',fact_history,name='fact_history')]

from . import camp_fuel_views
urlpatterns += [path('transport/fuel/',camp_fuel_views.board,name='camp_fuel')]

from . import transport_details_views
urlpatterns += [path('transport/<int:pk>/details/',transport_details_views.details,name='transport_details')]
from . import transport_inline
urlpatterns += [path('transport/cell/',transport_inline.update,name='transport_cell'),path('transport/employee-options/',transport_inline.choices,name='transport_employee_choices'),path('transport/status-options/create/',transport_inline.add_status,name='transport_status_create')]
from . import deviation_quick_add
urlpatterns += [path('deviation-reasons/quick-add/',deviation_quick_add.create,name='deviation_quick_add')]

from .day_reset import reset as production_day_reset
urlpatterns += [path('day-reset/',production_day_reset,name='production_day_reset')]

from . import copy_previous
urlpatterns += [path('copy-previous/',copy_previous.production,name='production_copy_previous'),path('transport/copy-previous/',copy_previous.equipment,name='transport_copy_previous')]

from . import work_opening_views
urlpatterns += [path('work-opening/', work_opening_views.index, name='work_opening_list'), path('work-opening/<int:pk>/', work_opening_views.edit, name='work_opening_edit')]

from apps.works.schedule_value_views import schedule_value_import
urlpatterns += [path('work-opening/import/', schedule_value_import, {'metric':'opening'}, name='work_opening_import')]

from . import transport_catalogue
urlpatterns += [path('transport/planning-type/propose/',transport_catalogue.propose_type,name='transport_type_propose')]

from apps.planning.smg_meeting import import_sheet
urlpatterns += [path('day-workspace/meeting-import/', import_sheet, name='day_meeting_import')]
