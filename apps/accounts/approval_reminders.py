"""Explicit reminders use the current route without reopening tasks or copying observers."""
from collections import defaultdict
from functools import partial
from urllib.parse import urljoin
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import EmailMultiAlternatives
from django.db import connections, transaction
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.urls import reverse

from apps.audit.models import AuditLog
from . import email_log, invitation_mail
from .approval_mail import schedule_smtp
from .approval_routes import can_change_route, current_instance
from .invitations import safe_mail_error
from .models import ApprovalRouteInstance

SALT = 'plan.approval.reminder'


def recipients(instance):
    for stage in instance.stages.all():
        if stage.status != 'PENDING':
            continue
        for row in stage.assignees.all():
            person = row.user
            if (row.is_active and row.status == 'PENDING' and person.company_id == instance.company_id
                    and person.is_active and not person.archived_at):
                yield row, stage.name


def form_context(document, instance, user):
    if instance.process not in ('GPR', 'SMG') or not can_change_route(user, instance):
        return {}
    if document.status != 'SUBMITTED' and not (instance.process == 'GPR' and document.status == 'REJECTED'):
        return {}
    if instance.round != document.approval_round:
        return {}
    return {'remind': list(recipients(instance)), 'rework': document.status == 'REJECTED',
            'ticket': signing.dumps([instance.pk, user.pk, document.status, uuid4().hex], salt=SALT)}


def plan_path(document, process):
    route = 'planning:daily_schedule_detail' if process == 'SMG' else (
        'planning:workspace_edit' if document.workspace_id else 'planning:global_detail')
    return reverse(route, args=[document.pk]) + '#approval-route'


def deliver(entry, message, instance_id, assignment_ids, status):
    try:
        instance = ApprovalRouteInstance.objects.get(pk=instance_id)
        current = {r.pk for r, _ in recipients(instance) if r.user_id == entry.intended_user_id
                   and r.user.email == entry.intended_email}
        if instance.status != 'ACTIVE' or not set(assignment_ids) <= current:
            raise ValidationError('Состав согласующих изменился.')
        if not document_model(instance).objects.filter(company_id=instance.company_id, pk=instance.document_id,
                approval_round=instance.round, status=status).exists():
            raise ValidationError('Состояние плана изменилось.')
        if message.send() != 1:
            raise RuntimeError('Почтовый сервер не принял письмо.')
        email_log.sent(entry)
    except Exception as exc:
        email_log.failed(entry, safe_mail_error(exc))


def worker(*args):
    try:
        deliver(*args)
    finally:
        connections.close_all()


def dispatch(*args):
    if not schedule_smtp(worker, *args):
        deliver(*args)


def document_model(instance):
    from apps.planning.models import DailySchedule, GlobalPlanVersion
    return DailySchedule if instance.process == 'SMG' else GlobalPlanVersion


@login_required
@require_POST
def remind(request):
    try:
        pk, actor, status, nonce = signing.loads(request.POST.get('ticket', ''), salt=SALT, max_age=3600)
    except signing.BadSignature:
        messages.error(request, 'Форма устарела. Откройте план заново.')
        return redirect('planning:task_list')
    if actor != request.user.pk:
        raise PermissionDenied
    instance = get_object_or_404(ApprovalRouteInstance, pk=pk, company=request.user.company,
                                 process__in=['GPR','SMG'])
    document = get_object_or_404(document_model(instance), pk=instance.document_id, company=request.user.company)
    try:
        count = queue(request, document, instance, status, nonce)
        messages.success(request, f'Писем поставлено в очередь — {count}. Статус отправки доступен в журнале писем.')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages))
    return redirect(plan_path(document, instance.process))


@transaction.atomic
def queue(request, document, instance, status, nonce):
    document = type(document).objects.select_for_update().get(pk=document.pk, company=request.user.company)
    ApprovalRouteInstance.objects.select_for_update().get(pk=instance.pk)
    current = current_instance(document, instance.process)
    if not current or current.pk != instance.pk or document.status != status:
        raise ValidationError('Раунд или статус изменился. Проверьте согласующих заново.')
    form = form_context(document, current, request.user)
    if not form:
        raise PermissionDenied
    audit = dict(user=request.user, entity_type='accounts.approvalrouteinstance', entity_id=str(current.pk))
    if AuditLog.objects.filter(**audit, new_value__reminder_id=nonce).exists():
        raise ValidationError('Это напоминание уже поставлено в очередь.')
    comment = request.POST.get('comment', '').strip()
    if len(comment) > 2000:
        raise ValidationError('Сократите комментарий до 2000 символов.')
    selected = set(request.POST.getlist('recipient'))
    options = {str(r.pk): (r, label) for r, label in form['remind'] if r.user.email}
    if not selected or not selected <= options.keys():
        raise ValidationError('Выберите получателей из списка ожидающих решения с электронной почтой.')
    grouped = defaultdict(list)
    for key, (row, label) in options.items():
        if key in selected:
            grouped[row.user].append((row.pk, label))
    cfg, error = invitation_mail.ready(request.user.company)
    if error:
        raise ValidationError(error)
    path = plan_path(document, current.process)
    link = urljoin(invitation_mail.portal_address(settings.PORTAL_PUBLIC_URL), path)
    for recipient, stages in grouped.items():
        conn = invitation_mail.connection(cfg, force_smtp=getattr(settings, 'APPROVAL_EMAIL_FORCE_SMTP', False))
        ctx = dict(sender=request.user, comment=comment, route=current, plan_url=link,
                   sections=', '.join(name for _, name in stages), rework=form['rework'],
                   staging=getattr(settings,'STAGING_MODE',False), obj=document.construction_object)
        prefix = 'План на доработке' if form['rework'] else 'Напоминание о согласовании'
        subject = ('[ТЕСТ] ' if ctx['staging'] else '') + prefix + ' · ' + ' '.join(current.document_label.split())
        message = EmailMultiAlternatives(subject, render_to_string('accounts/email/reminder.txt', ctx),
                invitation_mail.sender(cfg), [recipient.email], connection=conn)
        message.attach_alternative(render_to_string('accounts/email/reminder.html', ctx), 'text/html')
        backend = 'SMTP' if isinstance(conn, invitation_mail.SMTPBackend) else type(conn).__module__.rsplit('.',1)[-1][:12].upper()
        entry = email_log.create(message, request.user.company, 'APPROVAL', intended_user=recipient, backend=backend)
        transaction.on_commit(partial(dispatch, entry, message, current.pk, [pk for pk, _ in stages], status))
    AuditLog.objects.create(**audit, action='UPDATE', comment='Повторное письмо согласующим',
        new_value={'reminder_id':nonce, 'assignments':sorted(selected), 'comment':comment})
    return len(grouped)
