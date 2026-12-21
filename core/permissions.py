"""Central role policy and construction-object scope for planning and fact entry."""
from contextvars import ContextVar

from django.core.exceptions import PermissionDenied

from .plan_approval import DEPARTMENT_ROLES, ACTION_ROLES
GLOBAL_APPROVAL_ROLES = DEPARTMENT_ROLES | {'CEO'}
ALL_FACT_DISPATCHER = 'ALL_FACT_DISPATCHER'
UAT_INTEGRATION_ROLES = {'ADMIN', ALL_FACT_DISPATCHER}
FUEL_WAREHOUSE = 'FUEL_WAREHOUSE'
TRANSPORT_DISPATCHER='TRANSPORT_DISPATCHER'
ESTIMATOR='ESTIMATOR'
ESTIMATOR_HEAD='ESTIMATOR_HEAD'
ESTIMATOR_ROLES={ESTIMATOR,ESTIMATOR_HEAD}
DISPATCHER_ROLES = {FUEL_WAREHOUSE,'DISPATCHER','PERSONNEL_DISPATCHER','MECHANIZATION_DISPATCHER',ALL_FACT_DISPATCHER}
ROLES = DISPATCHER_ROLES | {TRANSPORT_DISPATCHER,'ADMIN', 'PLANNER', 'MANAGER', 'FOREMAN', 'DISPATCHER', 'OBSERVER','COMMANDANT'} | ESTIMATOR_ROLES | (GLOBAL_APPROVAL_ROLES - {'RMM_SERVICE'})
MOVEMENT_APPROVAL_ROLES={'SITE_CHIEF','PEREVAKHTA_SPECIALIST','DUDINKA_HEAD','DUDINKA_SECURITY_DEPUTY','CHIEF_MECHANIC','PARAMEDIC','PERSONNEL_SPECIALIST','LABOR_ECONOMIST'}
ROLES |= MOVEMENT_APPROVAL_ROLES
PEREVAKHTA_SPECIALIST='PEREVAKHTA_SPECIALIST'
READ_ROLES = {'ADMIN', 'PLANNER', 'MANAGER', 'SITE_CHIEF', 'OBSERVER'} | ESTIMATOR_ROLES | GLOBAL_APPROVAL_ROLES
PLAN_ROLES = {'ADMIN', 'PLANNER'}
PERSONNEL_CATALOG_MANAGER = 'PERSONNEL_CATALOG_MANAGER'
EQUIPMENT_CATALOG_MANAGER = 'EQUIPMENT_CATALOG_MANAGER'
CATALOG_MANAGER_ROLES = {PERSONNEL_CATALOG_MANAGER, EQUIPMENT_CATALOG_MANAGER}
RECRUITER='RECRUITER'
RECRUITMENT_HEAD='RECRUITMENT_HEAD'
RECRUITMENT_ROLES={RECRUITER,RECRUITMENT_HEAD}
RECRUITMENT_REQUESTER='RECRUITMENT_REQUESTER'
ROLES |= CATALOG_MANAGER_ROLES | RECRUITMENT_ROLES
RMM_SERVICE='RMM_SERVICE'
# Narrow operational roles stay outside the general portal roles. Their routes
# are explicitly whitelisted below so assigning one never grants broad access.
ASSIGNABLE_ROLES=ROLES | {RMM_SERVICE,RECRUITMENT_REQUESTER}
RMM_REPORT_ROLES=READ_ROLES | {RMM_SERVICE}
PERSONNEL_CATALOG_EDIT_ROLES = PLAN_ROLES | {PERSONNEL_CATALOG_MANAGER,PEREVAKHTA_SPECIALIST}
PERSONNEL_CATALOG_READ_ROLES = READ_ROLES | {PERSONNEL_CATALOG_MANAGER,PEREVAKHTA_SPECIALIST}
EQUIPMENT_CATALOG_EDIT_ROLES = PLAN_ROLES | {EQUIPMENT_CATALOG_MANAGER, 'MECHANIZATION_DISPATCHER'}
EQUIPMENT_CATALOG_READ_ROLES = READ_ROLES | {EQUIPMENT_CATALOG_MANAGER,'MECHANIZATION_DISPATCHER'}
FACT_ROLES = {'ADMIN', 'FOREMAN'} | DISPATCHER_ROLES
APPROVAL_ROLES = {'ADMIN', 'MANAGER'}
FULL_VIEW_ROLE = 'CEO'
SAFE_VIEW_METHODS = {'GET', 'HEAD', 'OPTIONS'}
FULL_VIEW_SIDE_EFFECT_ROUTES = {
    ('accounts', 'impersonation_start'),
    ('accounts', 'training_enter'),
}
_request_method = ContextVar('permission_request_method', default=None)


def set_request_method(method):
    """Expose the active HTTP method to view-level role checks."""
    return _request_method.set(method)


def reset_request_method(token):
    _request_method.reset(token)


def has_full_view_access(user, method=None):
    """The CEO may inspect every company section, but never gains write rights."""
    active_method = method or _request_method.get()
    return FULL_VIEW_ROLE in role_codes(user) and active_method in SAFE_VIEW_METHODS


def catalogue_read_roles(model_label):
    if model_label in {'resources.Employee', 'resources.Brigade', 'resources.Position',
                       'resources.BrigadeGroup', 'resources.BrigadeMacroGroup'}:
        return PERSONNEL_CATALOG_READ_ROLES
    if model_label in {'resources.Equipment', 'resources.EquipmentType', 'resources.EquipmentCategory'}:
        return EQUIPMENT_CATALOG_READ_ROLES
    return READ_ROLES


def role_code(user):
    if user.is_superuser:
        return 'ADMIN'
    return user.role.code if user.role_id else None


def role_codes(user):
    """All effective roles, including roles inherited from every access group."""
    if not getattr(user, 'is_authenticated', False):
        return set()
    cached = getattr(user, '_effective_role_codes', None)
    if cached is not None:
        return set(cached)
    if user.is_superuser:
        return {'ADMIN'}
    codes = {user.role.code} if user.role_id else set()
    if user.access_group_id:
        codes.add(user.access_group.role.code)
    if user.pk:
        cached = getattr(getattr(user, '_prefetched_objects_cache', {}), 'get', lambda *_: None)('access_groups')
        if cached is not None:
            codes.update(group.role.code for group in cached)
        else:
            codes.update(user.access_groups.values_list('role__code', flat=True))
    user._effective_role_codes = frozenset(codes)
    return codes


def has_role(user, code):
    return code in role_codes(user)


def is_planner_observer(user):
    codes = role_codes(user)
    return {'PLANNER', 'OBSERVER'} <= codes and 'ADMIN' not in codes


def planner_fact_object_allowed(user, obj):
    """Observer visibility alone never grants entry. Both empty lists mean all company sites."""
    if not is_planner_observer(user) or not user.company_id or obj.company_id != user.company_id:
        return False
    if object_scope_is_unrestricted(user):
        return True
    assignments = user.assigned_objects.all() | user.production_additional_objects.all()
    return assignments.filter(pk=obj.pk, company_id=user.company_id).exists()


def require_day_entry(user, obj, roles=FACT_ROLES, *, employee_details=False):
    """Keep regular editor permissions and limit the extra grant to this object."""
    if not is_planner_observer(user):
        return require_roles(user, roles)
    if not planner_fact_object_allowed(user, obj):
        raise PermissionDenied('Для ввода факта объект должен быть назначен пользователю.')
    if employee_details and obj.is_external:
        raise PermissionDenied('На внешнем объекте вводится численность по должностям.')


def require_roles(user, roles):
    if (not user.is_authenticated or not user.company_id or
            role_codes(user).isdisjoint(roles) and not has_full_view_access(user)):
        raise PermissionDenied('Роль пользователя не разрешает это действие.')


def approval_role(user):
    codes = role_codes(user)
    if 'ADMIN' in codes:
        return 'ADMIN'
    return next((code for code in codes if code in GLOBAL_APPROVAL_ROLES), role_code(user))


def require_global_action(user, action):
    roles = {
        'submit': {'PLANNER','MANAGER','SITE_CHIEF'},
        **ACTION_ROLES,
        'approve': {'CEO'},
        'complete': {'CEO'},
        'reject': GLOBAL_APPROVAL_ROLES,
    }.get(action)
    if roles is None:
        require_roles(user, PLAN_ROLES)
    elif not user.is_authenticated or not user.company_id or role_codes(user).isdisjoint(roles | {'ADMIN'}):
        raise PermissionDenied('Действие доступно планировщику, ответственному согласующему, генеральному директору или администратору.')


PRODUCTION_DISPATCHERS = {'DISPATCHER', 'MECHANIZATION_DISPATCHER', 'ALL_FACT_DISPATCHER'}
EMPTY_OBJECT_SCOPE_MEANS_ALL = {'MECHANIZATION_DISPATCHER', 'PLANNER'}


def object_scope_is_unrestricted(user, codes=None):
    """With neither main nor extra assignments these roles cover the company."""
    codes = role_codes(user) if codes is None else codes
    if codes.isdisjoint(EMPTY_OBJECT_SCOPE_MEANS_ALL) or not user.company_id:
        return False
    company = user.company
    return (
        not user.assigned_objects.filter(company=company).exists()
        and not user.production_additional_objects.filter(company=company).exists()
    )


def scope_queryset(queryset, user, include_archived=False, *, production_scope=False):
    """Company scope; production access includes extra editable objects without daily task subscription."""
    name = queryset.model._meta.label
    queryset = queryset.filter(**{('schedule__company' if name == 'planning.DailyScheduleEntry' else 'company'): user.company})
    if not include_archived:
        archive_paths = {
            'planning.PlanningWorkspace':'is_archived',
            'planning.GlobalPlanVersion':'workspace__is_archived',
            'planning.CarryoverReviewTask':'version__workspace__is_archived',
        }
        if name in archive_paths:
            queryset = queryset.exclude(**{archive_paths[name]:True})
        if name in {'planning.EstimateReviewTask','planning.WorkTask'}:
            from django.db.models import Q
            queryset = queryset.exclude(Q(version__workspace__is_archived=True) & Q(schedule__isnull=True))
    codes = role_codes(user)
    scoped_roles = {'FOREMAN','PLANNER'} | DISPATCHER_ROLES
    if not codes or not codes.issubset(scoped_roles):
        return queryset
    if object_scope_is_unrestricted(user, codes):
        return queryset
    permitted_objects = user.assigned_objects.filter(company=user.company)
    if production_scope and not codes.isdisjoint(PRODUCTION_DISPATCHERS):
        permitted_objects = (permitted_objects | user.production_additional_objects.filter(company=user.company)).distinct()
    paths = {
        'projects.ConstructionObject': 'pk',
        'projects.Section': 'construction_object_id',
        'projects.Project': 'construction_objects__pk',
        'works.ProjectWork': 'section__construction_object_id',
        'works.ProjectWorkItem': 'project_work__section__construction_object_id',
        'production.DailyFact': 'project_work__section__construction_object_id',
        'planning.MonthlyPlan': 'project_work__section__construction_object_id',
        'planning.PlanVersion': 'monthly_plan__project_work__section__construction_object_id',
        'planning.DailyPlan': 'plan_version__monthly_plan__project_work__section__construction_object_id',
        'planning.DailySchedule': 'construction_object_id',
        'planning.DailyScheduleEntry': 'schedule__construction_object_id',
        'planning.CarryoverReviewTask': 'version__construction_object_id',
        'planning.EstimateReviewTask': 'version__construction_object_id',
        'planning.ProjectPlanVersion': 'members__construction_object_id',
    }
    if name == 'planning.ProjectPlanVersion' and 'PLANNER' in codes:
        from apps.projects.models import ConstructionObject
        permitted = user.assigned_objects.filter(company=user.company).values('pk')
        other = ConstructionObject.objects.filter(company=user.company).exclude(pk__in=permitted)
        return queryset.filter(project__construction_objects__pk__in=permitted).exclude(members__construction_object__in=other).distinct()
    if name == 'planning.WorkTask' and 'PLANNER' in codes:
        from django.db.models import Q
        return queryset.filter(Q(construction_object__in=user.assigned_objects.filter(company=user.company)) | Q(construction_object__isnull=True))
    if name == 'planning.EstimateReviewTask':
        from django.db.models import Q
        ids = user.assigned_objects.filter(company=user.company).values('pk')
        return queryset.filter(Q(version__construction_object_id__in=ids) | Q(schedule__construction_object_id__in=ids))
    path = paths.get(name)
    if path is None and any(field.name == 'construction_object' for field in queryset.model._meta.fields):
        path = 'construction_object_id'
    if path:
        return queryset.filter(**{path + '__in': permitted_objects.values('pk')}).distinct()
    return queryset


def can_handle_pass_tasks(user):
    codes = role_codes(user)
    if 'ADMIN' in codes:
        return True
    if 'SECURITY_HEAD' not in codes or not user.company_id or not user.is_active or user.archived_at:
        return False
    from apps.accounts.models import PassTaskMatrix
    # Keep a restricted list closed even if its last member loses the role.
    return not PassTaskMatrix.objects.filter(company_id=user.company_id, restricted=True).exclude(
        executors=user).exists()


def check_route(user, match, method):
    namespace, name = match.namespace, match.url_name
    codes = role_codes(user)
    from django.conf import settings
    if getattr(settings,'TRAINING_MODE',False) and namespace=='accounts':
        from apps.accounts.training_middleware import TrainingGuard
        if name in TrainingGuard.blocked:raise PermissionDenied('Действие доступно только в основном портале.')
    if FULL_VIEW_ROLE in codes and method in SAFE_VIEW_METHODS and (namespace, name) in FULL_VIEW_SIDE_EFFECT_ROUTES:
        raise PermissionDenied('Генеральному директору доступен просмотр, но не запуск действий от имени других пользователей.')
    admin_only_catalogue_creation = {
        ('planning', 'quick_work_create'),
        ('planning', 'catalogue_propose'),
        ('works', 'work_create'),
        ('works', 'work_item_create'),
        ('works', 'schedule_import'),
        ('works', 'catalogue_copy'),
        ('resources', 'employee_create'),
        ('resources', 'brigade_create'),
        ('resources', 'equipment_type_create'),
        ('resources', 'equipment_type_import'),
        ('resources', 'equipment_type_quick_create'),
        ('resources', 'equipment_unit_create'),
    }
    if (namespace, name) in admin_only_catalogue_creation:
        equipment_creation = namespace == 'resources' and name.startswith('equipment_')
        require_roles(user, {'ADMIN', 'MECHANIZATION_DISPATCHER'} if equipment_creation else {'ADMIN'})
        return
    if namespace == 'works' and name == 'complex_object_list' and method not in SAFE_VIEW_METHODS:
        require_roles(user, {'ADMIN'})
        return
    if namespace=='personnel' and name in {'pass_tasks','pass_task','pass_document'}:
        if not can_handle_pass_tasks(user):raise PermissionDenied
        return
    if has_full_view_access(user, method):
        return
    if namespace=='accounts' and name in {'training_enter','training_consume','training_health'}:
        require_roles(user,ROLES);return
    if namespace=='instructions' and name in {'index','article'}:
        require_roles(user,ROLES|{RECRUITMENT_REQUESTER})
        if method not in {'GET','HEAD'}:raise PermissionDenied
        return
    if codes == {RMM_SERVICE}:
        require_roles(user,{RMM_SERVICE})
        own_account = namespace == 'accounts' and (
            name in {'settings','logout','password_change','access_pending','impersonation_stop'}
            or name == 'user_detail' and match.kwargs.get('pk') == user.pk
        )
        planning_routes = namespace == 'planning' and name in {
            'workspace_list','workspace_detail','workspace_edit','workspace_months',
            'daily_schedule_list','daily_schedule_detail','daily_schedule_edit','daily_schedule_apply',
            'global_detail','global_action','approval_list',
            'preparation_gpr','preparation_smg','task_list','task_detail',
        }
        report_routes = namespace == 'planning' and name in {'pivot_report_list','pivot_fact_list'}
        if own_account or planning_routes or report_routes:
            return
        raise PermissionDenied('Службе РММ доступны назначенные группы должностей в ГПР и СМГ, своё согласование, задания и отчёты факта / план-факта.')
    if codes == {RECRUITMENT_REQUESTER}:
        require_roles(user,{RECRUITMENT_REQUESTER})
        own_account = namespace == 'accounts' and (
            name in {'settings','logout','password_change','access_pending','impersonation_stop'}
            or name == 'user_detail' and match.kwargs.get('pk') == user.pk
        )
        request_routes = namespace == 'personnel' and name in {
            'recruitment_requests','recruitment_create','recruitment_detail',
            'recruitment_edit','recruitment_document',
        }
        approval_routes = namespace == 'accounts' and name in {'approval_center','approval_detail'}
        if own_account or approval_routes or request_routes or namespace == 'dashboard' and name == 'index' and method in SAFE_VIEW_METHODS:
            return
        raise PermissionDenied('Роль «Заявки на подбор персонала» работает только с созданием и сопровождением заявок.')
    if codes and codes.issubset(RECRUITMENT_ROLES):
        require_roles(user,RECRUITMENT_ROLES)
        own_account = namespace == 'accounts' and (name in {'settings','logout','password_change','access_pending','impersonation_stop'} or name == 'user_detail' and match.kwargs.get('pk') == user.pk)
        recruitment_routes = namespace == 'personnel' and name in {'recruitment_list','recruitment_ready','recruitment_requests','recruitment_detail','recruitment_candidate_create','recruitment_candidate_edit','recruitment_candidate_card','recruitment_candidate_inline','recruitment_candidate_merge','recruitment_candidate_delete','recruitment_candidate_restart','recruitment_candidate_stage','recruitment_candidate_stage_advance','recruitment_candidate_stage_return','recruitment_candidate_employment','recruitment_handoff','recruitment_document','recruitment_pool_document','recruitment_pool','recruitment_pool_create','recruitment_reserve_create','recruitment_pool_edit','recruitment_pool_import','recruitment_specialists','base_city_list'}
        if RECRUITMENT_HEAD in codes and namespace=='personnel' and name in {'base_city_create','base_city_update','base_city_archive','base_city_restore','base_city_merge','base_city_delete'}:
            return
        if RECRUITMENT_HEAD in codes and namespace=='personnel' and name in {'recruitment_specialist_create','recruitment_specialist_edit','recruitment_specialist_delete'}:
            return
        if own_account or recruitment_routes or namespace == 'dashboard' and name == 'index' and method in {'GET','HEAD'}:return
        raise PermissionDenied('Роли банка сотрудников работают только с заявками на подбор, кандидатами и рекрутерами.')
    if namespace == 'personnel' and name.startswith('recruitment_'):
        from apps.personnel.recruitment import ARRIVAL_PROCESSORS,ASSIGN,READ,DISPATCH,RECRUIT
        write_roles = ASSIGN if name in {'recruitment_specialist_create','recruitment_specialist_edit','recruitment_specialist_delete'} else ARRIVAL_PROCESSORS if name in {'recruitment_ready_arrival_bulk','recruitment_arrival_bulk_edit'} else DISPATCH if name in {'recruitment_create','recruitment_edit','recruitment_arrival'} else RECRUIT if name in {'recruitment_candidate_create','recruitment_candidate_edit','recruitment_candidate_merge','recruitment_candidate_delete','recruitment_candidate_restart','recruitment_candidate_stage','recruitment_candidate_stage_advance','recruitment_candidate_stage_return','recruitment_candidate_employment','recruitment_handoff','recruitment_pool_create','recruitment_reserve_create','recruitment_pool_edit','recruitment_pool_import'} else READ
        require_roles(user, write_roles)
        return
    if namespace=='personnel' and name=='my_movement_requests':
        require_roles(user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'});return
    if codes == {FUEL_WAREHOUSE}:
        require_roles(user, {FUEL_WAREHOUSE})
        own_account = namespace == 'accounts' and (name in {'settings', 'logout', 'password_change', 'access_pending', 'impersonation_stop'} or name == 'user_detail' and match.kwargs.get('pk') == user.pk)
        fuel_routes = namespace == 'production' and name in {'camp_fuel', 'fact_history'}
        own_tasks = namespace == 'planning' and name in {'task_list', 'task_detail'}
        if own_account or fuel_routes or own_tasks:
            return
        raise PermissionDenied('Роль «Склад ГСМ» разрешает только учёт топлива за день.')
    if codes and codes.issubset(CATALOG_MANAGER_ROLES):
        # Catalogue custodians have no implicit access to plans, facts or admin.
        require_roles(user, CATALOG_MANAGER_ROLES)
        own_account = namespace == 'accounts' and (
            name in {'settings', 'logout', 'password_change', 'access_pending', 'impersonation_stop'}
            or name == 'user_detail' and match.kwargs.get('pk') == user.pk)
        personnel_routes = {
            'employee_list', 'employee_detail', 'employee_create', 'employee_update',
            'brigade_list', 'brigade_create', 'brigade_update', 'brigade_export',
            'brigade_import', 'brigade_import_template', 'brigade_merge', 'brigade_batch_merge',
            'brigade_link_employees', 'brigade_bulk_group', 'brigade_group_history',
            'brigade_group_undo', 'brigade_group_list',
            'brigade_group_create', 'brigade_group_update', 'brigade_group_merge',
            'brigade_macro_group_list', 'brigade_macro_group_create', 'position_list', 'position_update',
        }
        equipment_routes = {
            'equipment_type_list', 'equipment_type_create', 'equipment_type_update',
            'equipment_type_export', 'equipment_type_import', 'equipment_import_template',
            'equipment_type_merge', 'equipment_type_quick_create', 'equipment_bulk_group', 'equipment_crew',
            'equipment_category_list', 'equipment_category_create', 'equipment_category_update',
            'equipment_category_merge', 'equipment_unit_list', 'equipment_unit_detail',
            'equipment_unit_create', 'equipment_unit_update', 'equipment_group_import',
        }
        personnel_routes |= {'catalogue_review_list', 'catalogue_review_detail','catalogue_association_import'}
        equipment_routes |= {'catalogue_review_list', 'catalogue_review_detail','catalogue_association_import'}
        routes = set()
        if PERSONNEL_CATALOG_MANAGER in codes: routes |= personnel_routes
        if EQUIPMENT_CATALOG_MANAGER in codes: routes |= equipment_routes
        own_tasks = namespace == 'planning' and name in {'task_list','task_detail'} and (name == 'task_detail' or method in {'GET','HEAD'})
        personnel_catalogue_route=(PERSONNEL_CATALOG_MANAGER in codes and namespace=='personnel' and name.startswith('base_city_'))
        if own_account or own_tasks or namespace == 'resources' and name in routes or personnel_catalogue_route:
            return
        raise PermissionDenied('Доступ разрешён только к справочникам вашего направления.')
    if namespace=='resources' and name in {'equipment_unit_list','equipment_unit_detail','equipment_type_list'} and method in {'GET','HEAD'}:
        require_roles(user,EQUIPMENT_CATALOG_READ_ROLES);return
    if namespace=='resources' and name=='equipment_bulk_group':
        require_roles(user,EQUIPMENT_CATALOG_EDIT_ROLES);return
    if namespace == 'resources' and name in {'catalogue_review_list', 'catalogue_review_detail'}:
        require_roles(user, {'ADMIN','PLANNER','MANAGER','MECHANIZATION_DISPATCHER','ALL_FACT_DISPATCHER'} | CATALOG_MANAGER_ROLES); return
    if namespace == 'planning' and name in {'catalogue_propose','catalogue_fix'}:
        require_roles(user, {'ADMIN','PLANNER','MANAGER'}); return
    if namespace=='personnel' and name in {'lodging_import','lodging_import_review'}:
        require_roles(user,{'ADMIN'});return
    if namespace=='personnel' and name.startswith('lodging'):
        from apps.personnel.lodging import OPERATORS,READERS
        from apps.personnel.lodging_sync import HR_OPERATORS
        require_roles(user,READERS if method in {'GET','HEAD'} and name in {'lodging','lodging_sync','lodging_sync_status'} else OPERATORS|HR_OPERATORS if name=='lodging_sync' else OPERATORS);return
    if namespace == 'resources' and name in {'transport_import','transport_import_review','transport_import_errors','transport_import_correction','transport_import_source'}:
        from apps.production.transport import OPERATORS
        require_roles(user,OPERATORS);return
    if namespace=='production' and name.startswith('work_opening_'):
        require_roles(user,{'ADMIN'});return
    if namespace=='production' and name=='production_day_reset':
        require_roles(user,{'ADMIN'});return
    if namespace=='production' and name=='deviation_quick_add':
        require_roles(user,FACT_ROLES);return
    if namespace == 'production' and name=='fact_history':
        require_roles(user,READ_ROLES|FACT_ROLES|{'COMMANDANT'})
        return
    if namespace == 'production' and name == 'camp_fuel':
        from apps.production.fuel_access import OPERATORS, READERS
        require_roles(user, READERS if method in {'GET', 'HEAD'} else OPERATORS); return
    if namespace == 'production' and name in {'transport_board','transport_maintenance','transport_claims','transport_create','transport_history','transport_details','transport_cell','transport_employee_choices','transport_status_create','transport_copy_previous','transport_type_propose'}:
        from apps.production.transport import OPERATORS,READERS
        require_roles(user,READERS if method in {'GET','HEAD'} and name in {'transport_board','transport_maintenance','transport_history','transport_details'} else OPERATORS)
        return
    if namespace == 'production' and name in {'equipment_assignment_list', 'equipment_history_detail'}:
        require_roles(user, READ_ROLES | {'MECHANIZATION_DISPATCHER', 'ALL_FACT_DISPATCHER'} if method in {'GET', 'HEAD'} else {'ADMIN', 'MECHANIZATION_DISPATCHER', 'ALL_FACT_DISPATCHER'});return
    if namespace == 'resources' and name in {'employee_zup_import','employee_position_report','brigade_zup_employees'}:
        require_roles(user, {'ADMIN'});return
    if namespace=='resources' and name in {'employee_list','employee_detail'}:
        require_roles(user,READ_ROLES|{'HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST','MECHANIZATION_DISPATCHER','ALL_FACT_DISPATCHER','DISPATCHER','COMMANDANT'});return
    if namespace=='resources' and name=='employee_phone_update':
        require_roles(user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'});return
    if namespace == 'resources' and name in {'employee_create', 'employee_update'}:
        require_roles(user, {'ADMIN', 'HR_HEAD', 'PLANNER','PEREVAKHTA_SPECIALIST'});return
    if namespace=='resources' and name in {
        'brigade_list','brigade_create','brigade_update','brigade_export','brigade_import','brigade_import_template',
        'brigade_merge','brigade_batch_merge','brigade_link_employees','brigade_bulk_group',
        'brigade_group_history','brigade_group_undo','brigade_group_list',
        'brigade_group_create','brigade_group_update','brigade_group_merge','brigade_macro_group_list',
        'brigade_macro_group_create','position_list','position_update'}:
        read=name.endswith(('_list','_export'))
        require_roles(user,PERSONNEL_CATALOG_READ_ROLES if read else PERSONNEL_CATALOG_EDIT_ROLES);return
    if namespace == 'accounts' and name in {'password_change','access_pending','impersonation_stop'}:
        return
    if namespace == 'accounts' and name == 'uat_vehicles':
        require_roles(
            user,
            READ_ROLES | {'MECHANIZATION_DISPATCHER', ALL_FACT_DISPATCHER}
            if method in {'GET', 'HEAD'} else {'ADMIN', 'MECHANIZATION_DISPATCHER'},
        )
        return
    if namespace == 'accounts' and name == 'uat_departments':
        require_roles(
            user,
            READ_ROLES | {'MECHANIZATION_DISPATCHER', ALL_FACT_DISPATCHER}
            if method in {'GET', 'HEAD'} else {'ADMIN', 'MECHANIZATION_DISPATCHER'},
        )
        return
    if namespace == 'accounts' and name in {'uat_waybills', 'uat_repairs'}:
        require_roles(
            user,
            READ_ROLES | {'MECHANIZATION_DISPATCHER', ALL_FACT_DISPATCHER}
            if method in {'GET', 'HEAD'} else {'ADMIN'},
        )
        return
    if namespace == 'accounts' and name == 'uat_journal':
        require_roles(
            user,
            READ_ROLES | {'MECHANIZATION_DISPATCHER', ALL_FACT_DISPATCHER}
            if method in {'GET', 'HEAD'} else {'ADMIN', 'MECHANIZATION_DISPATCHER'},
        )
        return
    if namespace == 'accounts' and name in {'uat', 'uat_status'}:
        require_roles(user, UAT_INTEGRATION_ROLES)
        return
    if namespace == 'accounts' and name == 'one_c_report' and method in {'GET', 'HEAD'}:
        require_roles(user, UAT_INTEGRATION_ROLES)
        return
    if namespace == 'planning' and name in {'resource_replace_gpr','resource_replace_smg'}:
        require_roles(user, PLAN_ROLES | {'MANAGER'}); return
    if namespace == 'planning' and name in {'gpr_planner_assign','smg_planner_assign'}:
        require_roles(user, {'ADMIN'}); return
    if namespace == 'planning' and name in {'workspace_edit','workspace_months'}:
        require_roles(user, READ_ROLES if method in {'GET','HEAD'} else PLAN_ROLES|{'MANAGER','SITE_CHIEF','TECH_HEAD','SBO_HEAD',RMM_SERVICE});return
    if namespace == 'planning' and name == 'approval_reminder':
        require_roles(user, PLAN_ROLES | {'MANAGER', 'SITE_CHIEF'})
        return
    if namespace == 'planning' and name=='smg_meeting_import':
        require_roles(user, PLAN_ROLES);return
    if namespace == 'planning' and name=='daily_schedule_detail':
        require_roles(user,READ_ROLES if method in {'GET','HEAD'} else PLAN_ROLES|{'MANAGER','SITE_CHIEF','TECH_HEAD','SBO_HEAD',RMM_SERVICE});return
    if namespace == 'planning' and name=='daily_schedule_apply':
        # This endpoint also receives department approval decisions.  The
        # view/service performs the object, assignee and action checks; the
        # route guard must not reject an appointed approver beforehand.
        require_roles(user,PLAN_ROLES | GLOBAL_APPROVAL_ROLES | ESTIMATOR_ROLES);return
    if namespace == 'planning' and name=='smg_cancel_approval':
        require_roles(user,{'ADMIN','CEO'});return
    if namespace == 'planning' and name=='smg_compare':
        require_roles(user,READ_ROLES);return
    if namespace == 'planning' and name=='smg_copy_gpr':
        require_roles(user,PLAN_ROLES|{'MANAGER'});return
    if namespace == 'planning' and name.startswith('object_plan_'):
        require_roles(user, READ_ROLES if name in {'object_plan_list','object_plan_detail'} and method in {'GET','HEAD'} else PLAN_ROLES)
        return
    if namespace == 'planning' and name in {'pivot_report_list','pivot_fact_list','pivot_gpr_detail','pivot_smg_detail'}:
        require_roles(user, RMM_REPORT_ROLES if name in {'pivot_report_list','pivot_fact_list'} else READ_ROLES)
        return
    if namespace=='personnel' and name=='camps' and method in {'GET','HEAD'}:
        require_roles(user,READ_ROLES|{'HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST','MECHANIZATION_DISPATCHER','ALL_FACT_DISPATCHER','COMMANDANT'});return
    if namespace=='personnel' and name.startswith('base_city_'):
        from apps.personnel.recruitment import READ
        managers={'ADMIN','HR_HEAD',RECRUITMENT_HEAD,PERSONNEL_CATALOG_MANAGER,'PEREVAKHTA_SPECIALIST'}
        require_roles(user,READ|{PERSONNEL_CATALOG_MANAGER} if name=='base_city_list' else managers);return
    if namespace=='personnel' and name=='employee_search' and method in {'GET','HEAD'}:
        # The lodging screen uses the same company-scoped remote employee
        # selector as personnel forms.  Commandants may search employees for
        # accommodation without receiving access to personnel administration.
        require_roles(user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST','COMMANDANT'});return
    if namespace=='personnel' and name=='movements':
        require_roles(user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'});return
    if namespace=='personnel' and name=='movement_review_accept':
        require_roles(user,{'ADMIN','HR_HEAD','PERSONNEL_DISPATCHER','MANAGER'}|MOVEMENT_APPROVAL_ROLES);return
    if namespace == 'personnel':
        require_roles(user, {'ADMIN', 'HR_HEAD', 'PERSONNEL_DISPATCHER','PEREVAKHTA_SPECIALIST'})
        return
    if namespace == 'planning' and name in {'work_resources_gpr','work_resources_smg','work_resource_edit_gpr','work_resource_edit_smg','work_resources_graph_gpr','work_resources_graph_smg','work_resources_links_gpr','work_resources_links_smg','work_resources_save_smg'}:
        require_roles(user, READ_ROLES if method in {'GET','HEAD'} else {'ADMIN','PLANNER','MANAGER','SITE_CHIEF'})
        return
    if (namespace=='planning' and name in {'design_preview','decomposition_report','decomposition_gpr','decomposition_smg'}) or (namespace=='resources' and name=='equipment_crew'):
        require_roles(user,READ_ROLES if method in {'GET','HEAD'} else PLAN_ROLES)
        return
    if codes == {'OBSERVER'}:
        require_roles(user, READ_ROLES)
        if namespace == 'accounts' and name == 'logout':
            return
        if method not in {'GET', 'HEAD', 'OPTIONS'}:
            raise PermissionDenied('Наблюдателю доступен только просмотр данных.')
        if namespace == 'accounts':
            if name == 'settings' or name == 'user_detail' and match.kwargs.get('pk') == user.pk:
                return
        elif namespace in {'dashboard', 'planning', 'production', 'rotation', 'projects', 'works', 'resources', 'estimates'}:
            if name.endswith(('_list', '_detail', '_export', '_versions')) or name in {'daily_schedule_edit', 'index', 'revenue', 'report_matrix', 'plan_matrix', 'fact_day_workspace', 'fact_daily', 'fact_input', 'equipment_report', 'production_day_summary'}:
                return
        raise PermissionDenied('Наблюдателю доступен только просмотр данных.')
    if namespace == 'accounts':
        if name in {'settings', 'logout'}:
            return
        if name == 'user_detail' and match.kwargs.get('pk') == user.pk:
            return
        require_roles(user, {'ADMIN'})
        return
    require_roles(user, ROLES)
    if namespace == 'dashboard':
        require_roles(user, READ_ROLES)
        return
    if namespace == 'production':
        # These views check the selected object again on every request.
        if name in {'fact_day_workspace', 'day_meeting_import', 'production_live',
                    'production_batch_save', 'work_claims', 'production_employee_search',
                    'production_crews', 'production_links', 'production_copy_previous',
                    'actuation_reason_propose', 'actuation_documents', 'actuation_document_remove'} and is_planner_observer(user):
            return
        if name=='operational_matches':
            require_roles(user,PLAN_ROLES);return
        if name in {'actuation_reason_propose','actuation_documents','actuation_document_download','actuation_document_remove','actuation_reason_review','actuation_reason_reviews'}:
            from apps.production.actuation_reasons import EDITORS, REVIEWERS
            require_roles(user, REVIEWERS | EDITORS | READ_ROLES if method in {'GET','HEAD'} else REVIEWERS if name=='actuation_reason_review' else EDITORS)
            return
        if name=='production_report_download':
            require_roles(user,READ_ROLES|{'DISPATCHER','ALL_FACT_DISPATCHER','MECHANIZATION_DISPATCHER'})
            return
        if name in {'smg_period_detail','smg_period_export','production_day_summary'}:
            require_roles(user,READ_ROLES|{'DISPATCHER','ALL_FACT_DISPATCHER','MECHANIZATION_DISPATCHER'})
            return
        if name=='equipment_report':
            require_roles(user,READ_ROLES|{'DISPATCHER','ALL_FACT_DISPATCHER','MECHANIZATION_DISPATCHER'})
            return
        if name in {'production_live','production_links','production_copy_previous','production_batch_save','production_employee_search'}:
            require_roles(user,{'ADMIN','DISPATCHER','ALL_FACT_DISPATCHER'})
            return
        if name=='production_crews':
            require_roles(user,{'ADMIN','DISPATCHER','ALL_FACT_DISPATCHER'})
            return
        if name in {'day_meeting_import','fact_day_workspace','work_claims','dispatcher_work_item_create'}:
            require_roles(user, ROLES if method in {'GET','HEAD'} else FACT_ROLES)
            return
        if codes and codes.issubset(DISPATCHER_ROLES) and method not in {'GET','HEAD'}:
            # Dispatchers enter their own direction through the validated daily workspace.
            raise PermissionDenied('Вносите факт своего направления через «Факт за день».')
        if name in {'legacy_resources', 'legacy_resolve'}:
            require_roles(user, {'ADMIN'})
            return
        is_plan = '_plan_' in name
        if is_plan:
            roles = READ_ROLES if name.endswith('_list') else PLAN_ROLES
        elif name in {'fact_list', 'labor_list', 'equipment_list', 'fuel_list'} or name.endswith('_fact_list'):
            roles = ROLES
        elif name in {'fact_day_workspace', 'fact_daily', 'fact_input'} and method in {'GET', 'HEAD'}:
            roles = ROLES
        else:
            roles = FACT_ROLES
        require_roles(user, roles)
        return
    if namespace == 'estimates':
        if 'PLANNER' in codes:
            raise PermissionDenied('Раздел смет недоступен планировщику.')
        require_roles(user, READ_ROLES if name in {'estimate_list', 'estimate_report_list', 'estimate_detail', 'catalog_list', 'estimate_export'} and method in {'GET', 'HEAD'} else PLAN_ROLES)
        return
    if namespace == 'rotation':
        require_roles(user, READ_ROLES if name in {'plan_list', 'plan_detail', 'plan_export'} and method in {'GET', 'HEAD'} else PLAN_ROLES)
        return
    if namespace == 'planning':
        if name in {'workspace_delete','global_delete','task_force_close'}:
            require_roles(user,{'ADMIN'});return
        if name.startswith('task_'):
            require_roles(user,ROLES)
            return
        if name=='workspace_add_resource' or name=='workspace_bulk_add' and match.kwargs.get('kind')!='works':
            require_roles(user,{'ADMIN','PLANNER','MANAGER'});return
        if name in {'preparation_gpr','preparation_smg'}:
            require_roles(user,READ_ROLES if method in {'GET','HEAD'} else {'ADMIN','PLANNER','MANAGER','SITE_CHIEF','TECH_HEAD','SBO_HEAD',RMM_SERVICE})
            return
        if name.startswith('preparation_') or name.startswith('work_resources_'):
            require_roles(user,READ_ROLES if method in {'GET','HEAD'} else {'ADMIN','PLANNER','MANAGER','SITE_CHIEF'})
            return
        if name.startswith('estimate_review_'):
            require_roles(user, {'ADMIN','PLANNER'} | ESTIMATOR_ROLES)
            return
        if name == 'daily_schedule_edit':
            require_roles(user, READ_ROLES if method in {'GET','HEAD'} else PLAN_ROLES | {'MANAGER','SITE_CHIEF','TECH_HEAD','SBO_HEAD',RMM_SERVICE})
            return
        if name=='version_submit':
            require_roles(user,{'ADMIN','PLANNER'});return
        action = match.kwargs.get('action') if name == 'global_action' else None
        if name == 'global_action':
            require_global_action(user, action)
        elif name == 'project_plan_detail' and method not in {'GET', 'HEAD'}:
            require_roles(user, PLAN_ROLES)
        elif name in {'version_approve', 'version_reject', 'version_complete'}:
            require_roles(user, APPROVAL_ROLES)
        elif name.endswith(('_list', '_detail', '_export', '_versions')) or name in {'plan_matrix','report_matrix'}:
            require_roles(user, READ_ROLES)
        else:
            require_roles(user, PLAN_ROLES)
        return
    if namespace in {'projects', 'works', 'resources'}:
        if namespace == 'projects' and name in {'section_purge', 'section_delete'}:
            require_roles(user, {'ADMIN'}); return
        if namespace=='resources' and (name in {'catalogue_purge','brigade_delete','equipment_type_delete'} or name=='bulk_delete' and match.kwargs.get('kind') in {'brigades','equipment'}):
            require_roles(user,{'ADMIN'});return
        if namespace == 'resources' and (
            name.startswith('equipment_')
            or name == 'catalogue_association_import' and match.kwargs.get('kind') == 'equipment'
        ):
            read = name.endswith(('_list', '_detail', '_export', '_template'))
            require_roles(user, EQUIPMENT_CATALOG_READ_ROLES if read else EQUIPMENT_CATALOG_EDIT_ROLES)
            return
        if namespace=='works' and (name in {'work_delete','work_item_delete','work_purge','complex_purge'} or name=='bulk_delete' and match.kwargs.get('kind')=='works'):
            require_roles(user,{'ADMIN'});return
        require_roles(user, READ_ROLES if name.endswith(('_list', '_detail')) or namespace == 'resources' and name.endswith('_export') else PLAN_ROLES)
        return
    raise PermissionDenied('Доступ к этому разделу не разрешён.')


def require_planning_object(user, object_id):
    codes = role_codes(user)
    if 'PLANNER' not in codes:
        return
    from apps.projects.models import ConstructionObject
    objects = ConstructionObject.objects if object_scope_is_unrestricted(user, codes) else user.assigned_objects
    if not user.company_id or not objects.filter(company_id=user.company_id, pk=object_id).exists():
        raise PermissionDenied('Объект не назначен планировщику. Обратитесь к администратору.')
