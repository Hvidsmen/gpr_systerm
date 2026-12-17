"""Approval email outbox and signed, login-free decision links."""
import logging
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import connections, transaction
from django.db.models import Q
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from . import email_log,email_templates,invitation_mail
from .invitations import safe_mail_error
from .models import ApprovalNotice, User

TOKEN_SALT='portal.approval.email.v1'
TOKEN_MAX_AGE=7*24*60*60


def admin_delivery_users(company):
    # Fallback used only by processes that do not yet have named recipients.
    return list(User.objects.filter(company=company,is_active=True,archived_at__isnull=True).filter(
        Q(role__code='ADMIN')|Q(is_superuser=True)).exclude(email='').order_by('pk'))


def delivery_users(notice):
    if notice.process not in {'GPR','SMG','RECRUITMENT','MOVEMENT'}:
        return admin_delivery_users(notice.company)
    user=notice.intended_user
    if not user or user.company_id!=notice.company_id or not user.is_active or user.archived_at or not user.email:
        return []
    return [user]


def observer_users(notice,action_recipients):
    action_ids={user.pk for user in action_recipients}
    return list(User.objects.filter(approval_observer_memberships__company_id=notice.company_id,
        company=notice.company,is_active=True,
        archived_at__isnull=True).exclude(email='').exclude(pk__in=action_ids).select_related('role').distinct().order_by('pk'))


_mailer = ThreadPoolExecutor(max_workers=2, thread_name_prefix='approval-mail')
_logger = logging.getLogger(__name__)


def _deliver(pk):
    try:
        send_notice(pk)
    except Exception:
        _logger.exception('Approval notice %s delivery failed', pk)
    finally:
        connections.close_all()


def schedule_smtp(worker, *args):
    """Run only after commit so the worker can see the complete approval."""
    smtp = settings.EMAIL_BACKEND == 'django.core.mail.backends.smtp.EmailBackend'
    if settings.APPROVAL_EMAIL_ASYNC_ENABLED and (smtp or getattr(settings, 'APPROVAL_EMAIL_FORCE_SMTP', False)):
        try:
            _mailer.submit(worker, *args)
            return True
        except RuntimeError:
            _logger.warning('Approval mail worker unavailable, sending inline')
    return False


def dispatch_notice(pk):
    if not schedule_smtp(_deliver, pk):
        send_notice(pk)


def queue_task(task,process,stage_code,intended_user):
    if not intended_user or task.status!='OPEN':return None
    notice,created=ApprovalNotice.objects.get_or_create(company=task.company,process=process,stage_code=stage_code,
        task_id=task.pk,intended_user=intended_user,defaults={'intended_email':intended_user.email})
    if not created and notice.invalidated_at:
        notice.invalidated_at = None
        notice.status = 'PENDING'
        notice.intended_email = intended_user.email
        notice.delivered_to = []
        notice.sent_at = None
        notice.error = ''
        notice.save(update_fields=['invalidated_at', 'status', 'intended_email', 'delivered_to', 'sent_at', 'error'])
        created = True
    # Before live approval SMTP was enabled, acceptance's dummy backend
    # reported success although nothing left the process.  Requeue each such
    # legacy notice once; successful SMTP delivery records its backend and is
    # never duplicated on later page opens.
    if not created and getattr(settings,'APPROVAL_EMAIL_FORCE_SMTP',False) and notice.status=='SENT' and notice.delivery_backend!='SMTP':
        created=bool(ApprovalNotice.objects.filter(pk=notice.pk,status='SENT').exclude(delivery_backend='SMTP').update(
            status='PENDING',delivered_to=[],sent_at=None,error=''))
    if created:transaction.on_commit(lambda pk=notice.pk:dispatch_notice(pk))
    return notice


def retry_failed(company):
    ids=list(ApprovalNotice.objects.filter(company=company,status='FAILED',invalidated_at__isnull=True).values_list('pk',flat=True)[:500])
    if not ids:return 0
    ApprovalNotice.objects.filter(pk__in=ids,status='FAILED').update(status='PENDING',error='')
    transaction.on_commit(lambda:[dispatch_notice(pk) for pk in ids])
    return len(ids)


def token(notice,recipient):
    return signing.dumps({'notice':notice.pk,'actor':recipient.pk,'task':notice.task_id,
        'process':notice.process,'stage':notice.stage_code,'intended':notice.intended_user_id},salt=TOKEN_SALT,compress=True)


def movement_rows(task,notice=None):
    """Return the same employee summary shown on a movement approval task."""
    prefix='personnel-movement-approval:'
    batch_prefix='personnel-movement-batch:'
    if not task.key.startswith((prefix,batch_prefix)):return []
    from apps.personnel.models import MovementReviewRequest
    from apps.personnel.departure_workflow import active_route_roles,movement_scope,route_for
    from .approval_assignments import authorized
    rows=MovementReviewRequest.objects.filter(company=task.company)
    if task.key.startswith(batch_prefix):
        rows=rows.filter(approval_batch=task.key.removeprefix(batch_prefix))
    else:
        pk=task.key.removeprefix(prefix)
        if not pk.isdecimal():return []
        rows=rows.filter(pk=int(pk))
    rows=rows.select_related('person__employee__position','construction_object','from_camp','to_camp').order_by('pk')
    result=[]
    for row in rows:
        employee=row.person.employee if row.person.employee_id else None
        position=(row.planning_position_name or row.position_name or
            (employee.display_position if employee else '') or 'Должность не указана')
        if row.kind=='DEPARTURE':
            reason='Увольнение' if row.departure_destination=='DISMISSAL' else 'Межвахтовый отдых'
        elif row.kind=='ARRIVAL':
            reason=row.get_employment_kind_display() if row.employment_kind else 'Заезд'
        else:reason='Перевод'
        can_decide=bool(notice and notice.stage_code in active_route_roles(row) and
            authorized(notice.intended_user,'MOVEMENT',notice.stage_code,notice.stage_code,
                selected_user_ids=route_for(row).get(notice.stage_code,{}).get('assignees') or None,**movement_scope(row)))
        result.append({'employee':row.person.display_name,'position':position,
            'pk':row.pk,'can_decide':can_decide,
            'kind':{'ARRIVAL':'Заезд','DEPARTURE':'Выезд','TRANSFER':'Перевод'}.get(row.kind,row.kind),
            'reason':reason,'route':row.route_label(),'date':row.movement_date,
            'decision':row.workflow_status_label()})
    return result


def context(notice,task,recipient,cfg):
    from apps.planning.review_mail import resubmission
    rework = resubmission(task) if notice.process == 'GPR' else None
    plan_link_only=notice.process in {'GPR','SMG'}
    signed=token(notice,recipient)
    # Approval links belong to the environment that actually produced the
    # message.  Company SMTP settings can be copied from production into the
    # isolated acceptance database and may therefore contain the production
    # portal URL; using it here would send a TEST decision to the live portal.
    portal_base=invitation_mail.portal_address(settings.PORTAL_PUBLIC_URL)
    action=urljoin(portal_base,reverse('accounts:approval_email_action',args=[signed]))
    portal=urljoin(portal_base,reverse('planning:task_detail',args=[task.pk]))
    if task.schedule_id:
        plan=urljoin(portal_base,reverse('planning:daily_schedule_detail',args=[task.schedule_id]))
    elif task.version_id:
        route='planning:workspace_edit' if task.version.workspace_id else 'planning:global_detail'
        plan=urljoin(portal_base,reverse(route,args=[task.version_id]))
    else:plan=portal
    process=dict(ApprovalNotice._meta.get_field('process').choices)[notice.process]
    from .approval_assignments import PROCESS_STAGES
    stage_label=PROCESS_STAGES.get(notice.process,('',{}))[1].get(notice.stage_code,(notice.stage_code,''))[0]
    details=[]
    if task.version_id:
        version=task.version
        snapshot=version.snapshot or {}
        resources=snapshot.get('resources',{})
        details=[('Документ',version.title or f'ГПР · версия {version.version_number}'),
            ('Период',f'{version.start_date:%d.%m.%Y} — {version.end_date:%d.%m.%Y}'),
            ('Раунд согласования',str(version.approval_round)),
            ('Работ',str(len(snapshot.get('works',[])))),
            ('Строк должностей',str(len(resources.get('labor',[])))),
            ('Строк техники',str(len(resources.get('equipment',[])))),
            ('Строк ГСМ',str(len(resources.get('fuel',[]))))]
        items=[row.get('name') or row.get('label') for row in snapshot.get('works',[])[:30]]
    elif task.schedule_id:
        schedule=task.schedule
        grouped={kind:schedule.entries.filter(kind=kind).count() for kind in ('work','labor','equipment','fuel')}
        details=[('Документ',schedule.name or 'СМГ'),('Период',schedule.month.strftime('%m.%Y')),
            ('Вариант',str(schedule.revision)),('Раунд согласования',str(schedule.approval_round)),
            ('Работ',str(grouped['work'])),('Должностей',str(grouped['labor'])),
            ('Техники',str(grouped['equipment'])),('ГСМ',str(grouped['fuel']))]
        items=list(schedule.entries.filter(kind='work').values_list('label',flat=True)[:30])
    elif notice.process=='RECRUITMENT':
        from apps.personnel.models import RecruitmentRequest
        from apps.personnel.recruitment_request_workflow import task_request_id
        request=RecruitmentRequest.objects.filter(company=task.company,pk=task_request_id(task)).select_related(
            'construction_object','camp').first()
        if request:
            details=[('Заявка',f'№{request.pk}'),('Объект',str(request.construction_object)),
                ('Местонахождение',str(request.camp or 'не указано')),('Должность',request.position),
                ('Требуется',str(request.quantity)),('Нужны к',request.required_on.strftime('%d.%m.%Y'))]
        items=[]
    else:items=[]
    movement=movement_rows(task,notice)
    portal_review_only=notice.process=='MOVEMENT' and notice.stage_code=='PEREVAKHTA_SPECIALIST'
    for row in movement:
        row['approve_url']=action+'?decision=approve&selected='+str(row['pk'])
        row['reject_url']=action+'?decision=reject&selected='+str(row['pk'])
    return {'rework':rework,'notice':notice,'task':task,'recipient':recipient,'process_label':process,'stage_label':stage_label,
        'details':details,'items':items,'movement_rows':movement,
        'action_url':action,
        'approve_url':action+'?decision=approve','reject_url':action+'?decision=reject',
        'portal_url':portal,'plan_url':plan,'plan_link_only':plan_link_only,'portal_review_only':portal_review_only,
        'test_mode':getattr(settings,'STAGING_MODE',False),'admin_delivery':notice.process not in {'GPR','SMG','RECRUITMENT','MOVEMENT'}}


def send_notice(pk):
    from apps.planning.models import WorkTask
    try:
        notice=ApprovalNotice.objects.select_related('company','intended_user__role').get(pk=pk)
        if notice.status!='PENDING' or notice.invalidated_at:return
        if not notice.intended_user_id:
            ApprovalNotice.objects.filter(pk=pk,status='PENDING').update(status='FAILED',error='Назначенный согласующий удалён.');return
        task=WorkTask.objects.select_related('construction_object','created_by').filter(pk=notice.task_id,company=notice.company).first()
        if not task or task.status!='OPEN':
            ApprovalNotice.objects.filter(pk=pk,status='PENDING').update(status='FAILED',error='Согласование уже не активно.');return
        recipients=delivery_users(notice)
        if not recipients:
            ApprovalNotice.objects.filter(pk=pk,status='PENDING').update(
                status='FAILED',error='У назначенного согласующего не указан email или его учётная запись неактивна.'
                if notice.process in {'GPR','SMG','RECRUITMENT','MOVEMENT'} else 'У активных администраторов компании не указан email.');return
        cfg,error=invitation_mail.ready(notice.company)
        if error:
            ApprovalNotice.objects.filter(pk=pk,status='PENDING').update(status='FAILED',error=error);return
        force_smtp=getattr(settings,'APPROVAL_EMAIL_FORCE_SMTP',False)
        conn=invitation_mail.connection(cfg,force_smtp=force_smtp);conn.open()
        delivery_backend='SMTP' if isinstance(conn,invitation_mail.SMTPBackend) else type(conn).__module__.rsplit('.',1)[-1][:12].upper()
        delivered=[]
        try:
            for recipient in recipients:
                ctx=context(notice,task,recipient,cfg)
                template_code='MOVEMENT_APPROVAL' if ctx['portal_review_only'] else 'APPROVAL'
                template=email_templates.definition(template_code)
                subject=email_templates.subject(template_code,
                    title=task.title,staging=getattr(settings,'STAGING_MODE',False))
                message=EmailMultiAlternatives(subject,render_to_string(template['text_template'],ctx),
                    invitation_mail.sender(cfg),[recipient.email],connection=conn)
                message.attach_alternative(render_to_string(template['html_template'],ctx),'text/html')
                entry=email_log.create(message,notice.company,'APPROVAL',intended_user=notice.intended_user,
                    intended_email=notice.intended_email,backend=delivery_backend)
                try:
                    if message.send()!=1:raise RuntimeError('Почтовый сервер не принял письмо.')
                except Exception as exc:
                    email_log.failed(entry,safe_mail_error(exc));raise
                email_log.sent(entry)
                delivered.append(recipient.email)
            observer_errors=[]
            for observer in observer_users(notice,recipients):
                try:
                    ctx=context(notice,task,observer,cfg)
                    template=email_templates.definition('OBSERVER')
                    subject=email_templates.subject('OBSERVER',title=task.title,
                        staging=getattr(settings,'STAGING_MODE',False))
                    message=EmailMultiAlternatives(subject,render_to_string(template['text_template'],ctx),
                        invitation_mail.sender(cfg),[observer.email],connection=conn)
                    message.attach_alternative(render_to_string(template['html_template'],ctx),'text/html')
                    entry=email_log.create(message,notice.company,'OBSERVER',intended_user=observer,
                        backend=delivery_backend)
                    try:
                        if message.send()!=1:raise RuntimeError('Почтовый сервер не принял информационное письмо.')
                    except Exception as exc:
                        email_log.failed(entry,safe_mail_error(exc));raise
                    email_log.sent(entry)
                    delivered.append(observer.email)
                except Exception as exc:observer_errors.append(f'{observer.email}: {safe_mail_error(exc)}')
        finally:
            try:conn.close()
            except Exception:pass
        ApprovalNotice.objects.filter(pk=pk,status='PENDING').update(status='SENT',delivered_to=delivered,
            delivery_backend=delivery_backend,sent_at=timezone.now(),error='; '.join(observer_errors))
    except Exception as exc:
        ApprovalNotice.objects.filter(pk=pk).update(status='FAILED',
            delivery_backend='SMTP' if getattr(settings,'APPROVAL_EMAIL_FORCE_SMTP',False) else '',error=safe_mail_error(exc))


def load_token(value):
    return signing.loads(value,salt=TOKEN_SALT,max_age=TOKEN_MAX_AGE)
