from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils.html import strip_tags

from apps.works.models import ProjectWork, WorkPrice
from core.plan_approval import DEPARTMENTS
from . import daily_schedule, estimate_review, preparation, test_smg_handoff as fixtures
from .daily_schedule_approval import transition
from .models import WorkTask


class SmgEstimateStatusTests(TestCase):
    setUpTestData = classmethod(fixtures.SmgHandoffTests.setUpTestData.__func__)
    prepare = fixtures.SmgHandoffTests.prepare
    values = fixtures.SmgHandoffTests.values
    checked = fixtures.SmgHandoffTests.checked

    def setUp(self):
        self.task = self.checked()
        self.entry.refresh_from_db()
        self.url = reverse('planning:daily_schedule_detail', args=[self.schedule.pk])

    def submit(self):
        preparation.ready(self.schedule.preparation.manager, self.schedule)
        self.schedule = transition(self.planner, self.schedule, 'submit')

    def review_line(self, checked):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context['smg_checked'], checked)
        line = page.content.decode().split('Проверка сметчика:', 1)[1].split('</p>', 1)[0]
        return ' '.join(strip_tags(line).casefold().split())

    def assert_checked_in_history(self):
        history = self.client.get(reverse('planning:estimate_review_list'), {'status': 'history'})
        self.assertContains(history, 'Проверено')
        self.assertEqual(history.context['active_count'], 0)
        self.assertEqual(list(history.context['tasks']), [self.task])

    def assert_stale(self):
        self.assert_checked_in_history()
        line = self.review_line(False)
        self.assertIn('требуется повторная проверка', line)
        self.assertNotIn('ещё не завершена', line)
        self.assertNotIn('проверяет', line)
        with self.assertRaises(ValidationError):
            estimate_review.require_approved(self.schedule)

    def test_saving_the_same_work_again_keeps_the_completed_review(self):
        saved = daily_schedule.save_entry(
            self.planner, self.entry, self.values(self.entry, 100), self.entry.revision,
        )
        self.assertEqual(saved.rows, self.entry.rows)
        self.submit()
        self.assert_checked_in_history()
        self.assertNotIn('ещё не завершена', self.review_line(True))
        self.assertEqual(estimate_review.require_approved(self.schedule), self.task)
        self.assertTrue(WorkTask.objects.filter(
            schedule=self.schedule, kind='APPROVAL', target_role='RMM_SERVICE', status='OPEN',
        ).exists())

    def test_excel_aliases_before_and_after_submission_do_not_block_rmm(self):
        works = ProjectWork.objects.filter(pk=self.work.pk)
        works.update(excel_aliases=['Строка в файле'])
        self.submit()
        self.assertNotIn('проверяет', self.review_line(True))
        works.update(excel_aliases=['Другое название в файле'])
        self.assertNotIn('ещё не завершена', self.review_line(True))
        rmm = self.approvers['RMM_SERVICE']
        self.schedule = transition(rmm, self.schedule, 'approve_rmm')
        self.assertTrue(self.schedule.approval_reviews.get().decisions.filter(
            section='RMM', actor=rmm, action='APPROVE',
        ).exists())
        self.assert_checked_in_history()

    def test_changed_volume_is_not_approved_even_when_all_departments_agree(self):
        daily_schedule.save_entry(self.planner, self.entry, self.values(self.entry, 125), self.entry.revision)
        self.submit()
        for _, _, role, action in DEPARTMENTS:
            self.schedule = transition(self.approvers[role], self.schedule, action)
        self.assert_stale()
        self.assertFalse(WorkTask.objects.filter(
            schedule=self.schedule, kind='APPROVAL', target_role='CEO', status='OPEN',
        ).exists())
        with self.assertRaises(ValidationError):
            transition(self.approvers['CEO'], self.schedule, 'approve')

    def test_price_change_inside_the_month_requires_a_new_review(self):
        self.submit()
        WorkPrice.objects.create(
            company=self.company, work=self.work, created_by=self.planner,
            price=25, effective_from=self.schedule.month.replace(day=15),
        )
        self.assert_stale()
        self.assertNotContains(self.client.get(self.url), 'value="repeat_estimate"')
        self.client.post(self.url, {'action': 'repeat_estimate', 'review_id': self.task.pk})
        self.assert_checked_in_history()

    def test_planner_can_request_one_repeat_check_without_resetting_department_decisions(self):
        daily_schedule.save_entry(self.planner, self.entry, self.values(self.entry, 125), self.entry.revision)
        self.submit()
        self.schedule = transition(self.approvers['RMM_SERVICE'], self.schedule, 'approve_rmm')
        self.assertContains(self.client.get(self.url), 'value="repeat_estimate"')
        data = {'action': 'repeat_estimate', 'review_id': self.task.pk}
        self.client.force_login(self.approvers['PRODUCTION_HEAD'])
        self.assertNotContains(self.client.get(self.url), 'value="repeat_estimate"')
        self.assertEqual(self.client.post(self.url, data).status_code, 403)
        self.client.force_login(self.planner)
        self.assertRedirects(self.client.post(self.url, data), self.url, fetch_redirect_response=False)
        self.client.post(self.url, data)
        self.assertEqual(self.schedule.estimate_reviews.count(), 2)
        new_review = self.schedule.estimate_reviews.get(status='OPEN')
        self.assertEqual(new_review.assigned_to, self.task.assigned_to)
        self.assertIn('проверяет', self.review_line(False))
        estimator = new_review.assigned_to
        estimate_review.review_work(estimator, new_review, self.work.pk, True)
        estimate_review.finish(estimator, new_review, True)
        self.assertIn('проверено', self.review_line(True))
        self.assertTrue(self.schedule.approval_reviews.get().decisions.filter(section='RMM', action='APPROVE').exists())
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'APPROVED')

    def test_existing_round_and_review_with_recorded_excel_aliases_still_match(self):
        ProjectWork.objects.filter(pk=self.work.pk).update(excel_aliases=['Старое название в файле'])
        self.task.fingerprint = 'works-v1:' + estimate_review.signature(
            self.schedule, works_only=True, include_excel_aliases=True,
        )
        self.task.save(update_fields=['fingerprint'])
        self.submit()
        self.schedule.approval_reviews.update(
            fingerprint=estimate_review.signature(self.schedule, include_excel_aliases=True),
        )
        self.assertIn('проверено', self.review_line(True))
        transition(self.approvers['RMM_SERVICE'], self.schedule, 'approve_rmm')

    def test_new_open_and_rejected_reviews_take_priority_over_an_old_approval(self):
        self.submit()
        estimator = self.task.assigned_to
        latest = estimate_review.assign(self.planner, self.schedule, estimator)
        self.assertEqual(latest.status, 'OPEN')
        self.assertIn('проверяет', self.review_line(False))
        rejected = estimate_review.finish(estimator, latest, False, 'Уточнить расценку')
        self.assertEqual(rejected.status, 'REJECTED')
        self.assertNotIn('проверяет', self.review_line(False))
        with self.assertRaises(ValidationError):
            estimate_review.require_approved(self.schedule)
