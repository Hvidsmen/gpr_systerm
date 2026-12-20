from django.contrib.auth.decorators import login_required


@login_required
def dashboard_view(request):
    from core.permissions import role_code
    if role_code(request.user) in {'RECRUITER','RECRUITMENT_HEAD'}:
        from django.shortcuts import redirect
        return redirect('personnel:recruitment_list')
    from .revenue_views import RevenueDashboard
    return RevenueDashboard.as_view()(request)
