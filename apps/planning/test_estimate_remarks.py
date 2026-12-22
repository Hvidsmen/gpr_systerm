from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Role, User

from . import estimate_review, preparation, task_services, test_preparation as fixtures
from .daily_schedule import identities, save_entry
from .daily_schedule_table import add_entry
from .global_services import GlobalPlanService
from .independent_smg import create as create_smg


class EstimateRemarkTests(TestCase):
    setUpTestData = classmethod(fixtures.PreparationTests.setUpTestData.__func__)
    setUp = fixtures.PreparationTests.setUp
    handoff = fixtures.PreparationTests.handoff

    def assert_manager_return_does_not_block_prices(self, plan):
        record = self.handoff(plan)
        review = plan.estimate_reviews.get(status='OPEN')
        manager_task = preparation.resource_tasks(plan, record).get(status='OPEN')
        remark = preparation.return_to_planner(self.manager, plan, 'Уточнить состав техники')
        self.assertEqual(remark.kind, 'REMARK')
        self.assertIsNone(remark.estimate_id)
        self.assertEqual(remark.parent_id, manager_task.pk)
        estimate_review.review_work(self.estimator, review, self.simple.pk, True)

        admin = User.objects.create_user(
            username='price-admin', company=self.company, role=Role.objects.get(code='ADMIN'),
        )
        self.client.force_login(admin)
        response = self.client.post(
            reverse('planning:estimate_review_detail', args=[review.pk]),
            {'action': 'approve'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200, response.content)
        review.refresh_from_db()
        self.assertEqual(review.status, 'APPROVED')
        self.assertEqual(review.work_tasks.get(kind='ESTIMATE').status, 'DONE')
        remark.refresh_from_db()
        manager_task.refresh_from_db()
        record.refresh_from_db()
        self.assertEqual((remark.status, remark.assigned_to_id), ('OPEN', self.planner.pk))
        self.assertEqual(manager_task.status, 'IN_REVIEW')
        self.assertIsNotNone(record.returned_to_planner_at)

    def test_admin_can_finish_prices_on_returned_gpr(self):
        self.handoff()
        preparation.ready(self.manager, self.version)
        plan = GlobalPlanService.transition(self.version, self.planner, 'submit')
        review = plan.estimate_reviews.get(status='OPEN')
        estimate_review.finish(self.estimator, review, False, 'Сверить расценки')
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'REJECTED')
        self.assert_manager_return_does_not_block_prices(plan)
        plan.refresh_from_db()
        self.assertEqual(plan.status, 'REJECTED')

    def test_admin_can_finish_prices_on_smg_returned_by_manager(self):
        schedule = create_smg(self.planner, self.obj, fixtures.JAN)
        entry = add_entry(self.planner, schedule, {'kind': 'work', 'work': self.simple})
        save_entry(self.planner, entry, [{'quantity': Decimal(1)} for _ in identities(entry)], entry.revision)
        self.assert_manager_return_does_not_block_prices(schedule)

    def test_open_price_remark_survives_new_review_of_same_version(self):
        first = estimate_review.assign(self.planner, self.version, self.estimator)
        remark = task_services.create_remark(
            self.estimator, first, self.planner, 'Проверить цену', 'Сверить с договором',
            work_id=self.simple.pk,
        )
        estimate_review.finish(self.estimator, first, False, 'Уточнить цену')
        current = estimate_review.assign(self.planner, self.version, self.estimator)
        self.assertNotEqual(first.pk, current.pk)
        estimate_review.review_work(self.estimator, current, self.simple.pk, True)
        with self.assertRaises(ValidationError):
            estimate_review.finish(self.estimator, current, True)
        task_services.discussion_action(self.planner, remark, 'resolve', 'Цена уточнена')
        with self.assertRaises(ValidationError):
            estimate_review.finish(self.estimator, current, True)
        task_services.discussion_action(self.estimator, remark, 'accept', 'Принято')
        self.assertEqual(estimate_review.finish(self.estimator, current, True).status, 'APPROVED')
