"""Company-scoped invitation outbox; never stores Windows passwords."""
import uuid
from django.db import models
from django.conf import settings
from core.models import BaseTimestampedModel

class CompanyMailSettings(BaseTimestampedModel):
    company=models.OneToOneField('accounts.Company',on_delete=models.CASCADE,related_name='mail_settings')
    host=models.CharField('SMTP-сервер',max_length=255,blank=True)
    port=models.PositiveIntegerField('Порт',default=587)
    security=models.CharField('Защита соединения',max_length=8,choices=[('STARTTLS','STARTTLS'),('SSL','SSL/TLS'),('NONE','Без шифрования')],default='STARTTLS')
    username=models.CharField('Логин почтового ящика',max_length=254,blank=True)
    password_encrypted=models.TextField(blank=True,editable=False)
    from_email=models.EmailField('Адрес отправителя',blank=True)
    portal_url=models.URLField('Адрес портала',default='http://192.168.70.9:8001/')
    updated_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name='+')

class InvitationBatch(BaseTimestampedModel):
    KINDS=[('PORTAL','Основной портал'),('TRAINING','Учебная копия')]
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    company=models.ForeignKey('accounts.Company',on_delete=models.CASCADE)
    created_by=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,related_name='invitation_batches')
    kind=models.CharField(max_length=12,choices=KINDS,default='PORTAL')
    training_copy=models.ForeignKey('accounts.TrainingCopy',on_delete=models.SET_NULL,null=True,blank=True,related_name='invitation_batches')
    portal_url=models.URLField()
    confirmed_at=models.DateTimeField(null=True,blank=True)
    last_error=models.CharField(max_length=1000,blank=True)
    paused=models.BooleanField(default=False)
    retry_after=models.DateTimeField(null=True,blank=True)
    class Meta:ordering=['-created_at']

class UserInvitation(BaseTimestampedModel):
    STATUS=[('DRAFT','Готово к отправке'),('BLOCKED','Не готово'),('QUEUED','В очереди'),('SENDING','Отправляется'),('SENT','Передано почтовому серверу'),('FAILED','Ошибка отправки'),('CANCELLED','Отменено'),('UNKNOWN','Результат требует проверки')]
    id=models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    batch=models.ForeignKey(InvitationBatch,on_delete=models.CASCADE,related_name='items')
    recipient=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,related_name='invitations')
    full_name=models.CharField(max_length=350)
    recipient_email=models.CharField(max_length=254,blank=True)
    windows_login=models.CharField(max_length=150,blank=True)
    role_name=models.CharField(max_length=100,blank=True)
    fingerprint=models.CharField(max_length=64,blank=True)
    subject=models.CharField(max_length=255,blank=True)
    body=models.TextField(blank=True)
    html_body=models.TextField(blank=True)
    status=models.CharField(max_length=10,choices=STATUS,default='DRAFT',db_index=True)
    error=models.CharField(max_length=1000,blank=True)
    attempts=models.PositiveIntegerField(default=0)
    started_at=models.DateTimeField(null=True,blank=True)
    sent_at=models.DateTimeField(null=True,blank=True)
    class Meta:
        ordering=['created_at','id']
        constraints=[models.UniqueConstraint(fields=['batch','recipient'],condition=models.Q(recipient__isnull=False),name='unique_batch_invitation_recipient')]


class SentEmail(BaseTimestampedModel):
    """Immutable company-scoped snapshot of one outgoing email attempt."""
    CATEGORIES=[
        ('TASK','Задание'),
        ('APPROVAL','Согласование'),
        ('OBSERVER','Наблюдение за согласованием'),
        ('INVITATION','Приглашение'),
    ]
    STATUSES=[
        ('PENDING','Отправляется'),
        ('SENT','Передано почтовому серверу'),
        ('FAILED','Ошибка'),
        ('UNKNOWN','Результат требует проверки'),
    ]
    company=models.ForeignKey('accounts.Company',on_delete=models.CASCADE,related_name='sent_emails')
    category=models.CharField(max_length=12,choices=CATEGORIES)
    intended_user=models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name='+')
    intended_name=models.CharField(max_length=350,blank=True)
    intended_email=models.CharField(max_length=254,blank=True)
    recipients=models.JSONField(default=list,blank=True)
    recipient_emails=models.TextField(blank=True)
    sender_email=models.CharField(max_length=254,blank=True)
    subject=models.CharField(max_length=255)
    text_body=models.TextField(blank=True)
    html_body=models.TextField(blank=True)
    status=models.CharField(max_length=10,choices=STATUSES,default='PENDING',db_index=True)
    delivery_backend=models.CharField(max_length=50,blank=True)
    message_id=models.CharField(max_length=255,blank=True,db_index=True)
    error=models.TextField(blank=True)
    sent_at=models.DateTimeField(null=True,blank=True,db_index=True)

    class Meta:
        ordering=['-created_at','-pk']
        indexes=[models.Index(fields=['company','created_at'],name='mail_company_created_idx')]
