from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.template.loader import get_template

from core.permissions import require_roles
from .email_templates import TEMPLATES


@login_required
def email_templates(request):
    require_roles(request.user,{'ADMIN'})
    rows=[]
    for definition in TEMPLATES:
        row=dict(definition)
        row['text_source']=get_template(row['text_template']).template.source.strip()
        row['html_source']=get_template(row['html_template']).template.source.strip()
        rows.append(row)
    return render(request,'accounts/email_templates.html',{'email_templates':rows})
