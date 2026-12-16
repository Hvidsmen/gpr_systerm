from django.test import TestCase
from django.urls import reverse
from django.core.exceptions import PermissionDenied, ValidationError
from apps.resources.models import Position
from . import test_preparation as fixtures, preparation, work_resources
from .models import WorkMonthAllocation
from .global_services import GlobalPlanService


class SingleGPRTests(TestCase):
    setUpTestData=classmethod(fixtures.PreparationTests.setUpTestData.__func__)
    setUp=fixtures.PreparationTests.setUp
    handoff=fixtures.PreparationTests.handoff
    checked=fixtures.PreparationTests.checked

    def finish_parallel_after_production_return(self, version):
        from apps.accounts.approval_routes import current_instance
        actions={'PROJECT':'approve_project','HR':'approve_hr','TECH':'approve_tech',
            'RMM':'approve_rmm','SECURITY':'approve_security','SBO':'approve_sbo'}
        instance=current_instance(version,'GPR')
        for section,action in actions.items():
            stage=instance.stages.get(code=section)
            owner=stage.assignees.filter(is_active=True).select_related('user').first().user
            version=GlobalPlanService.transition(version,owner,action)
        return version

    def test_handoff_returns_to_same_gpr_and_reuses_active_tasks(self):
        self.client.force_login(self.planner)
        page=reverse('planning:workspace_edit',args=[self.version.pk])
        response=self.client.get(page)
        self.assertContains(response,'data-gpr-handoff')
        data={'action':'handoff','manager':self.manager.pk,'estimator':self.estimator.pk,'return_to_gpr':'1','month':'2026-01-01'}
        endpoint=reverse('planning:preparation_gpr',args=[self.version.pk])
        response=self.client.post(endpoint,data)
        self.assertRedirects(response,page+'?month=2026-01-01',fetch_redirect_response=False)
        from .models import WorkTask
        ids=list(WorkTask.objects.filter(version=self.version).values_list('pk',flat=True))
        self.client.post(endpoint,data)
        self.assertEqual(list(WorkTask.objects.filter(version=self.version).values_list('pk',flat=True)),ids)
        response=self.client.get(page)
        self.assertEqual(response.context['gpr_path'][0]['state'],'done')
        self.assertEqual(response.context['gpr_path'][1]['state'],'current')

    def test_handoff_dispatches_both_notices_after_commit_and_replaces_stale_recipient(self):
        from unittest.mock import patch
        from .models import TaskEmailNotice
        from .task_mail import send_notice
        self.client.force_login(self.planner)
        endpoint = reverse('planning:preparation_gpr', args=[self.version.pk])
        data = dict(action='handoff', manager=self.manager.pk, estimator=self.estimator.pk,
                    return_to_gpr='1', month='2026-01-01')
        with self.settings(APPROVAL_EMAIL_ASYNC_ENABLED=True, APPROVAL_EMAIL_FORCE_SMTP=True), \
                patch('apps.accounts.approval_mail._mailer.submit') as submit:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(endpoint, data).status_code, 302)
                submit.assert_not_called()
            notices = TaskEmailNotice.objects.filter(task__version=self.version)
            self.assertEqual({call.args[1] for call in submit.call_args_list},
                             set(notices.values_list('pk', flat=True)))
            self.assertEqual(submit.call_count, 2)
            old = notices.get(task__kind='RESOURCES')
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(endpoint, dict(data, manager=self.other_manager.pk))
            self.assertEqual(submit.call_count, 3)
            current = notices.get(pk=old.pk)
            self.assertEqual(current.intended_user_id, self.other_manager.pk)
            send_notice(old.pk, old.updated_at)
            current.refresh_from_db()
            self.assertEqual(current.status, 'PENDING')

    def test_single_url_switches_from_editor_to_frozen_review_and_back(self):
        self.client.force_login(self.planner)
        url=reverse('planning:workspace_edit',args=[self.version.pk])
        response=self.client.get(url)
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'data-plan-month-picker')
        self.assertNotContains(response,'План и согласование')
        self.assertNotContains(response,'Согласование · раунд')
        self.assertEqual(response.context['gpr_path'][0]['state'],'current')
        self.handoff();self.checked();preparation.ready(self.manager,self.version)
        self.client.force_login(self.manager)
        response=self.client.post(reverse('planning:global_action',args=[self.version.pk,'submit']))
        self.assertRedirects(response,url,fetch_redirect_response=False)
        response=self.client.get(url)
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'data-plan-approval-stages')
        self.assertContains(response,'Согласование · раунд 1')
        self.assertNotContains(response,'id="allocation-editor"')
        self.assertFalse(response.context['can_prepare_resources'])
        states={s['key']:s['state'] for s in response.context['gpr_path']}
        self.assertEqual(states['approval'],'current')
        self.client.force_login(self.planner)
        self.assertEqual(self.client.post(url,{}).status_code,403)
        self.version.refresh_from_db()
        self.version=GlobalPlanService.transition(self.version,self.approvers['PRODUCTION_HEAD'],'reject','Уточните объёмы')
        response=self.client.get(url)
        self.assertNotContains(response,'id="allocation-editor"')
        self.assertContains(response,'Возвращено')
        self.assertContains(response,'Уточните объёмы')
        self.version=self.finish_parallel_after_production_return(self.version)
        response=self.client.get(url)
        self.assertContains(response,'id="allocation-editor"')
        self.assertContains(response,'Уточните объёмы')
        self.assertEqual(response.context['gpr_path'][0]['state'],'current')

    def test_rejected_gpr_shows_actor_reason_and_approval_history_tab(self):
        self.handoff();self.checked();preparation.ready(self.manager,self.version)
        version=GlobalPlanService.transition(self.version,self.manager,'submit')
        version=GlobalPlanService.transition(version,self.approvers['PRODUCTION_HEAD'],'reject','Уточните объёмы')
        version=self.finish_parallel_after_production_return(version)
        self.client.force_login(self.planner)
        response=self.client.get(reverse('planning:workspace_edit',args=[version.pk]))
        self.assertContains(response,'data-approval-tab="history"')
        self.assertContains(response,'id="gpr-approval-history"')
        html=response.content.decode()
        current_tab=html.split('data-approval-tab="current"',1)[0].rsplit('<button',1)[1]
        history_panel=html.split('id="gpr-approval-history"',1)[1].split('>',1)[0]
        self.assertIn('active',current_tab);self.assertIn('aria-selected="true"',current_tab)
        self.assertIn('hidden',history_panel)
        self.assertContains(response,'Последний возврат')
        self.assertContains(response,'Уточните объёмы')
        self.assertContains(response,'Вернул: '+self.approvers['PRODUCTION_HEAD'].full_name)
        self.assertEqual(response.context['latest_rejection'].actor,self.approvers['PRODUCTION_HEAD'])

    def test_planner_resource_draft_invalidates_manager_confirmation_and_cannot_submit(self):
        self.handoff();self.checked();preparation.ready(self.manager,self.version)
        position=Position.objects.create(company=self.company,name='Предварительный ресурс')
        work_resources.brigade_for(position)
        from apps.resources.models import Employee
        Employee.objects.create(company=self.company, position=position, first_name='Иван', last_name='Иванов')
        self.client.force_login(self.planner)
        endpoint=reverse('planning:preparation_add_assignment',args=[self.version.pk])
        response=self.client.post(endpoint,{'resource_kind':'labor','position':position.pk,'work':self.simple.pk,'work_item':'',
            'start_date':'2026-01-01','end_date':'2026-01-02','count':2,'shifts_per_day':1,'hours_per_shift':8})
        self.assertEqual(response.status_code,200,response.content)
        self.assertFalse(response.json()['workflow']['resources_ready'])
        self.assertTrue(response.json()['workflow']['estimator_approved'])
        with self.assertRaises(PermissionDenied):preparation.ready(self.planner,self.version)
        with self.assertRaises(ValidationError):preparation.require_submission(self.manager,self.version)
        self.assertEqual(self.client.post(reverse('planning:global_action',args=[self.version.pk,'submit'])).status_code,403)
        response=self.client.get(reverse('planning:workspace_edit',args=[self.version.pk]))
        self.assertTrue(response.context['can_prepare_resources'])
        self.assertFalse(response.context['can_confirm_resources'])
        self.assertContains(response,'Работы и предварительные ресурсы переданы руководителю')
        self.assertNotContains(response,'name="action" value="ready"')
        preparation.ready(self.manager,self.version)
        preparation.require_submission(self.manager,self.version)

    def test_list_opens_current_version_and_search_respects_company(self):
        self.client.force_login(self.planner)
        response=self.client.get(reverse('planning:workspace_list'))
        self.assertEqual(response.status_code,200)
        self.assertContains(response,reverse('planning:workspace_edit',args=[self.version.pk]))
        self.assertContains(response,'Текущий этап')
        self.assertContains(response,'Создать ГПР')
        self.assertNotContains(self.client.get(reverse('planning:workspace_list'),{'q':'no matching plan'}),self.version.workspace.name)

    def test_admin_stage_handoff_remains_visible_outside_more_menu(self):
        from apps.accounts.models import User,Role
        self.handoff()
        admin=User.objects.create_user(username='stage-action-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        self.client.force_login(admin)
        response=self.client.get(reverse('planning:workspace_edit',args=[self.version.pk]))
        html=response.content.decode();header=html.split('aria-label="Действия ГПР"',1)[1].split('</nav>',1)[0]
        self.assertIn('data-open-handoff',header);self.assertIn('data-gpr-ready-form',header)
        self.assertContains(response,'plan-preparation-compact')
        menu=html.split('id="gpr-more-actions"',1)[1].split('</div>',1)[0]
        for text in ['Задания сметчика','Развернуть всё','Свернуть всё','Добавить списком','Календари']:
            self.assertNotIn(text,menu)
