from datetime import timedelta
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Company, Role, User
from apps.planning.task_services import visible
from .models import TalentPoolCandidate, TalentPoolDocument


class PassTaskTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Пропуска')
        cls.day = timezone.localdate() - timedelta(days=2)
        cls.security = User.objects.create_user(username='security-pass', company=cls.company,
                                                role=Role.objects.get(code='SECURITY_HEAD'))
        cls.hr = User.objects.create_user(username='hr-pass', company=cls.company,
                                          role=Role.objects.get(code='RECRUITER'))
        cls.row = TalentPoolCandidate.objects.create(
            company=cls.company, created_by=cls.hr, full_name='Иван Тестовый', stage='PASS_PROCESSING',
            pass_documents_sent=True, pass_documents_sent_on=cls.day, source_data={'passport': 'test-passport'})
        cls.task = cls.row.pass_tasks.get()
        cls.url = reverse('personnel:pass_task', args=[cls.task.pk])
        cls.queue = reverse('personnel:pass_tasks')

    def setUp(self):
        self.client.force_login(self.security)

    def test_requirements_cancel_reopen_and_backfill(self):
        row = TalentPoolCandidate.objects.create(company=self.company, created_by=self.hr,
                                               full_name='Другой')
        row.stage = 'PASS_PROCESSING'
        row.save()
        self.assertFalse(row.pass_tasks.exists())
        row.pass_documents_sent = True
        row.pass_documents_sent_on = self.day
        row.save()
        row.save()
        self.assertEqual(row.pass_tasks.get().target_role, 'SECURITY_HEAD')
        for field, value in [('archived_at', timezone.now()), ('stage', 'NEW')]:
            previous = getattr(row, field)
            setattr(row, field, value)
            row.save()
            self.assertEqual(row.pass_tasks.get().status, 'SUPERSEDED')
            setattr(row, field, previous)
            row.save()
            self.assertEqual(row.pass_tasks.get().status, 'OPEN')
        row.pass_tasks.all().delete()
        migration = import_module('apps.planning.migrations.0072_security_pass_tasks')
        migration.backfill(apps, SimpleNamespace(connection=connection))
        self.assertEqual(row.pass_tasks.get().status, 'OPEN')
        self.assertEqual(self.row.pass_tasks.count(), 1)

    def test_queue_and_confirmation(self):
        self.assertIn(self.task, visible(self.security))
        response = self.client.get(self.queue)
        self.assertContains(response, self.row.full_name)
        self.assertContains(response, self.url)
        self.assertContains(self.client.get(self.url), 'test-passport')
        for data in ({'pass_ready_on': self.day}, {'pass_ready': 'on'},
                     {'pass_ready': 'on', 'pass_ready_on': self.day - timedelta(days=1)},
                     {'pass_ready': 'on', 'pass_ready_on': self.day + timedelta(days=3)}):
            self.assertEqual(self.client.post(self.url, data).status_code, 200)
        self.row.refresh_from_db()
        self.assertFalse(self.row.pass_ready)
        response = self.client.post(self.url, {'pass_ready': 'on', 'pass_ready_on': self.day}, follow=True)
        self.assertContains(response, self.security.username)
        self.client.post(self.url, {'pass_ready': 'on', 'pass_ready_on': timezone.localdate()})
        self.row.refresh_from_db()
        self.assertEqual(self.row.pass_ready_by, self.security)
        self.assertTrue(self.row.pass_confirmed_at)
        self.assertEqual(self.row.pass_ready_on, self.day)
        self.assertEqual(self.row.source_data['pass_received'], self.day.isoformat())
        self.assertEqual(self.row.stage_events.get().actor, self.security)
        self.assertEqual(self.row.pass_tasks.get().status, 'DONE')
        self.assertNotContains(self.client.get(self.queue), self.row.full_name)
        self.assertContains(self.client.get(self.queue, {'status': 'done'}), self.row.full_name)

    def test_scope_and_documents(self):
        other = TalentPoolCandidate.objects.create(company=self.company, created_by=self.hr, full_name='Другой')
        doc = TalentPoolDocument.objects.create(company=self.company, uploaded_by=self.hr, candidate=other,
                                                file='private.pdf', kind='BASE', size=12, original_name='test.pdf')
        url = reverse('personnel:pass_document', args=[self.task.pk, doc.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        doc.candidate = self.row
        doc.save()
        self.assertContains(self.client.get(self.url), url)
        self.client.force_login(self.hr)
        for link in (self.queue, self.url, url):
            self.assertEqual(self.client.get(link).status_code, 403)
        other_user = User.objects.create_user(username='other-pass', company=Company.objects.create(name='Другая'),
                                              role=self.security.role)
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(self.queue), self.row.full_name)

    def test_from_bank_to_security_inbox_and_back(self):
        from apps.projects.models import Project, ConstructionObject
        from apps.resources.models import Position
        project = Project.objects.create(company=self.company, name='Стройка')
        site = ConstructionObject.objects.create(company=self.company, project=project, name='Объект')
        job = Position.objects.create(company=self.company, name='Водитель', code='driver')
        row = TalentPoolCandidate.objects.create(company=self.company, created_by=self.hr, full_name='Новый кандидат')
        bank = reverse('personnel:recruitment_candidate_inline', args=[row.pk])
        self.client.force_login(self.hr)
        data = dict(full_name=row.full_name, stage='PASS_PROCESSING', position=job.pk,
                    construction_object=site.pk, pass_documents_sent='on', passport='1234 567890')
        self.assertEqual(self.client.post(bank, data).status_code, 422)
        self.assertFalse(row.pass_tasks.exists())
        data['pass_documents_sent_on'] = self.day
        self.assertEqual(self.client.post(bank, data).status_code, 200)
        task = row.pass_tasks.get()
        self.client.force_login(self.security)
        self.assertContains(self.client.get(reverse('planning:task_list')), task.title)
        self.assertContains(self.client.get(reverse('planning:task_list')), self.queue)
        url = reverse('personnel:pass_task', args=[task.pk])
        self.assertRedirects(self.client.get(reverse('planning:task_detail', args=[task.pk])), url)
        self.assertContains(self.client.get(url), data['passport'])
        self.assertRedirects(self.client.post(url, {'pass_ready': 'on', 'pass_ready_on': self.day}), url)
        self.client.force_login(self.hr)
        self.assertContains(self.client.get(bank), self.security.username)
        self.client.post(bank, data)
        row.refresh_from_db()
        self.assertEqual(row.pass_ready_by, self.security)
        self.assertTrue(row.pass_ready)
        self.assertEqual(row.stage, 'PASS_PROCESSING')
        data.update(manager_approved='on', manager_approved_on=self.day,
                    security_approved='on', security_approved_on=self.day,
                    medical_exam_passed='on', medical_exam_on=self.day)
        self.assertEqual(self.client.post(bank, data).status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.stage, 'READY')
        self.assertEqual(row.ready_for_arrival_on, self.day)
        self.assertEqual(row.pass_ready_by, self.security)

    def test_bulk_archive_restore(self):
        admin = User.objects.create_user(username='pass-admin', company=self.company, role=Role.objects.get(code='ADMIN'))
        self.client.force_login(admin)
        for action, expected in [('archive', 'SUPERSEDED'), ('restore', 'OPEN')]:
            self.client.post(reverse('personnel:recruitment_pool_bulk_action'),
                             {'action': action, 'selected': [self.row.pk]})
            self.assertEqual(self.row.pass_tasks.get().status, expected)

    def test_issue_advances_and_updates_arrival(self):
        for flag, field in [('manager_approved', 'manager_approved_on'), ('security_approved', 'security_approved_on'),
                            ('medical_exam_passed', 'medical_exam_on')]:
            setattr(self.row, flag, True)
            setattr(self.row, field, self.day)
        self.row.save()
        self.assertRedirects(self.client.post(self.url, {'pass_ready': 'on', 'pass_ready_on': self.day}), self.url)
        self.row.refresh_from_db()
        self.assertEqual(self.row.stage, 'READY')
        self.assertTrue(self.row.ready_for_arrival)
        self.assertEqual(self.row.ready_for_arrival_on, self.day)
        self.assertEqual(self.row.source_data['readiness'], self.day.isoformat())
        self.assertEqual(self.row.stage_events.get().to_stage, 'READY')
        self.assertEqual(self.row.pass_tasks.get().status, 'DONE')
        self.assertContains(self.client.get(self.queue, {'status': 'done'}), self.row.full_name)

    def test_refusal_requires_reason_and_keeps_history(self):
        data = {'action': 'reject', 'reason': '   '}
        self.assertContains(self.client.post(self.url, data), 'Укажите причину отказа')
        self.assertEqual(self.row.pass_tasks.get().status, 'OPEN')
        self.assertFalse(self.row.stage_events.exists())
        data['reason'] = 'Недействительный документ'
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.client.post(self.url, {'pass_ready': 'on', 'pass_ready_on': self.day})
        self.row.refresh_from_db()
        self.assertEqual(self.row.stage, 'PASS_REJECTED')
        self.assertFalse(self.row.is_active)
        self.assertFalse(self.row.ready_for_arrival)
        self.assertFalse(self.row.pass_ready)
        self.assertIsNone(self.row.pass_ready_on)
        event = self.row.stage_events.get()
        self.assertEqual(event.actor, self.security)
        self.assertIn(data['reason'], event.note)
        self.assertEqual(self.row.pass_tasks.get().status, 'DONE')
        self.assertContains(self.client.get(self.url), data['reason'])
        self.assertContains(self.client.get(self.queue, {'status': 'rejected'}), self.row.full_name)
        for status in ('open', 'done'):
            self.assertNotContains(self.client.get(self.queue, {'status': status}), self.row.full_name)
        self.client.force_login(self.hr)
        self.assertContains(self.client.get(reverse('personnel:recruitment_candidate_inline', args=[self.row.pk])),
                            data['reason'])

    def test_bank_requires_reason_and_allows_resubmission(self):
        from apps.projects.models import Project, ConstructionObject
        from apps.resources.models import Position
        project = Project.objects.create(company=self.company, name='Стройка')
        site = ConstructionObject.objects.create(company=self.company, project=project, name='Объект')
        job = Position.objects.create(company=self.company, name='Водитель', code='driver')
        self.client.force_login(self.hr)
        bank = reverse('personnel:recruitment_candidate_inline', args=[self.row.pk])
        data = dict(full_name=self.row.full_name, stage='PASS_REJECTED', position=job.pk,
                    construction_object=site.pk)
        self.assertContains(self.client.post(bank, data), 'Укажите причину отказа', status_code=422)
        data['stage_reason'] = 'Недостаточно документов'
        self.assertEqual(self.client.post(bank, data).status_code, 200)
        self.assertEqual(self.row.pass_tasks.get().status, 'DONE')
        data.update(stage='PASS_PROCESSING', stage_reason='Документы дополнены')
        self.assertEqual(self.client.post(bank, data).status_code, 200)
        self.row.refresh_from_db()
        self.assertEqual(self.row.pass_tasks.get().status, 'OPEN')
        self.assertNotIn('pass_refusal', self.row.source_data)
        self.assertTrue(self.row.stage_events.filter(to_stage='PASS_REJECTED', note='Недостаточно документов').exists())

    def test_matrix_limits_existing_tasks_and_can_restore_role(self):
        admin = User.objects.create_user(username='matrix-admin', company=self.company, role=Role.objects.get(code='ADMIN'))
        second = User.objects.create_user(username='second-security', company=self.company, role=self.security.role)
        matrix = reverse('accounts:approval_center') + '?tab=passes'
        self.assertEqual(self.client.post(matrix, {'mode': 'all'}).status_code, 403)
        self.client.force_login(admin)
        self.assertContains(self.client.get(self.queue), 'Настроить исполнителей')
        self.assertContains(self.client.get(matrix), second.username)
        self.assertRedirects(self.client.post(matrix, {'mode': 'selected', 'executors': [second.pk]}), matrix)
        self.assertContains(self.client.get(self.url), self.row.full_name)
        self.client.force_login(self.security)
        self.assertNotIn(self.task, visible(self.security))
        self.assertNotContains(self.client.get(reverse('planning:task_list')), self.queue)
        for link in (self.url, self.queue):
            self.assertEqual(self.client.get(link).status_code, 403)
        self.assertEqual(self.client.post(self.url, {'action': 'reject', 'reason': 'test'}).status_code, 403)
        self.client.force_login(second)
        self.assertIn(self.task, visible(second))
        self.assertContains(self.client.get(self.queue), self.row.full_name)
        self.assertNotContains(self.client.get(self.queue), 'Настроить исполнителей')
        self.client.force_login(admin)
        self.assertRedirects(self.client.post(matrix, {'mode': 'all'}), matrix)
        self.assertIn(self.task, visible(self.security))

    def test_matrix_checks_company_role_and_multiple_executors(self):
        admin = User.objects.create_user(username='matrix-admin', company=self.company, role=Role.objects.get(code='ADMIN'))
        self.client.force_login(admin)
        matrix = reverse('accounts:approval_center') + '?tab=passes'
        foreign = User.objects.create_user(username='foreign', company=Company.objects.create(name='Чужая'),
                                           role=self.security.role)
        second = User.objects.create_user(username='second-security', company=self.company, role=self.security.role)
        for ids in ([], [foreign.pk], [self.hr.pk]):
            response = self.client.post(matrix, {'mode': 'selected', 'executors': ids})
            self.assertTrue(response.context['pass_form'].errors)
        members = [self.security.pk, second.pk]
        self.assertRedirects(self.client.post(matrix, {'mode': 'selected', 'executors': members}), matrix)
        self.assertIn(self.task, visible(self.security))
        self.assertIn(self.task, visible(second))
        self.client.force_login(second)
        self.assertRedirects(self.client.post(self.url, {'pass_ready': 'on', 'pass_ready_on': self.day}), self.url)
        self.client.force_login(self.security)
        self.assertContains(self.client.get(self.queue, {'status': 'done'}), second.username)
