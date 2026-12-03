from django.test import TestCase,override_settings
from django.urls import reverse

from apps.audit.models import AuditLog
from . import independent_smg
from . import test_workspace as fixtures
from .models import DailySchedule


@override_settings(STORAGES={
    'default': {'BACKEND':'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class SMGArchiveTests(TestCase):
    setUpTestData=classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)

    def setUp(self):
        self.client.force_login(self.planner)
        self.schedule=independent_smg.create(self.planner,self.obj,fixtures.JAN,name='Вариант для архива')
        self.url=reverse('planning:smg_archive',args=[self.schedule.pk])
        self.list_url=reverse('planning:daily_schedule_list')

    def test_draft_moves_to_archive_and_restores_as_draft(self):
        page=self.client.get(self.list_url)
        self.assertContains(page,'В архив');self.assertContains(page,self.schedule.name)
        response=self.client.post(self.url,{'action':'archive'})
        self.assertRedirects(response,self.list_url)
        self.schedule.refresh_from_db()
        self.assertTrue(self.schedule.is_archived);self.assertEqual(self.schedule.status,'ARCHIVED')
        self.assertEqual(self.schedule.archive_original_status,'DRAFT')
        self.assertIsNotNone(self.schedule.archived_at);self.assertEqual(self.schedule.archived_by,self.planner)
        self.assertNotContains(self.client.get(self.list_url),self.schedule.name)
        archive=self.client.get(self.list_url,{'archive':'archived'})
        self.assertContains(archive,self.schedule.name);self.assertContains(archive,'Восстановить')
        self.client.post(self.url,{'action':'restore'})
        self.schedule.refresh_from_db()
        self.assertFalse(self.schedule.is_archived);self.assertEqual(self.schedule.status,'DRAFT')
        self.assertEqual(self.schedule.archive_original_status,'')
        self.assertEqual(AuditLog.objects.filter(entity_type='planning.dailyschedule',entity_id=str(self.schedule.pk)).count(),3)

    def test_applied_archive_keeps_operative_status(self):
        DailySchedule.objects.filter(pk=self.schedule.pk).update(status='APPLIED')
        self.client.post(self.url,{'action':'archive'})
        self.schedule.refresh_from_db()
        self.assertTrue(self.schedule.is_archived);self.assertEqual(self.schedule.status,'APPLIED')
        self.assertEqual(DailySchedule.objects.filter(pk=self.schedule.pk,status='APPLIED').count(),1)

    def test_active_approval_cannot_be_archived(self):
        for status in ('SUBMITTED','APPROVED'):
            DailySchedule.objects.filter(pk=self.schedule.pk).update(status=status,is_archived=False)
            self.client.post(self.url,{'action':'archive'})
            self.schedule.refresh_from_db()
            self.assertFalse(self.schedule.is_archived);self.assertEqual(self.schedule.status,status)

    def test_only_planning_roles_can_archive(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(self.url,{'action':'archive'}).status_code,403)
        self.schedule.refresh_from_db();self.assertFalse(self.schedule.is_archived)
