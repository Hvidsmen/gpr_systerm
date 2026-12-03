from django.urls import path
from . import views
from .price_views import WorkPriceChange
from .price_sources import WorkPriceSources
from .unit_views import UnitUpdate, UnitDelete
from .unit_merge import UnitMerge
from .catalogs import WorkGroupList, MeasurementUnitList, quick_create, quick_section_create

app_name = 'works'

urlpatterns = [
    path("price-sources/", WorkPriceSources.as_view(), name="price_sources"),
    path("<int:pk>/price/", WorkPriceChange.as_view(), name="price_change"),
    path("catalogs/groups/", WorkGroupList.as_view(), name="group_list"),
    path("catalogs/groups/create/", quick_create("group"), name="group_create"),
    path("catalogs/units/", MeasurementUnitList.as_view(), name="unit_list"),
    path("catalogs/units/create/", quick_create("unit"), name="unit_create"),
    path("catalogs/sections/create/", quick_section_create, name="section_quick_create"),
    path("catalogs/units/merge/", UnitMerge.as_view(), name="unit_merge"),
    path("catalogs/units/<int:pk>/update/", UnitUpdate.as_view(), name="unit_update"),
    path("catalogs/units/<int:pk>/delete/", UnitDelete.as_view(), name="unit_delete"),
    # Список всех работ
    path('', views.WorkListView.as_view(), name='work_list'),
    path('archive/', views.WorkListView.as_view(archive_mode=True), name='work_archive_list'),

    # Создание НОВОЙ РАБОТЫ (не подработы!)
    path('create/', views.WorkCreateView.as_view(), name='work_create'),

    # Детали работы (список подработ внутри)
    path('<int:pk>/', views.WorkDetailView.as_view(), name='work_detail'),

    # Редактирование работы
    path('<int:pk>/update/', views.WorkUpdateView.as_view(), name='work_update'),

    # Удаление работы
    path('<int:pk>/delete/', views.WorkDeleteView.as_view(), name='work_delete'),

    # === ПОДРАБОТЫ (внутри работы) ===

    # Создание подработы для конкретной работы
    path('<int:work_pk>/item/create/', views.WorkItemCreateView.as_view(), name='work_item_create'),

    # Редактирование подработы
    path('item/<int:pk>/update/', views.WorkItemUpdateView.as_view(), name='work_item_update'),

    # Удаление подработы
    path('item/<int:pk>/delete/', views.WorkItemDeleteView.as_view(), name='work_item_delete'),
# apps/works/urls.py

path('section/create/', views.WorkSectionCreateView.as_view(), name='section_create'),
]
from core.bulk_delete import BulkDelete
urlpatterns += [path("bulk-delete/<str:kind>/", BulkDelete.as_view(allowed_kinds=('works', 'work_groups', 'units')), name="bulk_delete")]

from .merge_views import WorkMergeView
urlpatterns += [path("merge/", WorkMergeView.as_view(), name="work_merge")]

from .batch_prepare import WorkBatchPrepareView
urlpatterns += [path("batch-prepare/", WorkBatchPrepareView.as_view(), name="batch_prepare")]

from .structure_repair import StructureRepairView
urlpatterns += [path("repair-structure/", StructureRepairView.as_view(), name="structure_repair")]

from .append_views import WorkAppendView
urlpatterns += [path("append-to-composite/", WorkAppendView.as_view(), name="work_append")]

from .complex_objects import ComplexObjectCatalogue
urlpatterns += [
    path('complex-objects/',ComplexObjectCatalogue.as_view(),name='complex_object_list'),
    path('complex-objects/<int:pk>/update/',ComplexObjectCatalogue.as_view(),name='complex_object_update'),
]

from .schedule_import import schedule_import
urlpatterns += [path('import-schedule/', schedule_import, name='schedule_import')]

from .copying import copy_view
urlpatterns += [path('copy/<str:kind>/<int:pk>/', copy_view, name='catalogue_copy')]

from .purge import purge
urlpatterns += [path('purge/',purge,name='work_purge')]

from .conversion import conversion
urlpatterns += [path('convert/<str:kind>/<int:pk>/',conversion,name='group_conversion')]

from .complex_purge import purge_complex
urlpatterns += [path('complex-objects/purge/',purge_complex,name='complex_purge')]

from .complex_objects import complex_object_detail
urlpatterns += [path('complex-objects/<int:pk>/',complex_object_detail,name='complex_object_detail')]

from .cost_shares import CostSharesUpdate
urlpatterns += [path('<int:pk>/cost-shares/', CostSharesUpdate.as_view(), name='work_cost_shares')]

from .structure import WorkStructureUpdate
urlpatterns += [path('<int:pk>/structure/', WorkStructureUpdate.as_view(), name='work_structure_update')]

from .archive import catalogue_archive, catalogue_bulk_archive
urlpatterns += [
    path('archive/bulk/', catalogue_bulk_archive, name='catalogue_bulk_archive'),
    path('archive/<str:kind>/<int:pk>/', catalogue_archive, name='catalogue_archive'),
]

from .propagation import confirm
urlpatterns += [path('confirm-changes/',confirm,name='work_change_confirm')]
