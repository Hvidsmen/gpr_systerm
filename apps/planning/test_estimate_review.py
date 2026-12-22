from datetime import date
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from django.core.exceptions import ValidationError,PermissionDenied
from apps.accounts.models import Role,User
from . import test_workspace as fixtures
from . import estimate_review as service, task_services
from .global_services import GlobalPlanService
from core.plan_approval import DEPARTMENTS
from .models import GlobalPlanDecision,TaskEmailNotice,WorkTask


class EstimateReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.estimator=User.objects.create_user(username='estimate-reviewer',company=cls.company,role=Role.objects.get(code='ESTIMATOR'))
        cls.other=User.objects.create_user(username='other-estimate-reviewer',company=cls.company,role=Role.objects.get(code='ESTIMATOR'))
        cls.estimator_head=User.objects.create_user(username='estimate-review-head',company=cls.company,role=Role.objects.get(code='ESTIMATOR_HEAD'))
        cls.catalogue_admin=User.objects.create_user(username='estimate-catalogue-admin',company=cls.company,role=Role.objects.get(code='ADMIN'))
    create=fixtures.WorkspaceTests.create

    def prepare(self):
        from .models import LoadProfile,LoadProfileItem
        profile=LoadProfile.objects.create(company=self.company,name='Review profile')
        LoadProfileItem.objects.create(company=self.company,profile=profile,workday_number=1,percentage=100)
        self.simple.load_profile=profile;self.simple.save()
        self.version=self.create(works=[self.simple]).baseline_version
        from .preparation import handoff,ready
        handoff(self.planner,self.version,self.manager,self.estimator)
        ready(self.manager,self.version)
        self.task=self.version.estimate_reviews.order_by('-pk').first()

    def checked(self):
        for wid in service.work_ids(self.version):service.review_work(self.estimator,self.task,wid,True)
        return service.finish(self.estimator,self.task,True)

    def test_price_remarks_explain_blocked_completion_until_author_accepts(self):
        self.prepare()
        self.client.force_login(self.estimator)
        url = reverse('planning:estimate_review_detail', args=[self.task.pk])
        ajax = {'HTTP_X_REQUESTED_WITH': 'XMLHttpRequest'}
        created = self.client.post(url, {
            'action': 'work_reject', 'work_id': self.simple.pk, 'comment': 'Уточнить по договору',
        }, **ajax)
        remark = WorkTask.objects.get(estimate=self.task, kind='REMARK')
        link = reverse('planning:task_detail', args=[remark.pk])
        self.assertIn(link, created.json()['review']['remarks_html'])
        service.review_work(self.estimator, self.task, self.simple.pk, True)

        self.client.force_login(self.catalogue_admin)
        page = self.client.get(url)
        self.assertEqual(page.context['checked_count'], page.context['total_count'])
        self.assertContains(page, f'href="{link}"')
        self.assertContains(page, 'disabled title="Сначала закройте замечания по ценам"', count=2)
        self.assertIn(self.planner.full_name, page.context['remarks_html'])
        blocked = self.client.post(url, {'action': 'approve'}, **ajax)
        self.assertEqual(blocked.status_code, 400)
        self.assertIn(link, blocked.json()['remarks_html'])

        task_services.discussion_action(self.planner, remark, 'resolve', 'Сверено')
        self.client.force_login(self.estimator)
        waiting = self.client.get(url, {'live': '1'}).json()['review']
        self.assertIn('Принять и закрыть', waiting['remarks_html'])
        task_services.discussion_action(self.estimator, remark, 'accept')
        self.assertEqual(self.client.get(url, {'live': '1'}).json()['review']['remarks_html'], '')
        self.assertEqual(self.client.post(url, {'action': 'approve'}, **ajax).json()['review']['task_status'], 'APPROVED')

    def test_reassigned_estimator_sees_count_without_private_task_details(self):
        self.prepare()
        remark = task_services.create_remark(
            self.estimator, self.task, self.planner, 'Уточнить <смету>', 'Проверить цену',
            work_id=self.simple.pk,
        )
        self.client.force_login(self.estimator)
        url = reverse('planning:estimate_review_detail', args=[self.task.pk])
        self.assertContains(self.client.get(url), 'Уточнить &lt;смету&gt;')
        service.assign(self.planner, self.version, self.other)
        self.client.force_login(self.other)
        html = self.client.get(url, {'live': '1'}).json()['review']['remarks_html']
        self.assertIn('Недоступных вам замечаний по ценам — 1', html)
        self.assertNotIn(reverse('planning:task_detail', args=[remark.pk]), html)
        self.assertNotIn('Уточнить', html)

    def test_unpriced_works_resolve_catalogue_revisions_in_two_queries(self):
        from apps.works.models import ProjectWork
        start = date(2026, 1, 1)
        ids = []
        for number in range(4):
            for price in (0, 100 + number):
                work = ProjectWork.objects.create(
                    company=self.company, section=self.simple.section,
                    name=f"Work {number}" if not price else f"WORK   {number}",
                    unit="m", unit_price=price,
                )
                if not price:
                    ids.append(work.pk)
        works = list(ProjectWork.objects.filter(pk__in=ids).prefetch_related("price_history"))
        expected = [service.price_for_review(work, start) for work in works]
        with self.assertNumQueries(2):
            revisions = service.review_revisions(works, start)
            actual = [service.price_for_review(work, start, revisions=revisions) for work in works]
        self.assertEqual(actual, expected)
        self.assertEqual({row[0] for row in actual}, {100, 101, 102, 103})

    def test_review_rows_match_saved_signature_until_month_changes(self):
        from .estimate_review_views import review_rows

        self.prepare()
        service.review_work(self.estimator, self.task, self.simple.pk, True)
        self.task.refresh_from_db()
        works, _, _ = review_rows(self.task, self.version)
        self.assertTrue(works[0].review_valid)
        self.version.work_allocations.filter(month=date(2026, 2, 1)).update(quantity=201)
        works, _, _ = review_rows(self.task, self.version)
        self.assertFalse(works[0].review_valid)

    def test_parallel_approval_and_final_gate(self):
        self.prepare()
        self.version=GlobalPlanService.transition(self.version,self.planner,'submit')
        self.version=GlobalPlanService.transition(
            self.version,self.approvers['PRODUCTION_HEAD'],'approve_production')
        review=self.version.review_rounds.get()
        self.assertTrue(review.decisions.filter(section='PRODUCTION',action='APPROVE').exists())
        with self.assertRaises(ValidationError):GlobalPlanService.transition(self.version,self.approvers['CEO'],'approve')
        self.checked()
        for section,_label,role,action in DEPARTMENTS:
            if section!='PRODUCTION':
                actor=self.manager if section=='PROJECT' else self.approvers[role]
                self.version=GlobalPlanService.transition(self.version,actor,action)
        self.assertTrue(GlobalPlanDecision.objects.filter(review__version=self.version,section='ESTIMATE',action='APPROVE').exists())
        approved=GlobalPlanService.transition(self.version,self.approvers['CEO'],'approve')
        self.assertEqual(approved.status,'APPROVED')

    def test_late_price_check_refreshes_submitted_snapshot_and_keeps_service_decisions(self):
        self.prepare();self.version=GlobalPlanService.transition(self.version,self.planner,'submit')
        self.version=GlobalPlanService.transition(
            self.version,self.approvers['PRODUCTION_HEAD'],'approve_production')
        review=self.version.review_rounds.get();frozen=review.snapshot
        with patch('django.utils.timezone.localdate',return_value=date(2026,1,1)):
            service.change(self.estimator,self.task,self.simple.pk,price=Decimal('12.50'),effective_from=date(2026,1,1),reason='Проверка сметы')
        for wid in service.work_ids(self.version):service.review_work(self.estimator,self.task,wid,True)
        service.finish(self.estimator,self.task,True)
        self.version.refresh_from_db();review.refresh_from_db()
        self.assertEqual(self.version.status,'SUBMITTED')
        self.assertNotEqual(review.snapshot,frozen)
        self.assertEqual(review.snapshot,self.version.snapshot)
        spec=next(row for row in review.snapshot['works'] if row['id']==self.simple.pk)
        self.assertTrue(any(Decimal(row['price'])==Decimal('12.50') for row in spec['revenue_prices']))
        self.assertTrue(review.decisions.filter(section='PRODUCTION',action='APPROVE').exists())
        self.assertTrue(review.decisions.filter(section='ESTIMATE',action='APPROVE').exists())
        self.assertEqual(self.simple.price_history.order_by('-pk').first().price,Decimal('12.50'))
        self.assertEqual(self.task.events.filter(action='CHANGE').count(),1)

    def test_scope_and_rejection_and_invalidated_signature(self):
        self.prepare()
        with self.assertRaises(PermissionDenied):service.review_work(self.other,self.task,self.simple.pk,True)
        with self.assertRaises(PermissionDenied):service.change(self.estimator,self.task,self.composite.pk,name='No')
        service.review_work(self.estimator,self.task,self.simple.pk,False,'Используйте старую работу из справочника')
        with self.assertRaises(ValidationError):service.finish(self.estimator,self.task,True)
        self.checked();service.require_approved(self.version)
        row=self.version.work_allocations.first();row.quantity+=1;row.save()
        with self.assertRaises(ValidationError):service.require_approved(self.version)

    def test_ui_and_estimator_cannot_change_planning_or_assign_self(self):
        self.prepare();self.client.force_login(self.estimator)
        inbox=self.task.work_tasks.get(kind='ESTIMATE')
        task_url=reverse('planning:task_detail',args=[inbox.pk])
        self.assertNotContains(self.client.get(task_url),'Взять в работу')
        self.assertRedirects(self.client.post(task_url,{'action':'open'}),
            reverse('planning:estimate_review_detail',args=[self.task.pk]))
        inbox.refresh_from_db();self.assertIsNotNone(inbox.started_at)
        page = self.client.get(reverse('planning:estimate_review_detail',args=[self.task.pk]))
        self.assertContains(page, 'Подтвердить цену')
        self.assertContains(page, 'Нужна проверка')
        self.assertEqual(self.client.get(reverse('planning:workspace_edit',args=[self.version.pk])).status_code,200)
        self.assertEqual(self.client.post(reverse('planning:workspace_edit',args=[self.version.pk]),{}).status_code,403)
        self.assertEqual(self.client.post(reverse('planning:estimate_review_assign',args=['gpr',self.version.pk]),{'estimator':self.estimator.pk}).status_code,403)

    def test_review_list_hides_closed_checks_in_history(self):
        self.prepare();closed=self.checked()
        current=service.assign(self.planner,self.version,self.estimator)
        self.client.force_login(self.estimator)
        url=reverse('planning:estimate_review_list')
        active=self.client.get(url)
        self.assertEqual(list(active.context['tasks'].values_list('pk',flat=True)),[current.pk])
        self.assertEqual((active.context['active_count'],active.context['history_count']),(1,1))
        history=self.client.get(url+'?status=history')
        self.assertEqual(list(history.context['tasks'].values_list('pk',flat=True)),[closed.pk])
        self.assertContains(history,'История · 1')

    def test_planner_can_resend_estimator_email_from_review_pages(self):
        self.prepare()
        inbox=self.task.work_tasks.get(kind='ESTIMATE')
        TaskEmailNotice.objects.filter(task=inbox).update(
            status='SENT',sent_at=None,delivered_to=['previous@example.org'])
        self.client.force_login(self.planner)
        list_url=reverse('planning:estimate_review_list')
        detail_url=reverse('planning:estimate_review_detail',args=[self.task.pk])
        self.assertContains(self.client.get(list_url),'Отправить повторно')
        self.assertContains(self.client.get(detail_url),'Повторно отправить письмо сметчику')

        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response=self.client.post(detail_url,{'action':'resend_email'})
        self.assertRedirects(response,detail_url)
        notice=TaskEmailNotice.objects.get(task=inbox)
        self.assertEqual((notice.status,notice.delivered_to),('PENDING',[]))
        self.assertEqual(len(callbacks),1)
        self.assertTrue(inbox.events.filter(
            action='Запрошена повторная отправка письма',actor=self.planner).exists())

        self.client.force_login(self.estimator)
        self.assertNotContains(self.client.get(detail_url),'Повторно отправить письмо сметчику')
        self.assertEqual(self.client.post(detail_url,{'action':'resend_email'}).status_code,403)

    def test_admin_reassigns_open_estimator_check_from_review_page(self):
        self.prepare()
        inbox=self.task.work_tasks.get(kind='ESTIMATE')
        notice=TaskEmailNotice.objects.get(task=inbox)
        notice.status='SENT';notice.save(update_fields=['status'])
        old_task_id=self.task.pk
        self.client.force_login(self.catalogue_admin)
        detail_url=reverse('planning:estimate_review_detail',args=[self.task.pk])
        page=self.client.get(detail_url)
        self.assertContains(page,'Ответственный сметчик')
        self.assertContains(page,'Сменить сметчика')

        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response=self.client.post(detail_url,{
                'action':'reassign_estimator','estimator':self.other.pk,
            })
        self.assertRedirects(response,detail_url)
        self.task.refresh_from_db();inbox.refresh_from_db();notice.refresh_from_db()
        self.assertEqual(self.task.pk,old_task_id)
        self.assertEqual(self.task.assigned_to,self.other)
        self.assertEqual(inbox.assigned_to,self.other)
        self.assertIsNone(inbox.started_at)
        self.assertEqual(notice.intended_user,self.other)
        self.assertEqual(notice.status,'PENDING')
        self.assertEqual(len(callbacks),1)
        self.assertTrue(self.task.events.filter(action='REASSIGN',actor=self.catalogue_admin).exists())

        self.client.force_login(self.estimator)
        self.assertEqual(self.client.get(detail_url).status_code,404)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(detail_url).status_code,200)
        self.assertNotContains(self.client.get(detail_url),'Сменить сметчика')

    def test_estimator_head_completes_another_estimators_review(self):
        self.prepare();detail_url=reverse('planning:estimate_review_detail',args=[self.task.pk])
        self.client.force_login(self.estimator_head)
        self.assertContains(self.client.get(reverse('planning:estimate_review_list')),str(self.version))
        page=self.client.get(detail_url)
        self.assertContains(page,'Вы выполняете проверку как руководитель сметчиков')
        self.assertContains(page,'Завершить проверку цен')
        self.assertContains(page,reverse('works:work_detail',args=[self.simple.pk]))
        self.assertContains(page,'Открыть карточку работы')
        self.assertEqual(self.client.get(reverse('works:work_detail',args=[self.simple.pk])).status_code,200)
        response=self.client.post(detail_url,{'action':'work_approve','work_id':self.simple.pk})
        self.assertRedirects(response,detail_url)
        self.task.refresh_from_db();self.assertTrue(self.task.decisions[str(self.simple.pk)]['approved'])
        response=self.client.post(detail_url,{'action':'approve','comment':'Проверено руководителем'})
        self.assertRedirects(response,detail_url)
        self.task.refresh_from_db();self.assertEqual(self.task.status,'APPROVED')
        self.assertTrue(self.task.events.filter(actor=self.estimator_head,action='APPROVED').exists())
        self.version=GlobalPlanService.transition(self.version,self.planner,'submit')
        decision=self.version.review_rounds.get().decisions.get(section='ESTIMATE',action='APPROVE')
        self.assertEqual((decision.actor,decision.actor_role),(self.estimator_head,'ESTIMATOR_HEAD'))

    def test_estimator_head_reassigns_review_and_sees_its_inbox_task(self):
        from .task_services import visible,is_executor
        self.prepare();inbox=self.task.work_tasks.get(kind='ESTIMATE')
        notice=TaskEmailNotice.objects.get(task=inbox);notice.status='SENT';notice.save(update_fields=['status'])
        self.assertIn(inbox,list(visible(self.estimator_head)))
        self.assertTrue(is_executor(self.estimator_head,inbox))
        self.client.force_login(self.estimator_head)
        detail_url=reverse('planning:estimate_review_detail',args=[self.task.pk])
        self.assertContains(self.client.get(detail_url),'Сменить сметчика')
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response=self.client.post(detail_url,{'action':'reassign_estimator','estimator':self.other.pk})
        self.assertRedirects(response,detail_url)
        self.task.refresh_from_db();inbox.refresh_from_db();notice.refresh_from_db()
        self.assertEqual(self.task.assigned_to,self.other)
        self.assertEqual(inbox.assigned_to,self.other)
        self.assertEqual((notice.intended_user,notice.status),(self.other,'PENDING'))
        self.assertEqual(len(callbacks),1)
        self.assertTrue(self.task.events.filter(actor=self.estimator_head,action='REASSIGN').exists())
        self.assertContains(self.client.get(detail_url),'Вы выполняете проверку как руководитель сметчиков')

    def test_only_admin_can_delete_open_estimator_check_from_list(self):
        self.prepare()
        review_id=self.task.pk
        inbox=self.task.work_tasks.get(kind='ESTIMATE')
        notice=TaskEmailNotice.objects.get(task=inbox)
        list_url=reverse('planning:estimate_review_list')

        self.client.force_login(self.planner)
        self.assertNotContains(self.client.get(list_url),'Удалить задание')
        self.assertEqual(self.client.post(list_url,{
            'action':'delete_review','review_id':review_id,
        }).status_code,403)

        self.client.force_login(self.catalogue_admin)
        self.assertContains(self.client.get(list_url),'Удалить задание')
        response=self.client.post(list_url,{
            'action':'delete_review','review_id':review_id,
        },follow=True)
        self.assertRedirects(response,list_url)
        self.assertContains(response,'Задание проверки сметчика удалено')
        self.assertFalse(self.version.estimate_reviews.filter(pk=review_id).exists())
        self.assertFalse(WorkTask.objects.filter(pk=inbox.pk).exists())
        self.assertFalse(TaskEmailNotice.objects.filter(pk=notice.pk).exists())
        self.assertTrue(type(self.version).objects.filter(pk=self.version.pk).exists())

    def test_replace_duplicate_preserves_monthly_quantities(self):
        from apps.works.models import ProjectWork
        from .models import WorkMonthAllocation
        self.prepare()
        duplicate=ProjectWork.objects.create(company=self.company,section=self.simple.section,name='Existing catalog work',unit=self.simple.unit,unit_price=10,load_profile=self.simple.load_profile)
        WorkMonthAllocation.objects.create(company=self.company,version=self.version,work=duplicate,month=fixtures.JAN,quantity=50)
        service.replace_work(self.catalogue_admin,self.task,self.simple.pk,duplicate.pk)
        self.assertFalse(self.version.work_allocations.filter(work=self.simple).exists())
        self.assertEqual(self.version.work_allocations.get(work=duplicate,month=fixtures.JAN).quantity,350)
        self.assertEqual(sum(self.version.work_allocations.values_list('quantity',flat=True)),1050)
        self.assertTrue(self.simple.__class__.objects.filter(pk=self.simple.pk).exists())
