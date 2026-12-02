"""Keep open approval tasks aligned with portal role and account changes."""
import logging

from django.db import transaction
from django.db.models.signals import post_save,pre_save
from django.dispatch import receiver

from core.fixture_loading import is_loading_fixture
from .models import Company,User


logger=logging.getLogger(__name__)


def schedule_sync(company_id):
    if not company_id:return
    def run():
        try:
            company=Company.objects.filter(pk=company_id).first()
            if not company:return
            from .approval_assignments import sync_active
            for process in ('GPR','SMG'):sync_active(company,process)
        except Exception:
            logger.exception('Could not synchronize approval routes after a portal role change')
    transaction.on_commit(run)


@receiver(pre_save,sender=User)
def remember_approval_identity(sender,instance,raw=False,**kwargs):
    if raw or not instance.pk:return
    old=User.objects.filter(pk=instance.pk).values('company_id','role_id','is_active','archived_at').first()
    if not old:return
    current=(instance.company_id,instance.role_id,instance.is_active,instance.archived_at)
    previous=(old['company_id'],old['role_id'],old['is_active'],old['archived_at'])
    instance._approval_identity_changed=current!=previous
    instance._approval_identity_companies={old['company_id'],instance.company_id}


@receiver(post_save,sender=User)
def synchronize_approval_identity(sender,instance,raw=False,created=False,**kwargs):
    if raw or created or is_loading_fixture() or not getattr(instance,'_approval_identity_changed',False):return
    for company_id in instance._approval_identity_companies:schedule_sync(company_id)
