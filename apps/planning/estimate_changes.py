"""Coalesce GPR edits without doing SMTP or diff work in the autosave request."""
from datetime import timedelta
import hashlib
import json
import logging
import threading
from urllib.parse import urljoin

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import connections, transaction
from django.db.models import F
from django.template.defaultfilters import linebreaksbr
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from apps.accounts import email_log, invitation_mail
from apps.accounts.invitations import safe_mail_error
from apps.works.models import ProjectWorkItem
from .estimate_snapshot import snapshot_v1
from .models import EstimateChangeState, WorkTask, WorkTaskEvent
from .task_services import ACTIVE

logger = logging.getLogger(__name__)
INTERVAL = 30


def changes(before, after):
    groups = {'Добавлены': [], 'Удалены': [], 'Изменены': []}
    for key in sorted(before.keys() | after.keys(), key=int):
        old, new = before.get(key, {}), after.get(key, {})
        if old == new:
            continue
        group = 'Добавлены' if not old else 'Удалены' if not new else 'Изменены'
        name = (new or old)['name']
        if old and new and old['name'] != name:
            name = old['name'] + ' → ' + name
        lines = [f'• {name} (№{key})']
        left, right = old.get('months', {}), new.get('months', {})
        for month in sorted(left.keys() | right.keys()):
            a, b = left.get(month, {}), right.get(month, {})
            if a == b:
                continue
            details = []
            if a.get('volume') != b.get('volume'):
                details.append(a.get('volume', '—') + ' → ' + b.get('volume', '—'))
            x, y = a.get('items', {}), b.get('items', {})
            for item in sorted(x.keys() | y.keys()):
                if x.get(item) != y.get(item):
                    details.append(x.get(item, '—') + ' → ' + y.get(item, '—'))
            if a and b:
                if a['selected'] != b['selected']:
                    details.append('изменён состав комплекса')
                if a['profile'] != b['profile'] or a['daily'] != b['daily']:
                    details.append('изменено распределение по дням')
            lines.append(f"    {month[5:]}.{month[:4]} · " + ', '.join(details))
        groups[group].append('\n'.join(lines))
    return '\n\n'.join(f'{label} ({len(rows)})\n' + '\n'.join(rows)
                         for label, rows in groups.items() if rows)


def active_tasks():
    return WorkTask.objects.filter(
        kind='ESTIMATE', status__in=ACTIVE, estimate__status='OPEN', version__isnull=False,
        estimate__version_id=F('version_id'), estimate__company_id=F('company_id'),
        version__company_id=F('company_id'), assigned_to_id=F('estimate__assigned_to_id'),
        assigned_to__company_id=F('company_id'), assigned_to__is_active=True,
        assigned_to__archived_at__isnull=True,
    ).exclude(version__status__in=['ARCHIVED', 'COMPLETED'])


def send(task, text):
    user = task.assigned_to
    if not user.email:
        return 'У сметчика не указан адрес электронной почты.'
    cfg, error = invitation_mail.ready(task.company)
    if error:
        return error
    url = urljoin(invitation_mail.portal_address(settings.PORTAL_PUBLIC_URL),
                  reverse('planning:estimate_review_detail', args=[task.estimate_id]))
    prefix = '[ТЕСТ] ' if getattr(settings, 'STAGING_MODE', False) else ''
    subject = f'{prefix}Изменения ГПР v{task.version.version_number} · задание №{task.pk} · {task.version.construction_object.name}'
    subject = ' '.join(subject.split())[:255]
    intro = 'Проверьте добавленные и изменённые работы. Удалённые работы больше не требуют проверки.'
    conn = invitation_mail.connection(cfg, force_smtp=getattr(settings, 'APPROVAL_EMAIL_FORCE_SMTP', False))
    message = EmailMultiAlternatives(subject, f'{subject}\n\n{intro}\n\n{text}\n\nОткрыть проверку сметчика {url}',
                                     invitation_mail.sender(cfg), [user.email], connection=conn)
    message.attach_alternative(format_html(
        '<h2>{}</h2><p>{}</p><div style="white-space:pre-wrap">{}</div><p><a href="{}">Открыть проверку сметчика</a></p>',
        subject, intro, linebreaksbr(text, autoescape=True), url), 'text/html')
    backend = 'SMTP' if isinstance(conn, invitation_mail.SMTPBackend) else type(conn).__module__.split('.')[-1].upper()
    entry = email_log.create(message, task.company, 'TASK', intended_user=user, backend=backend)
    try:
        if message.send() != 1:
            raise RuntimeError('Письмо не принято.')
    except Exception as exc:
        error = safe_mail_error(exc)
        email_log.failed(entry, error)
        return error
    email_log.sent(entry)
    return ''


def check(task_id, now):
    task = active_tasks().select_related('version__workspace', 'version__construction_object',
                                         'assigned_to', 'company').defer('version__snapshot').filter(pk=task_id).first()
    if not task:
        return
    current = snapshot_v1(task.version, ProjectWorkItem)
    state, created = EstimateChangeState.objects.get_or_create(task=task, defaults={'baseline': current})
    if created:
        return
    # Compare-and-swap also protects against overlapping workers during deployments.
    pending = EstimateChangeState.objects.filter(pk=task_id, candidate=state.candidate, due=state.due)
    if current == state.baseline:
        if state.candidate:
            pending.update(candidate='', due=None, error='')
        return
    digest = hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest()
    if state.candidate != digest:
        pending.update(candidate=digest, due=now + timedelta(seconds=INTERVAL), error='')
        return
    if state.due and state.due > now:
        return
    text = changes(state.baseline, current)
    lease = now + timedelta(minutes=5)
    with transaction.atomic():
        if not pending.update(due=lease):
            return
        if not active_tasks().filter(pk=task_id, assigned_to=task.assigned_to, assigned_to__email=task.assigned_to.email).exists():
            return
        if not state.error:
            WorkTaskEvent.objects.create(company_id=task.company_id, task=task, actor_name='Система',
                                         action='Изменения работ ГПР', text=text)
    claimed = EstimateChangeState.objects.filter(pk=task_id, candidate=digest, due=lease)
    try:
        error = send(task, text)
    except Exception as exc:
        logger.exception('Ошибка отправки изменений ГПР по заданию %s', task_id)
        error = safe_mail_error(exc)
    if error:
        claimed.update(error=error)
    else:
        claimed.update(baseline=current, candidate='', due=None, error='')


def run(stop):
    while not stop.wait(INTERVAL):
        try:
            for pk in list(active_tasks().values_list('pk', flat=True)):
                if stop.is_set():
                    return
                try:
                    check(pk, timezone.now())
                except Exception:
                    logger.exception('Ошибка сравнения работ ГПР по заданию %s', pk)
        except Exception:
            logger.exception('Ошибка получения заданий сметчиков')
        finally:
            connections.close_all()


def start_worker(stop):
    worker = threading.Thread(target=run, args=(stop,), name='estimate-changes', daemon=True)
    worker.start()
    return worker
