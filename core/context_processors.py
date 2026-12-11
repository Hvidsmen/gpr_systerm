from core.permissions import (role_code, role_codes, DISPATCHER_ROLES, RECRUITMENT_ROLES,
    RECRUITMENT_REQUESTER, RMM_SERVICE, ESTIMATOR_ROLES, ESTIMATOR_HEAD)


def staging_portal(request):
    from django.conf import settings
    user = request.user
    url = getattr(settings, 'STAGING_PORTAL_URL', '')
    if (not url or getattr(settings, 'STAGING_MODE', False) or
            getattr(settings, 'TRAINING_MODE', False) or getattr(request, 'acting_admin', None) or
            not user.is_authenticated or not user.is_active or not user.company_id or
            user.archived_at is not None or 'ADMIN' not in role_codes(user)):
        return {}
    return {'staging_portal_url': url}


def planning_tasks(request):
    user=request.user
    if not user.is_authenticated or not user.company_id:return {}
    role=role_code(user);codes=role_codes(user);restricted=DISPATCHER_ROLES | {'COMMANDANT',RECRUITMENT_REQUESTER} | RECRUITMENT_ROLES
    result={'catalogue_menu_hidden':bool(codes) and codes.issubset(restricted),
        'full_view_read_only':codes == {'CEO'}}
    from .permissions import ROLES, CATALOG_MANAGER_ROLES
    if not codes.isdisjoint(CATALOG_MANAGER_ROLES | {'ADMIN','PLANNER','MANAGER','CEO'}):
        from apps.resources.catalogue_review_views import queue_for
        result['catalogue_review_access'] = True
        result['catalogue_review_count'] = queue_for(user).filter(status='PENDING').count()
    if not codes.isdisjoint(CATALOG_MANAGER_ROLES):
        from apps.planning.task_services import visible,filter_scope
        result.update(task_inbox_access=True,task_inbox_count=filter_scope(visible(user),user,'all' if role_code(user) in {'ADMIN','CEO'} else 'incoming').filter(status__in=['OPEN','IN_REVIEW']).count())
    if not codes.isdisjoint((ROLES - CATALOG_MANAGER_ROLES - RECRUITMENT_ROLES) | {RMM_SERVICE}):
        from apps.planning.task_services import generate_daily,visible,filter_scope
        generate_daily(user)
        result.update(task_inbox_access=True,task_inbox_count=filter_scope(visible(user),user,'all' if role_code(user) in {'ADMIN','CEO'} else 'incoming').filter(status__in=['OPEN','IN_REVIEW']).count())
    if not codes.isdisjoint({'ADMIN','PLANNER','CEO'} | ESTIMATOR_ROLES):
        from apps.planning.models import EstimateReviewTask
        reviews=EstimateReviewTask.objects.filter(company_id=user.company_id,status='OPEN')
        if ESTIMATOR_HEAD not in codes and codes.isdisjoint({'ADMIN','PLANNER','CEO'}):reviews=reviews.filter(assigned_to=user)
        result.update(estimate_review_access=True,estimate_reviews_due=reviews.count())
    return result
