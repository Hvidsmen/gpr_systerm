from copy import deepcopy
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client,TestCase
from django.urls import reverse
from apps.accounts.models import User, Role, Company
from .models import GlobalPlanVersion, GlobalPlanReview, GlobalPlanDecision, WorkMonthAllocation, WorkTask
from . import test_workspace as fixtures
from .test_workspace import JAN, FEB
from .approval_test_helpers import departments, estimator_check
from .approval_workflow import current_review, baseline_snapshot
from .global_services import GlobalPlanService
from .workspace_services import WorkspaceService, build_workspace_snapshot
from .deletion import delete_workspace, delete_version


class ApprovalWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(username='approval-admin', company=cls.company, role=Role.objects.get(code='ADMIN'))
        other = Company.objects.create(name='Other approval company')
        cls.foreign_ceo = User.objects.create_user(username='foreign-ceo', company=other, role=Role.objects.get(code='CEO'))

    create = fixtures.WorkspaceTests.create
    approve = fixtures.WorkspaceTests.approve

    def submit(self):
        version=self.create().baseline_version
        estimator_check(version,self.planner)
        return GlobalPlanService.transition(version, self.planner, 'submit')

    def test_admin_must_explicitly_choose_absent_person_on_new_launch(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.accounts.models import ZupTimesheetEntry
        from apps.resources.models import Employee
        from .approval_route import preview, freeze
        from .preparation import record

        version = self.create().baseline_version
        estimator_check(version, self.planner)
        saved = freeze(version)
        hr = self.approvers['HR_HEAD']
        self.assertIn(hr.pk, saved['HR'])
        employee = Employee.objects.create(company=self.company, last_name='Фролова')
        hr.timesheet_employee = employee
        hr.save(update_fields=['timesheet_employee'])
        ZupTimesheetEntry.objects.create(company=self.company, employee=employee,
            date=timezone.localdate()-timedelta(days=16), source_key='ОТ', time_code='ОТ')
        for user in (self.admin, self.planner):
            row = next(r for r in preview(version, user) if r['code'] == 'HR')
            option = next(c for c in row['choices'] if c['user'] == hr)
            self.assertFalse(option['selected'])
            self.assertEqual(option['disabled'], user == self.planner)
        data = {'approval_' + key: ids for key, ids in saved.items()}
        with self.assertRaises(ValidationError):
            freeze(version, self.admin)
        with self.assertRaises(ValidationError):
            freeze(version, self.planner, data)
        version = GlobalPlanService.transition(version, self.admin, 'submit', approval_data=data)
        self.assertEqual(version.status, 'SUBMITTED')
        self.assertIn(hr.pk, record(version).approval_route['HR'])

    def test_approval_list_shows_ceo_stage_before_and_after_decision(self):
        version = self.submit()
        self.client.force_login(self.admin)
        url = reverse('planning:approval_list')
        self.assertContains(self.client.get(url), 'Генеральный директор')
        self.assertContains(self.client.get(url), 'После согласования служб')
        departments(version, self.approvers)
        self.assertContains(self.client.get(url), 'Ожидает утверждения')
        GlobalPlanService.transition(version, self.approvers['CEO'], 'approve')
        self.assertContains(self.client.get(url), 'Утверждено')

    def test_seven_parallel_sections_are_required_and_independent(self):
        version = self.submit()
        for code, action in [('MANAGER','approve_project'), ('TECH_HEAD','approve_tech'), ('RMM_SERVICE','approve_rmm'), ('SECURITY_HEAD','approve_security'),('SBO_HEAD','approve_sbo'), ('PRODUCTION_HEAD','approve_production'), ('HR_HEAD','approve_hr')]:
            with self.assertRaises(ValidationError):
                GlobalPlanService.transition(version, self.approvers['CEO'], 'approve')
            version = GlobalPlanService.transition(version, self.approvers[code], action)
            self.assertEqual(version.status, 'SUBMITTED')
        version = GlobalPlanService.transition(version, self.approvers['CEO'], 'approve')
        self.assertEqual(version.status, 'APPROVED')
        self.assertEqual(version.approved_by, self.approvers['CEO'])
        self.assertEqual(current_review(version).decisions.count(), 10)

    def test_wrong_roles_cannot_approve_other_sections_or_final_plan(self):
        version = self.submit()
        for user in [self.planner, self.manager, *self.approvers.values()]:
            for code, action in [('MANAGER','approve_project'), ('TECH_HEAD','approve_tech'), ('RMM_SERVICE','approve_rmm'), ('SECURITY_HEAD','approve_security'),('SBO_HEAD','approve_sbo'), ('PRODUCTION_HEAD','approve_production'), ('HR_HEAD','approve_hr'), ('CEO','approve'), ('CEO','complete')]:
                if user == self.approvers[code]:
                    continue
                with self.subTest(user=user.username, action=action), self.assertRaises(PermissionDenied):
                    GlobalPlanService.transition(version, user, action)
        with self.assertRaises(PermissionDenied):
            GlobalPlanService.transition(version, self.foreign_ceo, 'approve')

    def test_duplicate_approval_does_not_duplicate_history(self):
        version = self.submit()
        version = GlobalPlanService.transition(version, self.approvers['HR_HEAD'], 'approve_hr')
        with self.assertRaises(ValidationError):
            GlobalPlanService.transition(version, self.approvers['HR_HEAD'], 'approve_hr')
        self.assertEqual(current_review(version).decisions.count(), 3)

    def test_configured_stage_owner_is_the_only_role_user_who_can_decide(self):
        from apps.accounts.approval_assignments import replace
        from .task_services import sync_version
        second=User.objects.create_user(username='configured-hr-approver',company=self.company,
            role=Role.objects.get(code='HR_HEAD'))
        version=self.create().baseline_version
        estimator_check(version,self.planner)
        replace(company=self.company,process='GPR',stage_code='HR',user=second,actor=self.admin,
            construction_object=version.construction_object)
        version=GlobalPlanService.transition(version,self.planner,'submit')
        sync_version(version)
        task=version.work_tasks.get(key__endswith=':HR')
        self.assertEqual(task.assigned_to,second)
        with self.assertRaises(PermissionDenied):
            GlobalPlanService.transition(version,self.approvers['HR_HEAD'],'approve_hr')
        GlobalPlanService.transition(version,second,'approve_hr')
        self.assertTrue(current_review(version).decisions.filter(section='HR',actor=second).exists())

    def test_multiple_configured_approvers_each_receive_task_and_either_may_decide(self):
        from apps.accounts.approval_assignments import add
        from .task_services import sync_version
        first=self.approvers['HR_HEAD']
        second=User.objects.create_user(username='second-configured-hr',company=self.company,
            role=Role.objects.get(code='HR_HEAD'))
        version=self.create().baseline_version
        for person in (first,second):
            add(company=self.company,process='GPR',stage_code='HR',user=person,actor=self.admin,
                construction_object=version.construction_object)
        estimator_check(version,self.planner)
        version=GlobalPlanService.transition(version,self.planner,'submit')
        sync_version(version);review=current_review(version)
        tasks=WorkTask.objects.filter(review=review,target_role='HR_HEAD',status='OPEN')
        self.assertEqual(set(tasks.values_list('assigned_to_id',flat=True)),{first.pk,second.pk})
        version=GlobalPlanService.transition(version,second,'approve_hr')
        self.assertTrue(review.decisions.filter(section='HR',actor=second).exists())
        self.assertFalse(WorkTask.objects.filter(review=review,target_role='HR_HEAD',status='OPEN').exists())

    def test_lead_and_one_keeps_hr_open_until_mandatory_vote(self):
        from apps.accounts.approval_assignments import add
        from apps.accounts.approval_routes import ensure_template, current_instance
        lead = self.approvers['HR_HEAD']
        peers = [User.objects.create_user(username=f'hr-peer-{n}', company=self.company, role=lead.role)
                 for n in range(2)]
        version = self.create().baseline_version
        for person in (lead, *peers):
            add(company=self.company, process='GPR', stage_code='HR', user=person, actor=self.admin,
                construction_object=version.construction_object)
        stage = ensure_template(self.company, 'GPR', self.admin).stages.get(code='HR')
        stage.decision_rule = 'LEAD_ONE'
        stage.lead_user = lead
        stage.save()
        estimator_check(version, self.planner)
        version = GlobalPlanService.transition(version, self.planner, 'submit')
        version = GlobalPlanService.transition(version, peers[0], 'approve_hr')
        self.assertFalse(current_review(version).decisions.filter(section='HR').exists())
        self.assertEqual(current_instance(version, 'GPR').stages.get(code='HR').status, 'PENDING')
        version = GlobalPlanService.transition(version, lead, 'approve_hr')
        self.assertTrue(current_review(version).decisions.filter(section='HR').exists())

    def test_signed_email_link_records_decision_without_portal_login(self):
        from apps.accounts.approval_assignments import replace
        from apps.accounts.approval_mail import token
        from apps.accounts.models import ApprovalNotice
        version=self.submit();owner=self.approvers['HR_HEAD']
        replace(company=self.company,process='GPR',stage_code='HR',user=owner,actor=self.admin)
        from .task_services import sync_version
        sync_version(version);task=version.work_tasks.get(key__endswith=':HR')
        notice=ApprovalNotice.objects.filter(task_id=task.pk,stage_code='HR',intended_user=owner).first()
        if notice is None:notice=ApprovalNotice.objects.create(company=self.company,process='GPR',stage_code='HR',task_id=task.pk,intended_user=owner)
        self.client.logout()
        response=Client(enforce_csrf_checks=True).post(reverse('accounts:approval_email_action',args=[token(notice,owner)]),
            {'decision':'approve','comment':'Согласовано из письма'})
        self.assertContains(response,'Решение сохранено.')
        self.assertTrue(current_review(version).decisions.filter(section='HR',actor=owner,comment='Согласовано из письма').exists())

    def test_parallel_returns_are_collected_before_whole_plan_is_returned(self):
        version = self.submit()
        review = current_review(version)
        with self.assertRaises(ValidationError):
            GlobalPlanService.transition(version, self.approvers['PRODUCTION_HEAD'], 'reject', '  ')

        version = GlobalPlanService.transition(
            version, self.approvers['PRODUCTION_HEAD'], 'reject', 'Изменить объёмы')
        self.assertEqual(version.status, 'SUBMITTED')
        from apps.accounts.approval_routes import current_instance
        self.assertEqual(current_instance(version, 'GPR').status, 'ACTIVE')
        version = GlobalPlanService.transition(
            version, self.approvers['HR_HEAD'], 'reject', 'Изменить состав')
        self.assertEqual(version.status, 'SUBMITTED')
        self.assertTrue(review.decisions.filter(section='PRODUCTION', action='REJECT').exists())
        self.assertTrue(review.decisions.filter(section='HR', action='REJECT').exists())
        self.assertTrue(WorkTask.objects.filter(review=review, status='OPEN').exists())

        approvals = [
            ('MANAGER', 'approve_project'), ('TECH_HEAD', 'approve_tech'),
            ('RMM_SERVICE', 'approve_rmm'), ('SECURITY_HEAD', 'approve_security'),
            ('SBO_HEAD', 'approve_sbo'),
        ]
        for index, (code, action) in enumerate(approvals):
            version = GlobalPlanService.transition(version, self.approvers[code], action)
            self.assertEqual(version.status, 'REJECTED' if index == len(approvals) - 1 else 'SUBMITTED')
        self.assertIn('Изменить объёмы', version.comment)
        self.assertIn('Изменить состав', version.comment)
        self.assertEqual(current_instance(version, 'GPR').status, 'RETURNED')
        self.assertFalse(WorkTask.objects.filter(review=review, status='OPEN').exists())

    def test_resubmission_email_compares_frozen_rounds_and_lists_all_returns(self):
        from django.template.loader import render_to_string
        from apps.accounts.approval_mail import context
        from apps.accounts.models import ApprovalNotice

        def mail(version):
            task = version.work_tasks.get(review=current_review(version), key__endswith=':HR')
            owner = self.approvers['HR_HEAD']
            notice = ApprovalNotice(company=self.company, process='GPR', task_id=task.pk,
                                    stage_code='HR', intended_user=owner)
            return context(notice, task, owner, None)

        version = self.submit()
        self.assertIsNone(mail(version)['rework'])
        for code, action, reason in [
            ('HR_HEAD', 'reject', 'Проверить <состав>'),
            ('PRODUCTION_HEAD', 'reject', 'Исправить объём'),
            ('MANAGER', 'approve_project', ''), ('TECH_HEAD', 'approve_tech', ''),
            ('RMM_SERVICE', 'approve_rmm', ''), ('SECURITY_HEAD', 'approve_security', ''),
            ('SBO_HEAD', 'approve_sbo', ''),
        ]:
            version = GlobalPlanService.transition(version, self.approvers[code], action, reason)
        row = version.work_allocations.get(month=JAN)
        row.quantity = 100
        row.save()
        estimator_check(version, self.planner)
        version = GlobalPlanService.transition(version, self.planner, 'submit')
        ctx = mail(version)
        self.assertEqual(len(ctx['rework']['reasons']), 2)
        for extension in ['txt', 'html']:
            body = render_to_string('accounts/email/approval.' + extension, ctx)
            for value in ('Проверить', 'Исправить объём', '300', '100', '01.2026', ctx['plan_url'],
                          self.approvers['HR_HEAD'].username, self.approvers['PRODUCTION_HEAD'].username):
                self.assertIn(value, body)
            self.assertNotIn(ctx['approve_url'], body)
            if extension == 'html':
                self.assertIn('&lt;состав&gt;', body)
            else:
                self.assertIn('<состав>', body)

    def test_return_creates_fresh_round_preserving_previous_snapshot(self):
        version = self.submit()
        old = deepcopy(current_review(version).snapshot)
        version = GlobalPlanService.transition(version, self.approvers['HR_HEAD'], 'approve_hr')
        version = GlobalPlanService.transition(version, self.approvers['PRODUCTION_HEAD'], 'reject', 'Переделать объёмы')
        for code, action in [
                ('MANAGER', 'approve_project'), ('TECH_HEAD', 'approve_tech'),
                ('RMM_SERVICE', 'approve_rmm'), ('SECURITY_HEAD', 'approve_security'),
                ('SBO_HEAD', 'approve_sbo')]:
            version = GlobalPlanService.transition(version, self.approvers[code], action)
        self.assertEqual(version.status, 'REJECTED')
        row = version.work_allocations.first()
        row.quantity = 100
        row.save()
        estimator_check(version,self.planner)
        version = GlobalPlanService.transition(version, self.planner, 'submit')
        self.assertEqual(version.approval_round, 2)
        self.assertEqual(current_review(version).decisions.count(), 2)
        self.assertEqual(version.review_rounds.get(number=1).snapshot, old)
        self.assertNotEqual(current_review(version).snapshot, old)
        with self.assertRaises(ValidationError):
            GlobalPlanService.transition(version, self.approvers['CEO'], 'approve')

    def test_ceo_may_return_approved_plan_and_completion_is_terminal(self):
        version = self.approve(self.create().baseline_version)
        for code in ['MANAGER', 'PRODUCTION_HEAD', 'HR_HEAD', 'TECH_HEAD', 'RMM_SERVICE', 'SECURITY_HEAD', 'SBO_HEAD']:
            with self.assertRaises(ValidationError):
                GlobalPlanService.transition(version, self.approvers[code], 'reject', 'Причина')
        version = GlobalPlanService.transition(version, self.approvers['CEO'], 'reject', 'Новый расчёт')
        self.assertIsNone(version.approved_by_id)
        self.assertIsNone(version.approved_at)
        version = self.approve(version)
        version = GlobalPlanService.transition(version, self.approvers['CEO'], 'complete')
        for action in ['reject','approve','complete']:
            with self.assertRaises(ValidationError):
                GlobalPlanService.transition(version, self.approvers['CEO'], action, 'Причина')
        for action in ['submit','revision']:
            # A new forecast revision is separate; the completed baseline cannot be revised.
            if action == 'revision':
                with self.assertRaises(ValidationError):
                    GlobalPlanService.revision(version, self.planner)
            else:
                with self.assertRaises(ValidationError):
                    GlobalPlanService.transition(version, self.planner, action)
        version.title = 'Change completed'
        with self.assertRaises(ValidationError):
            version.save()
        row = version.work_allocations.first()
        row.quantity += 1
        with self.assertRaises(ValidationError):
            row.save()

    def test_direct_status_and_history_mutation_are_rejected(self):
        version = self.submit()
        version.status = 'APPROVED'
        with self.assertRaises(ValidationError):
            version.save()
        review = current_review(version)
        review.snapshot = {}
        with self.assertRaises(ValidationError):
            review.save()
        decision = review.decisions.first()
        decision.comment = 'Alter history'
        with self.assertRaises(ValidationError):
            decision.save()
        with self.assertRaises(ValidationError):
            decision.delete()

    def test_submitted_content_cannot_be_edited(self):
        version = self.submit()
        version.snapshot['works'] = []
        with self.assertRaises(ValidationError):
            version.save()
        row = version.work_allocations.first()
        row.quantity += 1
        with self.assertRaises(ValidationError):
            row.save()

    def test_ceo_queue_only_after_all_heads_and_approved_until_completion(self):
        version = self.submit()
        url = reverse('planning:approval_list')
        self.client.force_login(self.approvers['CEO'])
        self.assertEqual(self.client.get(url).context['rows'], [])
        version = departments(version, self.approvers)
        self.assertEqual([r['version'].pk for r in self.client.get(url).context['rows']], [version.pk])
        version = GlobalPlanService.transition(version, self.approvers['CEO'], 'approve')
        self.assertEqual(len(self.client.get(url).context['rows']), 1)
        version = GlobalPlanService.transition(version, self.approvers['CEO'], 'complete')
        self.assertEqual(self.client.get(url).context['rows'], [])

    def test_head_inbox_and_buttons_follow_own_section(self):
        version = self.submit()
        self.client.force_login(self.approvers['HR_HEAD'])
        url = reverse('planning:global_detail', args=[version.pk])
        response = self.client.get(url)
        self.assertContains(response, 'approve_hr')
        self.assertNotContains(response, 'approve_production')
        self.assertContains(response, 'Причина возврата')
        self.assertEqual(len(self.client.get(reverse('planning:approval_list')).context['rows']), 1)
        self.assertEqual(self.client.post(reverse('planning:global_action', args=[version.pk, 'approve_hr'])).status_code, 302)
        self.assertEqual(self.client.get(reverse('planning:approval_list')).context['rows'], [])
        self.assertEqual(self.client.post(reverse('planning:global_action', args=[version.pk, 'approve_tech'])).status_code, 403)
        self.client.force_login(self.foreign_ceo)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(reverse('planning:global_action', args=[version.pk,'reject']), {'comment':'Other company'}).status_code, 404)

    def test_rmm_receives_own_task_and_approves_own_section(self):
        version=self.submit();rmm=self.approvers['RMM_SERVICE'];review=current_review(version)
        task=WorkTask.objects.get(review=review,target_role='RMM_SERVICE',status='OPEN')
        self.assertEqual(task.assigned_to,rmm)
        self.client.force_login(rmm)
        response=self.client.get(reverse('planning:global_detail',args=[version.pk]))
        self.assertContains(response,'Служба РММ')
        self.assertContains(response,reverse('planning:global_action',args=[version.pk,'approve_rmm']))
        self.assertNotContains(response,reverse('planning:global_action',args=[version.pk,'approve_tech']))
        self.assertEqual(self.client.post(
            reverse('planning:global_action',args=[version.pk,'approve_rmm']),
            {'comment':'РММ согласовано'},
        ).status_code,302)
        decision=review.decisions.get(section='RMM',action='APPROVE')
        self.assertEqual((decision.actor,decision.actor_role,decision.comment),(rmm,'RMM_SERVICE','РММ согласовано'))
        task.refresh_from_db();self.assertEqual(task.status,'DONE')

    def test_approver_cannot_return_plan_after_approving_own_section(self):
        version=self.submit();rmm=self.approvers['RMM_SERVICE']
        version=GlobalPlanService.transition(version,rmm,'approve_rmm','РММ согласовано')
        self.client.force_login(rmm);url=reverse('planning:global_detail',args=[version.pk])
        page=self.client.get(url);self.assertFalse(page.context['can_return'])
        self.assertNotContains(page,'Причина возврата')
        with self.assertRaisesMessage(ValidationError,'Ваш этап уже согласован'):
            GlobalPlanService.transition(version,rmm,'reject','План согласован')
        version.refresh_from_db();self.assertEqual(version.status,'SUBMITTED')
        self.assertFalse(current_review(version).decisions.filter(section='RMM',action='REJECT').exists())

    def test_upgrade_adds_rmm_to_open_round_without_changing_decisions(self):
        from importlib import import_module
        from types import SimpleNamespace
        from django.apps import apps
        from django.db import connection
        version=self.submit();review=current_review(version)
        WorkTask.objects.filter(review=review,target_role='RMM_SERVICE').delete()
        ceo=WorkTask.objects.create(company=self.company,key=f'approval:{review.pk}:CEO',kind='APPROVAL',
            title='Утвердить план',target_role='CEO',assigned_to=self.approvers['CEO'],created_by=self.planner,
            version=version,review=review,construction_object=version.construction_object)
        before=list(review.decisions.values('pk','section','action'))
        migration=import_module('apps.planning.migrations.0071_rmm_approval')
        migration.add_pending_tasks(apps,SimpleNamespace(connection=connection))
        migration.add_pending_tasks(apps,SimpleNamespace(connection=connection))
        self.assertEqual(WorkTask.objects.filter(
            review=review,target_role='RMM_SERVICE',status='OPEN').count(),1)
        ceo.refresh_from_db();self.assertEqual(ceo.status,'SUPERSEDED')
        self.assertEqual(list(review.decisions.values('pk','section','action')),before)

    def test_existing_forecast_uses_its_frozen_baseline_during_and_after_rework(self):
        workspace = self.create()
        base = self.approve(workspace.baseline_version)
        workspace.refresh_from_db()
        forecast = WorkspaceService.forecast(workspace, self.planner, FEB, 'BASELINE')
        def calculated(version):
            value = build_workspace_snapshot(version)
            value.pop("built_at", None)
            return value
        original = calculated(forecast)
        frozen = deepcopy(baseline_snapshot(forecast))
        base = GlobalPlanService.transition(base, self.approvers['CEO'], 'reject', 'Изменить базу')
        row = base.work_allocations.get(month=JAN)
        row.quantity = 999
        row.save()
        WorkspaceService.refresh(base, self.planner)
        self.assertEqual(calculated(forecast), original)
        self.assertEqual(baseline_snapshot(forecast), frozen)
        base = self.approve(base)
        workspace.refresh_from_db()
        self.assertEqual(calculated(forecast), original)
        new = WorkspaceService.forecast(workspace, self.planner, FEB, 'BASELINE')
        self.assertNotEqual(new.baseline_review_id, forecast.baseline_review_id)
        self.assertNotEqual(calculated(new), original)

    def test_history_survives_user_deletion_and_admin_can_purge_whole_workspace(self):
        version = self.approve(self.create().baseline_version)
        reviewer = self.approvers['HR_HEAD']
        decision = current_review(version).decisions.get(section='HR')
        name = decision.actor_name
        reviewer.delete()
        decision.refresh_from_db()
        self.assertEqual(decision.actor_name, name)
        self.assertIsNone(decision.actor_id)
        version = GlobalPlanService.transition(version, self.approvers['CEO'], 'reject', 'Доработка')
        with self.assertRaises(PermissionDenied):
            delete_version(version, self.planner)
        with self.assertRaises(PermissionDenied):
            delete_workspace(version.workspace, self.planner)
        with self.assertRaises(ValidationError):
            delete_workspace(version.workspace, self.admin)
        delete_workspace(version.workspace, self.admin, confirm_history=True)
        self.assertFalse(GlobalPlanReview.objects.filter(version_id=version.pk).exists())

    def test_superuser_can_finalize_without_changing_assigned_role(self):
        version = departments(self.submit(), self.approvers)
        self.admin.is_superuser = True
        self.admin.role = Role.objects.get(code='HR_HEAD')
        self.admin.save()
        version = GlobalPlanService.transition(version, self.admin, 'approve')
        self.assertEqual(version.status, 'APPROVED')
        self.assertEqual(current_review(version).decisions.get(section='CEO').actor_role, 'ADMIN')

    def test_admin_can_approve_each_section_with_correct_audit_and_required_order(self):
        version = self.submit()
        for section, action in [('PROJECT','approve_project'), ('PRODUCTION', 'approve_production'), ('HR', 'approve_hr'), ('TECH', 'approve_tech'), ('RMM', 'approve_rmm'), ('SECURITY', 'approve_security'), ('SBO','approve_sbo')]:
            with self.assertRaises(ValidationError):
                GlobalPlanService.transition(version, self.admin, 'approve')
            version = GlobalPlanService.transition(version, self.admin, action)
            decision = current_review(version).decisions.get(section=section)
            self.assertEqual(decision.actor, self.admin)
            self.assertEqual(decision.actor_role, 'ADMIN')
            with self.assertRaises(ValidationError):
                GlobalPlanService.transition(version, self.admin, action)
        version = GlobalPlanService.transition(version, self.admin, 'approve')
        self.assertEqual(version.approved_by, self.admin)
        self.assertEqual(current_review(version).decisions.count(), 10)

    def test_admin_rework_and_completion_keep_history_and_terminal_status(self):
        version = self.submit()
        with self.assertRaises(ValidationError):
            GlobalPlanService.transition(version, self.admin, 'reject', '')
        version = GlobalPlanService.transition(version, self.admin, 'reject', 'Fix plan')
        self.assertEqual(version.status, 'REJECTED')
        version = self.approve(version)
        version = GlobalPlanService.transition(version, self.admin, 'reject', 'New estimate')
        self.assertEqual(version.status, 'REJECTED')
        version = self.approve(version)
        version = GlobalPlanService.transition(version, self.admin, 'complete')
        for action in ['submit','approve_project','approve_production','approve_hr','approve_tech','approve_rmm','approve_security','approve_sbo','approve','reject','complete']:
            with self.assertRaises(ValidationError):
                GlobalPlanService.transition(version, self.admin, action, 'Reason')

    def test_admin_buttons_follow_stage_and_do_not_cross_company(self):
        version = self.submit()
        self.client.force_login(self.admin)
        url = reverse('planning:global_detail', args=[version.pk])
        response = self.client.get(url)
        for action in ['approve_project','approve_production', 'approve_hr', 'approve_tech', 'approve_rmm', 'approve_security', 'approve_sbo', 'reject']:
            self.assertContains(response, reverse('planning:global_action', args=[version.pk, action]))
        self.assertNotContains(response, reverse('planning:global_action', args=[version.pk, 'approve'])+'"')
        for action in ['approve_project','approve_production', 'approve_hr', 'approve_tech', 'approve_rmm', 'approve_security', 'approve_sbo']:
            self.assertEqual(self.client.post(reverse('planning:global_action',args=[version.pk,action])).status_code,302)
        self.assertContains(self.client.get(url),reverse('planning:global_action',args=[version.pk,'approve']))
        foreign_admin = User.objects.create_user(username='other-admin',company=self.foreign_ceo.company,role=Role.objects.get(code='ADMIN'))
        self.client.force_login(foreign_admin)
        self.assertEqual(self.client.post(reverse('planning:global_action',args=[version.pk,'approve'])).status_code,404)
        with self.assertRaises(PermissionDenied):
            GlobalPlanService.transition(version,foreign_admin,'approve')
