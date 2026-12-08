"""Persistent audit trail for emails submitted by the portal."""
from email.utils import make_msgid, parseaddr

from django.utils import timezone

from .invitation_models import SentEmail


def _html_body(message):
    for alternative in getattr(message,'alternatives',[]):
        content=getattr(alternative,'content',alternative[0] if alternative else '')
        mimetype=getattr(alternative,'mimetype',alternative[1] if len(alternative)>1 else '')
        if mimetype=='text/html':return content
    return ''


def _message_id(message, category):
    headers = message.extra_headers or {}
    value = next((value for name, value in headers.items() if name.casefold() == 'message-id'), '')
    if not value:
        sender = parseaddr(message.from_email or '')[1]
        domain = sender.rsplit('@', 1)[-1] if '@' in sender else None
        value = make_msgid(idstring='portal-' + category.casefold(), domain=domain)
        message.extra_headers = {**headers, 'Message-ID': value}
    return str(value)[:255]


def create(message,company,category,*,intended_user=None,intended_name='',intended_email='',backend=''):
    """Save the exact envelope and content before attempting delivery."""
    return SentEmail.objects.create(
        company=company,
        category=category,
        intended_user=intended_user,
        intended_name=(intended_name or (intended_user.full_name if intended_user else ''))[:350],
        intended_email=(intended_email or (intended_user.email if intended_user else ''))[:254],
        recipients=list(message.to or []),
        recipient_emails=', '.join(message.to or []),
        sender_email=(parseaddr(message.from_email or '')[1] or message.from_email or '')[:254],
        subject=(message.subject or '')[:255],
        text_body=message.body or '',
        html_body=_html_body(message),
        delivery_backend=backend[:50],
        message_id=_message_id(message,category),
    )


def sent(entry):
    SentEmail.objects.filter(pk=entry.pk,status='PENDING').update(status='SENT',sent_at=timezone.now(),error='')


def failed(entry,error,*,unknown=False):
    SentEmail.objects.filter(pk=entry.pk,status='PENDING').update(
        status='UNKNOWN' if unknown else 'FAILED',error=str(error)[:2000])
