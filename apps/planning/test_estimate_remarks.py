from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import Company, Role, User

from . import estimate_review, preparation, task_services, test_preparation as fixtures
from .daily_schedule import identities, save_entry
from .daily_schedule_table import add_entry
from .global_services import GlobalPlanService
from .independent_smg import create as create_smg
from .workspace_services import WorkspaceService


class EstimateRemarkTests(TestCase):
    setUp = fixtures.PreparationTests.setUp
    handoff = fixtures.PreparationTests.handoff

    @classmethod
    def setUpTestData(cls):
        fixtures.PreparationTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(
            username='price-admin', company=cls.company, role=Role.objects.get(code='ADMIN'),
        )

    def assert_manager_return_does_not_block_prices(self, plan):
        record = self.handoff(plan)
        review = plan.estimate_reviews.get(status='OPEN')
        manager_task = preparation.resource_tasks(plan, record).get(status='OPEN')
        remark = preparation.return_to_planner(self.manager, plan, 'Уточнить состав техники')
        self.assertEqual(remark.kind, 'REMARK')
        self.assertIsNone(remark.estimate_id)
        self.assertEqual(remark.parent_id, manager_task.pk)
        estimate_review.review_work(self.estimator, review, self.simple.pk, True)

        self.client.force_login(self.admin)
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

    def price_remark(self):
        review = estimate_review.assign(self.planner, self.version, self.estimator)
        remark = task_services.create_remark(
            self.estimator, review, self.planner, 'Проверить цену', 'Сверить с договором',
            work_id=self.simple.pk,
        )
        return review, remark

    def post_accept(self, review, remark):
        return self.client.post(
            reverse('planning:estimate_review_detail', args=[review.pk]),
            {'action': 'accept_remark', 'remark_id': remark.pk},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

    def assert_accept_denied(self, review, remark):
        remark.refresh_from_db()
        before = (remark.status, remark.events.count())
        response = self.post_accept(review, remark)
        self.assertIn(response.status_code, (400, 403, 404))
        remark.refresh_from_db()
        self.assertEqual((remark.status, remark.events.count()), before)

    def assert_inline_accept(self, user, review, remark):
        self.client.force_login(user)
        url = reverse('planning:estimate_review_detail', args=[review.pk])
        self.assertContains(self.client.get(url), f'data-accept-remark="{remark.pk}"')
        response = self.post_accept(review, remark)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['review']['remarks_html'], '')
        review.refresh_from_db()
        self.assertEqual(review.status, 'OPEN')
        remark.refresh_from_db()
        self.assertEqual(remark.status, 'DONE')
        self.assertEqual(remark.created_by, self.estimator)
        self.assertTrue(remark.events.filter(actor=self.planner, text='Цена уточнена').exists())
        self.assertTrue(remark.events.filter(actor=user, action='Выполнено').exists())
        self.assertTrue(remark.parent.events.filter(actor=user, action='Проверка замечания').exists())
        self.assert_accept_denied(review, remark)

    def test_author_accepts_only_after_planner_submits_result(self):
        review, remark = self.price_remark()
        self.client.force_login(self.estimator)
        url = reverse('planning:estimate_review_detail', args=[review.pk])
        self.assertNotContains(self.client.get(url), f'data-accept-remark="{remark.pk}"')
        self.assert_accept_denied(review, remark)
        self.client.force_login(self.admin)
        self.assert_accept_denied(review, remark)
        task_services.discussion_action(self.planner, remark, 'resolve', 'Цена уточнена')
        self.assert_inline_accept(self.estimator, review, remark)

    def test_open_price_remark_survives_new_review_of_same_version(self):
        first, remark = self.price_remark()
        estimate_review.finish(self.estimator, first, False, 'Уточнить цену')
        current = estimate_review.assign(self.planner, self.version, self.estimator)
        self.assertNotEqual(first.pk, current.pk)
        estimate_review.review_work(self.estimator, current, self.simple.pk, True)
        with self.assertRaises(ValidationError):
            estimate_review.finish(self.estimator, current, True)
        task_services.discussion_action(self.planner, remark, 'resolve', 'Цена уточнена')
        with self.assertRaises(ValidationError):
            estimate_review.finish(self.estimator, current, True)
        self.assert_inline_accept(self.admin, current, remark)
        self.assertEqual(estimate_review.finish(self.estimator, current, True).status, 'APPROVED')

    def test_planner_and_new_estimator_cannot_accept_another_authors_remark(self):
        review, remark = self.price_remark()
        task_services.discussion_action(self.planner, remark, 'resolve', 'Цена уточнена')
        other = User.objects.create_user(
            username='replacement', company=self.company, role=Role.objects.get(code='ESTIMATOR'),
        )
        reassigned = estimate_review.assign(self.planner, self.version, other)
        self.assertEqual(reassigned.pk, review.pk)
        url = reverse('planning:estimate_review_detail', args=[review.pk])
        for user in (self.planner, other):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertNotContains(self.client.get(url), f'data-accept-remark="{remark.pk}"')
                self.assert_accept_denied(review, remark)
        with self.assertRaises(PermissionDenied):
            task_services.discussion_action(self.planner, remark, 'accept')

    def test_inline_accept_is_scoped_to_plan_and_company(self):
        review, remark = self.price_remark()
        task_services.discussion_action(self.planner, remark, 'resolve', 'Цена уточнена')
        other_version = WorkspaceService.create(
            self.planner, self.obj, 'Другой ГПР', fixtures.JAN, fixtures.JAN.replace(day=31),
        ).baseline_version
        other_review = estimate_review.assign(self.planner, other_version, self.estimator)
        self.client.force_login(self.admin)
        self.assert_accept_denied(other_review, remark)
        foreign = User.objects.create_user(
            username='foreign-admin', company=Company.objects.create(name='Другая компания'),
            role=self.admin.role,
        )
        self.client.force_login(foreign)
        self.assert_accept_denied(review, remark)

    def test_admin_can_accept_price_remark_from_task_detail(self):
        _, remark = self.price_remark()
        url = reverse('planning:task_detail', args=[remark.pk])
        self.client.force_login(self.planner)
        self.assertContains(self.client.get(url), 'Передать исправления на приёмку')
        self.client.post(url, {'action': 'resolve', 'text': 'Цена уточнена'})
        waiting = self.client.get(url)
        self.assertContains(waiting, 'Ждёт приёмки')
        self.assertNotContains(waiting, 'value="accept"')
        self.client.force_login(self.admin)
        page = self.client.get(url)
        self.assertContains(page, 'value="accept"')
        self.assertNotContains(page, 'value="reopen"')
        with self.assertRaises(PermissionDenied):
            task_services.discussion_action(self.admin, remark, 'reopen', 'Уточнить ещё раз')
        self.assertRedirects(self.client.post(url, {'action': 'accept'}), url)
        remark.refresh_from_db()
        self.assertEqual(remark.status, 'DONE')
        self.assertTrue(remark.events.filter(actor=self.admin, action='Выполнено').exists())

    def test_admin_accept_does_not_extend_to_resource_returns_or_manual_tasks(self):
        self.handoff()
        review = self.version.estimate_reviews.get(status='OPEN')
        resource = preparation.return_to_planner(self.manager, self.version, 'Уточнить состав техники')
        manual = task_services.ensure(
            self.company, 'manual:check', kind='MANUAL', title='Проверить график',
            assigned_to=self.planner, created_by=self.manager, version=self.version,
        )
        self.client.force_login(self.admin)
        for task in (resource, manual):
            with self.subTest(kind=task.kind):
                task_services.discussion_action(self.planner, task, 'resolve', 'Исправлено')
                self.assert_accept_denied(review, task)
                url = reverse('planning:task_detail', args=[task.pk])
                self.assertNotContains(self.client.get(url), 'value="accept"')
                with self.assertRaises(PermissionDenied):
                    task_services.discussion_action(self.admin, task, 'accept')
                task.refresh_from_db()
                self.assertEqual(task.status, 'IN_REVIEW')
