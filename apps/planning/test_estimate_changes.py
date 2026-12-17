from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.invitation_models import CompanyMailSettings
from apps.works.models import ProjectWork
from . import estimate_changes, test_estimate_review
from .models import EstimateChangeState, WorkMonthAllocation


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   PORTAL_PUBLIC_URL='http://portal.example.org/', APPROVAL_EMAIL_FORCE_SMTP=False)
class EstimateChangeTests(TestCase):
    setUpTestData = classmethod(test_estimate_review.EstimateReviewTests.setUpTestData.__func__)
    create = test_estimate_review.EstimateReviewTests.create

    def setUp(self):
        self.estimator.email = 'estimator@example.org'
        self.estimator.save()
        CompanyMailSettings.objects.create(company=self.company, host='smtp.example.org', port=25,
            security='NONE', from_email='portal@example.org', portal_url='http://portal.example.org/')
        test_estimate_review.EstimateReviewTests.prepare(self)
        self.work_task = self.task.work_tasks.get(kind='ESTIMATE')
        self.now = timezone.now()
        self.row = self.version.work_allocations.get(work=self.simple, month=self.version.start_date)
        self.assertTrue(EstimateChangeState.objects.get(task=self.work_task).baseline)

    def poll(self, seconds):
        estimate_changes.check(self.work_task.pk, self.now + timedelta(seconds=seconds))

    def test_digest(self):
        self.poll(0)
        self.row.quantity = 400
        self.row.save()
        self.poll(1)
        self.row.quantity = 420
        self.row.save()
        new = ProjectWork.objects.create(company=self.company, section=self.simple.section,
                                         name='Монтаж <опор>', unit='шт', unit_price=10)
        WorkMonthAllocation.objects.create(company=self.company, version=self.version,
                                          work=new, month=self.row.month, quantity=5)
        self.poll(32)
        self.assertFalse(mail.outbox)
        self.poll(63)
        self.poll(98)
        self.assertEqual(len(mail.outbox), 1)
        letter = mail.outbox[0]
        self.assertEqual(letter.to, [self.estimator.email])
        self.assertIn('300 m → 420 m', letter.body)
        self.assertIn('01.2026', letter.body)
        self.assertIn('Добавлены (1)', letter.body)
        self.assertIn('Изменены (1)', letter.body)
        self.assertIn('Монтаж &lt;опор&gt;', letter.alternatives[0][0])
        self.assertIn(reverse('planning:estimate_review_detail', args=[self.task.pk]), letter.body)
        self.version.work_allocations.filter(work=new).delete()
        self.poll(110)
        self.poll(145)
        self.assertIn('Удалены (1)', mail.outbox[-1].body)
        self.assertIn('Монтаж <опор>', mail.outbox[-1].body)
        self.assertEqual(self.work_task.events.filter(action='Изменения работ ГПР').count(), 2)
        self.client.force_login(self.estimator)
        page = self.client.get(reverse('planning:estimate_review_detail', args=[self.task.pk]))
        self.assertContains(page, 'Удалены (1)')
        self.assertContains(page, 'Монтаж &lt;опор&gt;')

    def test_reverted_and_closed(self):
        self.row.quantity += 1
        self.row.save()
        self.poll(0)
        self.row.quantity -= 1
        self.row.save()
        self.poll(40)
        self.row.quantity += 2
        self.row.save()
        self.poll(80)
        self.task.status = 'APPROVED'
        self.task.save()
        self.poll(120)
        self.assertFalse(mail.outbox)

    def test_reassignment_and_retry(self):
        self.version.work_allocations.filter(pk=self.row.pk).update(quantity=200)
        self.poll(0)
        self.other.email = 'other@example.org'
        self.other.save()
        self.task.assigned_to = self.other
        self.task.save()
        self.work_task.assigned_to = self.other
        self.work_task.save()
        with patch.object(estimate_changes, 'send', return_value='SMTP'):
            self.poll(40)
        self.poll(80)
        self.assertFalse(mail.outbox)
        self.poll(350)
        self.assertEqual(mail.outbox[0].to, [self.other.email])
        self.assertEqual(self.work_task.events.filter(action='Изменения работ ГПР').count(), 1)

    def test_seed_existing_review_and_ignore_resources(self):
        from importlib import import_module
        from django.apps import apps
        from django.db import connection
        from .models import ResourceMonthAllocation
        EstimateChangeState.objects.all().delete()
        migration = import_module('apps.planning.migrations.0073_estimate_change_state')
        migration.seed_open_tasks(apps, connection.schema_editor())
        self.assertTrue(EstimateChangeState.objects.get(task=self.work_task).baseline)
        ResourceMonthAllocation.objects.create(
            company=self.company, version=self.version, kind='labor', brigade=self.brigade,
            month=self.row.month, count=3)
        self.poll(0)
        self.poll(40)
        self.assertFalse(mail.outbox)
        self.row.quantity = 0
        self.row.save()
        self.poll(80)
        self.poll(120)
        self.assertIn('300 m → —', mail.outbox[0].body)

    def test_total_unchanged_months_moved(self):
        other = self.version.work_allocations.get(work=self.simple, month='2026-02-01')
        self.row.quantity -= 25
        other.quantity += 25
        self.row.save()
        other.save()
        self.poll(0)
        self.poll(40)
        self.assertIn('01.2026 · 300 m → 275 m', mail.outbox[0].body)
        self.assertIn('02.2026 · 200 m → 225 m', mail.outbox[0].body)

    def test_composite_volumes(self):
        row = WorkMonthAllocation.objects.create(
            company=self.company, version=self.version, work=self.composite, month=self.row.month,
            quantity=1, item_quantities={str(self.a.pk): '2', str(self.b.pk): '3'})
        self.poll(0)
        self.poll(35)
        row.item_quantities[str(self.a.pk)] = '2.5'
        row.save()
        self.poll(70)
        self.poll(105)
        self.assertIn('Изменены (1)', mail.outbox[-1].body)
        self.assertIn(f'A №{self.a.pk} · 2 m → A №{self.a.pk} · 2,5 m', mail.outbox[-1].body)
        self.assertNotIn(f'B №{self.b.pk}', mail.outbox[-1].body)
