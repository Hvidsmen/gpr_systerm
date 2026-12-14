"""Role queue for issuing passes to talent pool candidates."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import models, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from apps.planning.models import WorkTask
from apps.planning.task_services import ensure, state
from core.permissions import role_codes
from .models import TalentPoolCandidate, TalentPoolDocument, TalentPoolStageEvent


def sync_pass_task(row):
    key = f'personnel-pass:{row.pk}'
    if (row.stage == 'PASS_PROCESSING' and row.is_active and not row.archived_at
            and row.pass_documents_sent and row.pass_documents_sent_on and not row.pass_ready):
        task = ensure(row.company, key, kind='PASS', pass_candidate=row,
                      target_role='SECURITY_HEAD', title=f'Оформить пропуск · карточка №{row.pk}')
        state(task, 'OPEN')
        return
    task = WorkTask.objects.filter(company_id=row.company_id, key=key, kind='PASS',
                                   pass_candidate=row).first()
    if task and row.pass_ready and row.pass_ready_on:
        state(task, 'DONE', row.pass_ready_by, f'Выдан {row.pass_ready_on:%d.%m.%Y}')
    elif task and task.status in ('OPEN', 'DONE'):
        state(task, 'SUPERSEDED')


class PassForm(forms.Form):
    pass_ready = forms.BooleanField(label='Пропуск выдан')
    pass_ready_on = forms.DateField(label='Дата выдачи пропуска',
                                    widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))

    def __init__(self, row, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.sent = row.pass_documents_sent_on
        self.fields['pass_ready_on'].widget.attrs.update(
            min=self.sent.isoformat(), max=timezone.localdate().isoformat(), **{'class': 'form-control'})

    def clean_pass_ready_on(self):
        day = self.cleaned_data['pass_ready_on']
        if day < self.sent or day > timezone.localdate():
            raise forms.ValidationError('Дата выдачи должна быть между отправкой документов и сегодняшним днём.')
        return day


def tasks(user):
    if role_codes(user).isdisjoint({'ADMIN', 'SECURITY_HEAD'}):
        raise PermissionDenied
    return WorkTask.objects.filter(
        company=user.company, kind='PASS', pass_candidate__company=user.company,
        pass_candidate__archived_at__isnull=True,
    ).filter(
        models.Q(status='DONE', pass_candidate__pass_ready=True) |
        models.Q(status='OPEN', pass_candidate__stage='PASS_PROCESSING', pass_candidate__is_active=True,
                 pass_candidate__pass_documents_sent=True, pass_candidate__pass_documents_sent_on__isnull=False,
                 pass_candidate__pass_ready=False)
    )


@login_required
@never_cache
@require_GET
def queue(request):
    done = request.GET.get('status') == 'done'
    rows = tasks(request.user).filter(status='DONE' if done else 'OPEN').select_related(
        'pass_candidate__position', 'pass_candidate__construction_object', 'pass_candidate__pass_ready_by'
    ).order_by('-updated_at' if done else 'pass_candidate__pass_documents_sent_on', 'pk')
    page = Paginator(rows, 50).get_page(request.GET.get('page'))
    return render(request, 'personnel/pass_tasks.html', {'page': page, 'done': done})


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def detail(request, pk):
    available = tasks(request.user)
    task = get_object_or_404(available, pk=pk)
    if request.method == 'POST':
        # Lock in the same order as card edits, then recheck eligibility.
        row = get_object_or_404(TalentPoolCandidate.objects.select_for_update(),
                                company=request.user.company, pk=task.pass_candidate_id)
        task = get_object_or_404(available, pk=pk, pass_candidate=row)
        if task.status == 'DONE':
            return redirect('personnel:pass_task', pk=pk)
    else:
        row = task.pass_candidate
    form = None
    if task.status == 'OPEN':
        form = PassForm(row, request.POST if request.method == 'POST' else None)
        if form.is_valid():
            day = form.cleaned_data['pass_ready_on']
            row.pass_ready = True
            row.pass_ready_on = day
            row.pass_ready_by = request.user
            row.pass_confirmed_at = timezone.now()
            row.source_data = {**(row.source_data or {}), 'pass_received': day.isoformat()}
            row.save(update_fields=['pass_ready', 'pass_ready_on', 'pass_ready_by',
                                    'pass_confirmed_at', 'source_data', 'updated_at'])
            TalentPoolStageEvent.objects.create(
                company=row.company, candidate=row, actor=request.user, from_stage=row.stage,
                to_stage=row.stage, note=f'Подтверждена выдача пропуска за {day:%d.%m.%Y}.')
            messages.success(request, 'Выдача пропуска подтверждена. Карточка обновлена.')
            return redirect('personnel:pass_task', pk=pk)
    documents = list(row.documents.filter(company=request.user.company))
    return render(request, 'personnel/pass_task.html', {
        'task': task, 'row': row, 'form': form, 'pass_view': True,
        **{kind.lower() + '_documents': [doc for doc in documents if doc.kind == kind]
           for kind in ('BASE', 'MANAGER', 'SECURITY')},
    })


@login_required
@require_GET
def document(request, pk, doc_id):
    from .recruitment_views import document_response
    task = get_object_or_404(tasks(request.user), pk=pk)
    doc = get_object_or_404(TalentPoolDocument, company=request.user.company,
                            candidate_id=task.pass_candidate_id, pk=doc_id)
    return document_response(doc)
