from datetime import date
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from django.core.exceptions import ValidationError,PermissionDenied
from . import test_daily_schedule as fixtures,daily_schedule as daily
from .approval_test_helpers import estimator_check
from .daily_schedule_approval import transition,requires_approval
from .task_services import sync_company
from .models import WorkTask,DailyScheduleReview,TaskEmailNotice
from core.plan_approval import DEPARTMENTS


class SmgHandoffTests(TestCase):
    setUpTestData=classmethod(fixtures.DailyScheduleTests.setUpTestData.__func__)
    prepare=fixtures.DailyScheduleTests.prepare
    values=fixtures.DailyScheduleTests.values

    def checked(self,amount=100):
        self.prepare()
        daily.save_entry(self.planner,self.entry,self.values(self.entry,amount),0)
        return estimator_check(self.schedule,self.planner)

    def test_update_applies_legacy_approved_smg_and_closes_apply_task(self):
        from django.apps import apps as django_apps
        from importlib import import_module
        self.prepare()
        type(self.schedule).objects.filter(pk=self.schedule.pk).update(status='APPROVED')
        task=WorkTask.objects.create(
            company=self.company,key=f'smg-apply:{self.schedule.pk}:legacy',
            kind='SUBMISSION',title='Применить согласованный дневной СМГ',
            status='OPEN',schedule=self.schedule)

        migration=import_module(
            'apps.planning.migrations.0068_auto_apply_approved_smg')
        migration.auto_apply_approved_smg(django_apps,None)

        self.schedule.refresh_from_db();task.refresh_from_db()
        self.assertEqual(self.schedule.status,'APPLIED')
        self.assertEqual(task.status,'DONE')

    def test_equal_month_totals_still_need_planner_launch_and_department_approval(self):
        self.checked()
        self.assertTrue(requires_approval(self.schedule))
        task=WorkTask.objects.get(kind='SUBMISSION')
        self.assertEqual(task.assigned_to_id,self.planner.pk)
        self.assertIn('согласование',task.title)
        self.assertFalse(WorkTask.objects.filter(schedule=self.schedule,kind='APPROVAL').exists())
        with self.assertRaises(PermissionDenied):daily.activate(self.planner,self.schedule)
        self.client.force_login(self.planner)
        response=self.client.post(reverse('planning:task_detail',args=[task.pk]),{'action':'launch'})
        self.assertEqual(response.status_code,302)
        self.schedule.refresh_from_db();self.assertEqual(self.schedule.status,'SUBMITTED')
        task.refresh_from_db();self.assertEqual(task.status,'DONE')
        self.assertEqual(DailyScheduleReview.objects.count(),1)
        for role,action in [('MANAGER','approve_project'),('PRODUCTION_HEAD','approve_production'),('HR_HEAD','approve_hr'),('TECH_HEAD','approve_tech'),('RMM_SERVICE','approve_rmm'),('SECURITY_HEAD','approve_security'),('SBO_HEAD','approve_sbo'),('CEO','approve')]:self.schedule=transition(self.approvers[role],self.schedule,action)
        self.assertEqual(daily.activate(self.schedule.preparation.manager,self.schedule).status,'APPLIED')

    def test_assigned_site_chief_can_approve_from_plan_page(self):
        self.checked()
        from apps.accounts.models import ApprovalAssignment,Role,User
        site_chief=User.objects.create_user(
            username='smg-site-chief-http',company=self.company,
            role=Role.objects.get(code='SITE_CHIEF'))
        ApprovalAssignment.objects.filter(
            company=self.company,process='SMG',stage_code='PROJECT').delete()
        ApprovalAssignment.objects.create(
            company=self.company,process='SMG',stage_code='PROJECT',user=site_chief)
        self.schedule=transition(self.planner,self.schedule,'submit')

        self.client.force_login(site_chief)
        detail=reverse('planning:daily_schedule_detail',args=[self.schedule.pk])
        self.assertContains(self.client.get(detail),'Согласовать: Руководитель проекта / начальник участка')
        response=self.client.post(
            reverse('planning:daily_schedule_apply',args=[self.schedule.pk]),
            {'action':'approve_project'},follow=True)

        self.assertEqual(response.status_code,200)
        decision=self.schedule.approval_reviews.get().decisions.get(section='PROJECT')
        self.assertEqual(decision.actor,site_chief)

    def test_rmm_receives_smg_task_and_can_approve_its_section(self):
        self.checked();self.schedule=transition(self.planner,self.schedule,'submit')
        review=self.schedule.approval_reviews.get();rmm=self.approvers['RMM_SERVICE']
        task=WorkTask.objects.get(schedule_review=review,target_role='RMM_SERVICE',status='OPEN')
        self.assertEqual(task.assigned_to,rmm)
        self.client.force_login(rmm)
        response=self.client.get(reverse('planning:daily_schedule_detail',args=[self.schedule.pk]))
        action=next(item for item in response.context['smg_actions'] if item['action']=='approve_rmm')
        self.assertTrue(action['allowed'])
        self.assertEqual(self.client.post(
            reverse('planning:daily_schedule_apply',args=[self.schedule.pk]),
            {'action':'approve_rmm','comment':'РММ согласовано'},
        ).status_code,302)
        decision=review.decisions.get(section='RMM',action='APPROVE')
        self.assertEqual((decision.actor,decision.actor_role),(rmm,'RMM_SERVICE'))
        task.refresh_from_db();self.assertEqual(task.status,'DONE')

    def test_approver_cannot_return_smg_after_approving_own_section(self):
        self.checked();self.schedule=transition(self.planner,self.schedule,'submit')
        rmm=self.approvers['RMM_SERVICE'];self.schedule=transition(rmm,self.schedule,'approve_rmm','РММ согласовано')
        self.client.force_login(rmm);url=reverse('planning:daily_schedule_detail',args=[self.schedule.pk])
        page=self.client.get(url);self.assertFalse(page.context['smg_return_allowed'])
        self.assertNotContains(page,'Причина возврата СМГ')
        with self.assertRaisesMessage(ValidationError,'Ваш этап уже согласован'):
            transition(rmm,self.schedule,'reject','План согласован')
        self.schedule.refresh_from_db();self.assertEqual(self.schedule.status,'SUBMITTED')
        review=self.schedule.approval_reviews.get()
        self.assertFalse(review.decisions.filter(section='RMM',action='REJECT').exists())

    def test_services_can_approve_before_late_estimator_prices_and_ceo_waits(self):
        self.prepare()
        daily.save_entry(self.planner,self.entry,self.values(self.entry,120),0)
        from apps.accounts.models import User,Role
        from . import preparation,estimate_review
        estimator=User.objects.create_user(
            username='late-smg-estimator',company=self.company,role=Role.objects.get(code='ESTIMATOR'))
        preparation.handoff(self.planner,self.schedule,self.manager,estimator)
        preparation.ready(self.manager,self.schedule)
        task=self.schedule.estimate_reviews.get()
        self.schedule=transition(self.planner,self.schedule,'submit')
        review=self.schedule.approval_reviews.get();frozen=review.snapshot
        for _section,_label,role,action in DEPARTMENTS:
            self.schedule=transition(self.approvers[role],self.schedule,action)
        self.assertFalse(WorkTask.objects.filter(
            schedule_review=review,target_role='CEO',status='OPEN').exists())
        with self.assertRaises(ValidationError):
            transition(self.approvers['CEO'],self.schedule,'approve')

        with patch('django.utils.timezone.localdate',return_value=date(2026,1,1)):
            estimate_review.change(
                estimator,task,self.simple.pk,price=Decimal('12.50'),
                effective_from=date(2026,1,1),reason='Финальная цена СМГ')
        for work_id in estimate_review.work_ids(self.schedule):
            estimate_review.review_work(estimator,task,work_id,True)
        estimate_review.finish(estimator,task,True)

        self.schedule.refresh_from_db();review.refresh_from_db()
        self.assertEqual(self.schedule.status,'SUBMITTED')
        self.assertNotEqual(review.snapshot,frozen)
        self.assertEqual(review.decisions.filter(action='APPROVE').count(),len(DEPARTMENTS))
        work=next(row['metadata'] for row in review.snapshot if row['kind']=='work')
        self.assertTrue(any(Decimal(row['price'])==Decimal('12.50') for row in work['revenue_prices']))
        self.assertTrue(WorkTask.objects.filter(
            schedule_review=review,target_role='CEO',status='OPEN').exists())
        self.schedule=transition(self.approvers['CEO'],self.schedule,'approve')
        self.assertEqual(self.schedule.status,'APPLIED')

    def test_admin_can_approve_before_late_estimator_and_smg_prices_arrive_later(self):
        self.prepare()
        daily.save_entry(self.planner,self.entry,self.values(self.entry,120),0)
        from apps.accounts.models import User,Role
        from . import preparation,estimate_review
        estimator=User.objects.create_user(
            username='admin-override-smg-estimator',company=self.company,role=Role.objects.get(code='ESTIMATOR'))
        admin=User.objects.create_user(
            username='admin-override-smg',company=self.company,role=Role.objects.get(code='ADMIN'))
        preparation.handoff(self.planner,self.schedule,self.manager,estimator)
        preparation.ready(self.manager,self.schedule)
        estimate=self.schedule.estimate_reviews.get()
        self.schedule=transition(self.planner,self.schedule,'submit')
        review=self.schedule.approval_reviews.get()
        from .approval_route import assignees
        for section,_label,role,action in DEPARTMENTS:
            self.schedule=transition(assignees(self.schedule,section,role)[0],self.schedule,action)
        with self.assertRaises(ValidationError):
            transition(self.approvers['CEO'],self.schedule,'approve')
        self.client.force_login(admin)
        page=self.client.get(reverse('planning:daily_schedule_detail',args=[self.schedule.pk]))
        self.assertTrue(page.context['smg_admin_price_override'])
        self.schedule=transition(admin,self.schedule,'approve')
        frozen=review.snapshot
        self.assertEqual(self.schedule.status,'APPLIED')

        # Administrative approval must not close the still-pending price task.
        sync_company(self.company)
        inbox=estimate.work_tasks.filter(kind='ESTIMATE').order_by('-pk').first()
        self.assertEqual(inbox.status,'OPEN')
        self.client.force_login(admin)
        review_list=self.client.get(reverse('planning:estimate_review_list'))
        self.assertContains(review_list,'Сменить сметчика')
        self.assertContains(review_list,'Отправить повторно')
        review_detail=self.client.get(reverse('planning:estimate_review_detail',args=[estimate.pk]))
        self.assertTrue(review_detail.context['can_review'])
        self.assertContains(review_detail,'Сохранить цены')
        self.assertContains(review_detail,'Завершить проверку цен')
        self.assertContains(review_detail,'Сменить сметчика')
        self.assertContains(review_detail,'Повторно отправить письмо сметчику')
        TaskEmailNotice.objects.filter(task=inbox).update(status='SENT')
        replacement=User.objects.create_user(
            username='admin-override-smg-replacement',company=self.company,
            role=Role.objects.get(code='ESTIMATOR'))
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response=self.client.post(reverse('planning:estimate_review_detail',args=[estimate.pk]),{
                'action':'reassign_estimator','estimator':replacement.pk,
            })
        self.assertRedirects(response,reverse('planning:estimate_review_detail',args=[estimate.pk]))
        estimate.refresh_from_db();inbox.refresh_from_db()
        self.assertEqual(estimate.assigned_to,replacement)
        self.assertEqual(inbox.assigned_to,replacement)
        self.assertEqual(len(callbacks),1)
        estimator=replacement
        self.client.force_login(estimator)
        estimator_page=self.client.get(reverse('planning:estimate_review_detail',args=[estimate.pk]))
        self.assertTrue(estimator_page.context['can_review'])
        self.assertContains(estimator_page,'Сохранить цены')
        self.assertContains(estimator_page,'Завершить проверку цен')

        with patch('django.utils.timezone.localdate',return_value=date(2026,1,1)):
            estimate_review.change(
                estimator,estimate,self.simple.pk,price=Decimal('22.50'),
                effective_from=date(2026,1,1),reason='Финальная цена СМГ после утверждения')
        for work_id in estimate_review.work_ids(self.schedule):
            estimate_review.review_work(estimator,estimate,work_id,True)
        estimate_review.finish(estimator,estimate,True)

        self.schedule.refresh_from_db();review.refresh_from_db()
        self.assertEqual(self.schedule.status,'APPLIED')
        self.assertNotEqual(review.snapshot,frozen)
        work=next(row['metadata'] for row in review.snapshot if row['kind']=='work')
        self.assertTrue(any(Decimal(row['price'])==Decimal('22.50') for row in work['revenue_prices']))

    def test_deviation_is_applied_immediately_after_final_approval(self):
        self.checked(120)
        with self.assertRaises(PermissionDenied):daily.activate(self.planner,self.schedule)
        launch=WorkTask.objects.get(kind='SUBMISSION')
        self.client.force_login(self.planner)
        self.client.post(reverse('planning:task_detail',args=[launch.pk]),{'action':'launch'})
        self.schedule.refresh_from_db();self.assertEqual(self.schedule.status,'SUBMITTED')
        launch.refresh_from_db();self.assertEqual(launch.status,'DONE')
        self.assertEqual(WorkTask.objects.filter(schedule=self.schedule,kind='APPROVAL',status='OPEN').count(),7)
        self.assertFalse(WorkTask.objects.filter(schedule=self.schedule,target_role='CEO').exists())
        with self.assertRaises(ValidationError):transition(self.approvers['CEO'],self.schedule,'approve')
        with self.assertRaises(PermissionDenied):daily.save_entry(self.planner,self.entry,self.values(self.entry),1)
        frozen=self.schedule.approval_reviews.get().snapshot
        for role in ['MANAGER','PRODUCTION_HEAD','HR_HEAD','TECH_HEAD','RMM_SERVICE','SECURITY_HEAD','SBO_HEAD','CEO']:
            task=WorkTask.objects.get(schedule=self.schedule,kind='APPROVAL',target_role=role,status='OPEN')
            self.client.force_login(self.approvers[role])
            self.assertEqual(self.client.post(reverse('planning:task_detail',args=[task.pk]),{'action':'approve'}).status_code,302)
        self.schedule.refresh_from_db();self.assertEqual(self.schedule.status,'APPLIED')
        self.assertEqual(self.schedule.approval_reviews.get().snapshot,frozen)
        self.assertFalse(WorkTask.objects.filter(
            schedule=self.schedule,kind='SUBMISSION',status='OPEN').exists())
        self.source.refresh_from_db();self.assertEqual(self.source.snapshot,self.original)

    def test_existing_checked_schedule_keeps_planner_task_when_estimate_becomes_stale(self):
        self.checked()
        WorkTask.objects.filter(kind='SUBMISSION').delete()
        sync_company(self.company);sync_company(self.company)
        task=WorkTask.objects.get(kind='SUBMISSION')
        self.entry.refresh_from_db()
        daily.save_entry(self.planner,self.entry,self.values(self.entry,125),self.entry.revision)
        sync_company(self.company)
        task.refresh_from_db();self.assertEqual(task.status,'OPEN')
        from . import preparation
        preparation.ready(self.schedule.preparation.manager,self.schedule)
        self.assertEqual(transition(self.planner,self.schedule,'submit').status,'SUBMITTED')

    def test_pre_scope_estimator_check_is_preserved_for_backfill(self):
        from apps.works.models import ProjectWork
        from .models import DailyScheduleEntry
        from . import estimate_review
        self.prepare()
        old=ProjectWork.objects.create(company=self.company,section=self.simple.section,name='Old empty history',unit='m')
        DailyScheduleEntry.objects.create(schedule=self.schedule,key=f'work:{old.pk}',kind='work',label=old.name,metadata={'id':old.pk},rows=[],original=[])
        check=estimator_check(self.schedule,self.planner)
        check.fingerprint=estimate_review.signature(self.schedule,legacy=True);check.save(update_fields=['fingerprint'])
        WorkTask.objects.filter(kind='SUBMISSION').delete()
        sync_company(self.company)
        self.assertEqual(WorkTask.objects.filter(kind='SUBMISSION',status='OPEN').count(),1)
        self.assertEqual(transition(self.planner,self.schedule,'submit').status,'SUBMITTED')

    def test_handoff_stays_with_planner_when_admin_assigned_check(self):
        from apps.accounts.models import User,Role
        check=self.checked()
        admin=User.objects.create_user(username='handoff-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        check.created_by=admin;check.save(update_fields=['created_by'])
        WorkTask.objects.filter(kind='SUBMISSION').delete()
        sync_company(self.company)
        self.assertEqual(WorkTask.objects.get(kind='SUBMISSION').assigned_to_id,self.planner.pk)

    def test_rejection_preserves_round_and_allows_parallel_estimator_recheck(self):
        self.checked(120)
        self.schedule=transition(self.planner,self.schedule,'submit')
        review=self.schedule.approval_reviews.get();frozen=review.snapshot
        self.schedule=transition(self.approvers['PRODUCTION_HEAD'],self.schedule,'reject','Исправить объем')
        self.assertEqual(self.schedule.status,'SUBMITTED')
        from apps.accounts.approval_routes import current_instance
        self.assertEqual(current_instance(self.schedule,'SMG').status,'ACTIVE')
        self.assertTrue(WorkTask.objects.filter(schedule=self.schedule,kind='APPROVAL',status='OPEN').exists())
        self.client.force_login(self.planner)
        response=self.client.get(reverse('planning:daily_schedule_detail',args=[self.schedule.pk]))
        self.assertContains(response,'возвращено')
        self.assertContains(response,'Исправить объем')
        for index,(role,action) in enumerate([
                ('MANAGER','approve_project'),('HR_HEAD','approve_hr'),
                ('TECH_HEAD','approve_tech'),('RMM_SERVICE','approve_rmm'),
                ('SECURITY_HEAD','approve_security'),('SBO_HEAD','approve_sbo')]):
            self.schedule=transition(self.approvers[role],self.schedule,action)
            self.assertEqual(self.schedule.status,'DRAFT' if index==5 else 'SUBMITTED')
        self.assertFalse(WorkTask.objects.filter(schedule=self.schedule,kind='APPROVAL',status='OPEN').exists())
        self.assertEqual(current_instance(self.schedule,'SMG').status,'RETURNED')
        self.client.force_login(self.planner)
        response=self.client.get(reverse('planning:daily_schedule_detail',args=[self.schedule.pk]))
        self.assertContains(response,'data-approval-tab="history"')
        self.assertContains(response,'id="smg-approval-history"')
        html=response.content.decode()
        current_tab=html.split('data-approval-tab="current"',1)[0].rsplit('<button',1)[1]
        history_panel=html.split('id="smg-approval-history"',1)[1].split('>',1)[0]
        self.assertIn('active',current_tab);self.assertIn('aria-selected="true"',current_tab)
        self.assertIn('hidden',history_panel)
        self.assertContains(response,'Последний возврат')
        self.assertContains(response,'Исправить объем')
        self.assertEqual(response.context['smg_latest_rejection'].actor,self.approvers['PRODUCTION_HEAD'])
        review.refresh_from_db();self.assertEqual(review.snapshot,frozen)
        from . import estimate_review
        estimator=self.schedule.estimate_reviews.order_by('-pk').first().assigned_to
        estimate_task=estimate_review.assign(self.planner,self.schedule,estimator)
        self.schedule=transition(self.planner,self.schedule,'submit')
        self.assertEqual(self.schedule.status,'SUBMITTED')
        self.assertFalse(estimate_review.check_valid(self.schedule,estimate_task))
        for work_id in estimate_review.work_ids(self.schedule):
            estimate_review.review_work(estimator,estimate_task,work_id,True)
        estimate_task=estimate_review.finish(estimator,estimate_task,True)
        self.assertTrue(estimate_review.check_valid(self.schedule,estimate_task))

    def test_admin_can_handoff_and_confirm_resources_in_the_main_header(self):
        from apps.accounts.models import User,Role
        self.prepare()
        admin=User.objects.create_user(username='smg-stage-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        from . import preparation
        estimator=User.objects.create_user(username='smg-stage-estimator',company=self.company,role=Role.objects.get(code='ESTIMATOR'))
        preparation.handoff(self.planner,self.schedule,self.manager,estimator)
        self.client.force_login(admin)
        response=self.client.get(reverse('planning:daily_schedule_detail',args=[self.schedule.pk]))
        html=response.content.decode();header=html.split('aria-label="Действия СМГ"',1)[1].split('</nav>',1)[0]
        self.assertIn('data-smg-open-handoff',header);self.assertIn('Ресурсная часть готова',header)
        self.assertNotIn('data-smg-open-handoff',html.split('id="smg-more-actions"',1)[1].split('</div>',1)[0])
