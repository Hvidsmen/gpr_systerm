"""Email outbox for newly created planning tasks."""
import logging
from urllib.parse import urljoin

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import EmailMultiAlternatives
from django.db import connections, transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from apps.accounts import email_templates,invitation_mail
from apps.accounts import email_log
from apps.accounts.invitations import safe_mail_error
from .models import TaskEmailNotice


def notice_for_task(task, *, lock=False):
    """Return the current mail notice without reviving an obsolete approver."""
    if task.kind == 'APPROVAL':
        if not task.assigned_to_id:
            return None
        from apps.accounts.models import ApprovalNotice
        query = ApprovalNotice.objects.filter(
            company=task.company, task_id=task.pk, intended_user_id=task.assigned_to_id)
        if lock:
            query = query.select_for_update()
        return query.order_by('-created_at', '-pk').first()
    query = TaskEmailNotice.objects.filter(company=task.company, task=task)
    if lock:
        query = query.select_for_update()
    return query.first()


def can_resend(user, task):
    from core.permissions import role_code,role_codes,ESTIMATOR_HEAD
    estimate_head=ESTIMATOR_HEAD in role_codes(user) and task.kind=='ESTIMATE'
    allowed = user.company_id == task.company_id and (
        user.is_superuser or role_code(user) == 'ADMIN' or task.created_by_id == user.pk or estimate_head)
    return bool(allowed and task.status == 'OPEN' and (
        task.kind != 'APPROVAL' or notice_for_task(task)))


@transaction.atomic
def resend(user, task):
    """Queue the active task's current notice again and keep an audit event."""
    from core.permissions import role_code,role_codes,ESTIMATOR_HEAD
    from .models import WorkTask
    task = WorkTask.objects.select_for_update().select_related('assigned_to').get(
        pk=task.pk, company=user.company)
    estimate_head=ESTIMATOR_HEAD in role_codes(user) and task.kind=='ESTIMATE'
    if not (user.is_superuser or role_code(user) == 'ADMIN' or task.created_by_id == user.pk or estimate_head):
        raise PermissionDenied('Повторно отправить письмо может автор задания, администратор или руководитель сметчиков.')
    if task.status != 'OPEN':
        raise ValidationError('Повторная отправка доступна только для активного задания.')
    notice = notice_for_task(task, lock=True)
    if task.kind == 'APPROVAL':
        if notice is None:
            raise ValidationError('Для текущего согласующего письмо не найдено.')
        notice.intended_email = notice.intended_user.email if notice.intended_user_id else ''
        from apps.accounts.approval_mail import dispatch_notice as sender
    else:
        if notice is None:
            notice = TaskEmailNotice(company=task.company, task=task)
        notice.intended_user = task.assigned_to
        notice.intended_email = task.assigned_to.email if task.assigned_to_id else ''
        notice.intended_role = task.role_label if task.target_role else ''
        sender = send_notice
    if notice.status == 'PENDING' and notice.pk:
        raise ValidationError('Письмо уже ожидает отправки.')
    notice.status = 'PENDING'
    notice.delivered_to = []
    notice.delivery_backend = ''
    notice.error = ''
    notice.sent_at = None
    notice.save()
    from .task_services import event
    event(task, user, 'Запрошена повторная отправка письма')
    transaction.on_commit(lambda pk=notice.pk: sender(pk))
    return notice


def _deliver_assignment(pk, revision):
    try:
        send_notice(pk, revision)
    except Exception:
        logging.getLogger(__name__).exception('Task notice %s delivery failed', pk)
    finally:
        connections.close_all()


def _dispatch_assignment(pk, revision):
    from apps.accounts.approval_mail import schedule_smtp
    if not schedule_smtp(_deliver_assignment, pk, revision):
        send_notice(pk, revision)


def queue_task(task, *, repeat=False):
    """Queue an informational email, optionally repeating an existing notice."""
    if task.kind=='APPROVAL' or task.status!='OPEN':return None
    notice,created=TaskEmailNotice.objects.get_or_create(
        company=task.company,task=task,
        defaults={
            'intended_user':task.assigned_to,
            'intended_email':task.assigned_to.email if task.assigned_to_id else '',
            'intended_role':task.role_label if task.target_role else '',
        },
    )
    should_send=created
    assignment = task.kind in {'RESOURCES', 'ESTIMATE'} and task.assigned_to_id is not None
    if repeat:
        if assignment and notice.status == 'PENDING' and not created:
            if notice.intended_user_id == task.assigned_to_id:
                return notice
            should_send = True
        notice.intended_user=task.assigned_to
        notice.intended_email=task.assigned_to.email if task.assigned_to_id else ''
        notice.intended_role=task.role_label if task.target_role else ''
        if notice.status!='PENDING':
            notice.status='PENDING';notice.delivered_to=[];notice.delivery_backend=''
            notice.error='';notice.sent_at=None;should_send=True
        notice.save()
    if should_send:
        if assignment:
            transaction.on_commit(lambda pk=notice.pk, rev=notice.updated_at: _dispatch_assignment(pk, rev))
        else:
            transaction.on_commit(lambda pk=notice.pk:send_notice(pk))
    return notice


def retry_failed(company):
    ids=list(TaskEmailNotice.objects.filter(company=company,status='FAILED').values_list('pk',flat=True)[:500])
    if not ids:return 0
    TaskEmailNotice.objects.filter(pk__in=ids,status='FAILED').update(status='PENDING',error='')
    transaction.on_commit(lambda:[send_notice(pk) for pk in ids])
    return len(ids)


def context(notice,task,recipient):
    portal_base=invitation_mail.portal_address(settings.PORTAL_PUBLIC_URL)
    intended=notice.intended_user
    return {
        'notice':notice,'task':task,'recipient':recipient,
        'intended_name':intended.full_name if intended else notice.intended_role or 'Исполнитель не назначен',
        'intended_role':intended.position or intended.role.name if intended and intended.role_id else notice.intended_role,
        'portal_url':urljoin(portal_base,reverse('planning:task_detail',args=[task.pk])),
        'test_mode':getattr(settings,'STAGING_MODE',False),
    }


def delivery_users(notice,task):
    """Deliver a planning task to its person, or to every active holder of its role."""
    from apps.accounts.models import User
    if task.assigned_to_id:
        user=notice.intended_user
        return [user] if user and user.company_id==notice.company_id and user.is_active and not user.archived_at and user.email else []
    if not task.target_role:return []
    from core.permissions import role_codes
    users=User.objects.filter(company=notice.company,is_active=True,archived_at__isnull=True).exclude(email='').select_related(
        'role','access_group__role').prefetch_related('access_groups__role').order_by('pk')
    return [user for user in users if task.target_role in role_codes(user)]


def send_notice(pk, revision=None):
    # Reassignment can replace a pending notice while a worker is still running.
    pending = TaskEmailNotice.objects.filter(pk=pk, status='PENDING')
    if revision is not None:
        pending = pending.filter(updated_at=revision)
    try:
        notice=pending.select_related('company','task__assigned_to__role',
            'task__created_by','task__construction_object','intended_user__role').first()
        if notice is None:return
        task=notice.task
        if task.status!='OPEN':
            pending.update(
                status='FAILED',error='Задание уже не активно.');return
        recipients=delivery_users(notice,task)
        if not recipients:
            pending.update(
                status='FAILED',error='У назначенного исполнителя не указан email или его учётная запись неактивна.'
                if task.assigned_to_id else f'Для роли «{task.role_label}» не найдены активные пользователи с email.');return
        cfg,error=invitation_mail.ready(notice.company)
        if error:
            pending.update(status='FAILED',error=error);return
        force_smtp=getattr(settings,'APPROVAL_EMAIL_FORCE_SMTP',False)
        conn=invitation_mail.connection(cfg,force_smtp=force_smtp);conn.open()
        backend='SMTP' if isinstance(conn,invitation_mail.SMTPBackend) else type(conn).__module__.rsplit('.',1)[-1][:12].upper()
        delivered=[]
        try:
            for recipient in recipients:
                ctx=context(notice,task,recipient)
                template=email_templates.definition('TASK')
                message=EmailMultiAlternatives(email_templates.subject('TASK',title=task.title,
                    staging=getattr(settings,'STAGING_MODE',False)),
                    render_to_string(template['text_template'],ctx),invitation_mail.sender(cfg),
                    [recipient.email],connection=conn)
                message.attach_alternative(render_to_string(template['html_template'],ctx),'text/html')
                entry=email_log.create(message,notice.company,'TASK',intended_user=notice.intended_user,
                    intended_name=ctx['intended_name'],intended_email=notice.intended_email,backend=backend)
                try:
                    if message.send()!=1:raise RuntimeError('Почтовый сервер не принял письмо.')
                except Exception as exc:
                    email_log.failed(entry,safe_mail_error(exc));raise
                email_log.sent(entry)
                delivered.append(recipient.email)
        finally:
            try:conn.close()
            except Exception:pass
        pending.update(status='SENT',
            delivered_to=delivered,delivery_backend=backend,sent_at=timezone.now(),error='')
    except Exception as exc:
        pending.update(status='FAILED',
            delivery_backend='SMTP' if getattr(settings,'APPROVAL_EMAIL_FORCE_SMTP',False) else '',
            error=safe_mail_error(exc))
