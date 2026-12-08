from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render

from core.permissions import require_roles
from .invitation_models import SentEmail


@login_required
def sent_emails(request):
    require_roles(request.user,{'ADMIN'})
    rows=SentEmail.objects.filter(company=request.user.company).select_related('intended_user')
    query=request.GET.get('q','').strip()
    category=request.GET.get('category','').strip()
    status=request.GET.get('status','').strip()
    if query:
        rows=rows.filter(
            Q(recipient_emails__icontains=query)|Q(intended_name__icontains=query)|
            Q(intended_email__icontains=query)|Q(subject__icontains=query)|Q(text_body__icontains=query)|
            Q(message_id__icontains=query))
    if category in dict(SentEmail.CATEGORIES):rows=rows.filter(category=category)
    else:category=''
    if status in dict(SentEmail.STATUSES):rows=rows.filter(status=status)
    else:status=''
    page=Paginator(rows,50).get_page(request.GET.get('page'))
    return render(request,'accounts/sent_emails.html',{
        'page':page,'q':query,'selected_category':category,'selected_status':status,
        'categories':SentEmail.CATEGORIES,'statuses':SentEmail.STATUSES,
    })
