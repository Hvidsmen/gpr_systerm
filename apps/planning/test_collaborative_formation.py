from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import AccessGroup,Role,User
from apps.resources.models import Brigade, BrigadeGroup

from . import estimate_review, preparation
from .approval_workflow import current_review
from .daily_schedule_approval import transition as smg_transition
from .global_services import GlobalPlanService
from .models import PlanFormationRule,PlanLaborGroupPermission,ResourceMonthAllocation,TaskEmailNotice,WorkMonthAllocation
from .workspace_services import WorkspaceService
from . import test_workspace as fixtures


JAN = date(2026, 1, 1)


class CollaborativeFormationTests(TestCase):
    setUpTestData = classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)

    def setUp(self):
        self.estimator = User.objects.create_user(
            username='formation-estimator', company=self.company,
            role=Role.objects.get(code='ESTIMATOR'),
        )
        self.site_chief = User.objects.create_user(
            username='formation-site-chief', company=self.company,
            role=Role.objects.get(code='SITE_CHIEF'),
        )
        self.version = WorkspaceService.create(
            self.planner, self.obj, 'Совместное формирование', JAN, date(2026, 1, 31),
        ).baseline_version
        WorkMonthAllocation.objects.create(
            company=self.company, version=self.version, work=self.simple,
            month=JAN, quantity=10,
        )

    def check_estimate(self, owner):
        task = owner.estimate_reviews.latest('pk')
        for work_id in estimate_review.work_ids(owner):
            task = estimate_review.review_work(self.estimator, task, work_id, True)
        estimate_review.finish(self.estimator, task, True)

    def prepare(self, owner=None):
        owner = owner or self.version
        preparation.handoff(self.planner, owner, self.manager, self.estimator)
        preparation.ready(self.manager, owner)
        self.check_estimate(owner)

    def delegate(self, owner=None, assignees=None):
        owner=owner or self.version
        preparation.handoff(self.planner,owner,self.manager,self.estimator)
        selected={role:preparation.eligible_service_users(owner,role).order_by('pk').first()
            for role in preparation.required_service_roles(owner)}
        selected.update(assignees or {})
        return preparation.delegate_services(self.manager,owner,selected)

    def test_admin_is_not_an_assignable_formation_participant(self):
        from .preparation_views import HandoffForm
        from .estimate_review_views import AssignForm
        admin=User.objects.create_user(username='formation-admin-candidate',company=self.company,
            role=Role.objects.get(code='ADMIN'))
        handoff=HandoffForm(company=self.company)
        self.assertNotIn('resource_editors',handoff.fields)
        for name in ['manager','estimator']:
            self.assertNotIn(admin,handoff.fields[name].queryset)
        legacy=AssignForm(company=self.company)
        self.assertNotIn(admin,legacy.fields['manager'].queryset)
        self.assertNotIn(admin,legacy.fields['estimator'].queryset)
        with self.assertRaisesMessage(ValidationError,'руководителя проекта или начальника участка'):
            preparation.handoff(self.planner,self.version,admin,self.estimator)
        with self.assertRaisesMessage(ValidationError,'действующего сметчика'):
            preparation.handoff(self.planner,self.version,self.manager,admin)

    def test_legacy_additional_participant_has_no_hidden_access(self):
        record=preparation.handoff(self.planner,self.version,self.manager,self.estimator)
        record.resource_editors.add(self.site_chief)
        self.assertFalse(preparation.resource_editor_allowed(self.site_chief,self.version,record))
        with self.assertRaises(PermissionDenied):
            preparation.ready(self.site_chief,self.version)
        preparation.handoff(self.planner,self.version,self.manager,self.estimator)
        self.assertFalse(record.resource_editors.exists())

    def test_selected_project_participant_launches_and_closes_stage(self):
        self.prepare()
        with self.assertRaises(PermissionDenied):
            GlobalPlanService.transition(self.version, self.site_chief, 'submit')
        submitted = GlobalPlanService.transition(self.version, self.manager, 'submit')
        self.assertEqual(submitted.status, 'SUBMITTED')
        submitted = GlobalPlanService.transition(
            submitted, self.manager, 'approve_project',
        )
        decision = current_review(submitted).decisions.get(section='PROJECT')
        self.assertEqual(decision.actor, self.manager)
        with self.assertRaises(ValidationError):
            GlobalPlanService.transition(submitted, self.manager, 'approve_project')
        for role, action in [
            ('PRODUCTION_HEAD', 'approve_production'), ('HR_HEAD', 'approve_hr'),
            ('TECH_HEAD', 'approve_tech'), ('SECURITY_HEAD', 'approve_security'),
            ('RMM_SERVICE', 'approve_rmm'), ('SBO_HEAD', 'approve_sbo'),
        ]:
            submitted = GlobalPlanService.transition(submitted, self.approvers[role], action)
        approved = GlobalPlanService.transition(submitted, self.approvers['CEO'], 'approve')
        self.assertEqual(approved.status, 'APPROVED')

    def test_technical_and_sbo_resource_scope_is_enforced_by_position_group(self):
        first = BrigadeGroup.objects.create(company=self.company, name='Разрешённая группа')
        second = BrigadeGroup.objects.create(company=self.company, name='Чужая группа')
        allowed = Brigade.objects.create(company=self.company, name='Разрешённая должность', group=first)
        denied = Brigade.objects.create(company=self.company, name='Чужая должность', group=second)
        tech = User.objects.create_user(username='formation-tech', company=self.company, role=Role.objects.get(code='TECH_HEAD'))
        sbo = User.objects.create_user(username='formation-sbo', company=self.company, role=Role.objects.get(code='SBO_HEAD'))
        for role in ['TECH_HEAD', 'SBO_HEAD']:
            PlanLaborGroupPermission.objects.create(company=self.company, role_code=role, group=first)

        from .formation_access import can_edit_resource
        self.assertTrue(can_edit_resource(tech, self.version, 'labor', allowed))
        self.assertFalse(can_edit_resource(tech, self.version, 'labor', denied))
        self.assertTrue(can_edit_resource(tech, self.version, 'equipment'))
        self.assertTrue(can_edit_resource(tech, self.version, 'fuel'))
        self.assertTrue(can_edit_resource(sbo, self.version, 'labor', allowed))
        self.assertFalse(can_edit_resource(sbo, self.version, 'labor', denied))
        self.assertFalse(can_edit_resource(sbo, self.version, 'equipment'))
        self.assertFalse(can_edit_resource(sbo, self.version, 'fuel'))

    def test_explicit_matrix_separates_process_resource_and_action(self):
        first=BrigadeGroup.objects.create(company=self.company,name='Монтажные должности')
        allowed=Brigade.objects.create(company=self.company,name='Монтажник',group=first)
        tech=User.objects.create_user(username='matrix-tech',company=self.company,role=Role.objects.get(code='TECH_HEAD'))
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',
            resource_kind='labor',group=first,can_add=False,can_edit=True,can_delete=False)
        self.delegate(assignees={'TECH_HEAD':tech})
        from .formation_access import can_edit_resource
        self.assertTrue(can_edit_resource(tech,self.version,'labor',allowed,'edit'))
        self.assertFalse(can_edit_resource(tech,self.version,'labor',allowed,'add'))
        self.assertFalse(can_edit_resource(tech,self.version,'labor',allowed,'delete'))
        self.assertFalse(can_edit_resource(tech,self.version,'equipment',action='edit'))

        from .independent_smg import create
        schedule=create(self.planner,self.obj,JAN)
        PlanFormationRule.objects.create(company=self.company,process='SMG',role_code='TECH_HEAD',
            resource_kind='fuel',can_add=True,can_edit=True,can_delete=True)
        self.delegate(schedule,{'TECH_HEAD':tech})
        self.assertTrue(can_edit_resource(tech,schedule,'fuel',action='add'))
        self.assertFalse(can_edit_resource(tech,schedule,'labor',allowed,'edit'))

    def test_secondary_planner_role_keeps_full_resource_actions(self):
        tech_group=AccessGroup.objects.create(company=self.company,name='Техническая служба и планирование',
            role=Role.objects.get(code='TECH_HEAD'))
        planner_group=AccessGroup.objects.create(company=self.company,name='Планировщики и техническая служба',
            role=Role.objects.get(code='PLANNER'))
        tech_group.assigned_objects.add(self.obj);planner_group.assigned_objects.add(self.obj)
        user=User.objects.create_user(username='multi-role-planner',company=self.company)
        user.access_groups.set([tech_group,planner_group]);user.refresh_from_db()
        self.assertEqual(user.role.code,'TECH_HEAD')
        from core.permissions import role_codes
        self.assertEqual(role_codes(user),{'TECH_HEAD','PLANNER'})
        from .formation_access import allowed_group_ids,can_edit_kind,can_edit_resource
        for action in ['add','edit','delete']:
            self.assertTrue(can_edit_resource(user,self.version,'labor',self.brigade,action))
            self.assertTrue(can_edit_kind(user,self.version,'equipment',action))
        self.assertIsNone(allowed_group_ids(user,self.version,'delete'))

    def test_rmm_service_adds_only_configured_position_groups(self):
        first=BrigadeGroup.objects.create(company=self.company,name='Ремонтные должности')
        second=BrigadeGroup.objects.create(company=self.company,name='Чужие должности')
        allowed=Brigade.objects.create(company=self.company,name='Слесарь РММ',group=first)
        denied=Brigade.objects.create(company=self.company,name='Монтажник',group=second)
        rmm=User.objects.create_user(username='matrix-rmm',company=self.company,
            role=Role.objects.get(code='RMM_SERVICE'))
        other_rmm=User.objects.create_user(username='matrix-other-rmm',company=self.company,
            role=Role.objects.get(code='RMM_SERVICE'))
        from .formation_access import can_edit_resource
        self.assertFalse(can_edit_resource(rmm,self.version,'labor',allowed,'add'))
        rule=PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='RMM_SERVICE',
            resource_kind='labor',group=first,can_add=True,can_edit=True,can_delete=False)
        rule.users.add(rmm)
        self.delegate(assignees={'RMM_SERVICE':rmm})
        self.assertTrue(can_edit_resource(rmm,self.version,'labor',allowed,'add'))
        self.assertFalse(can_edit_resource(other_rmm,self.version,'labor',allowed,'add'))
        with self.assertRaises(PermissionDenied):preparation.service_ready(other_rmm,self.version)
        self.assertTrue(can_edit_resource(rmm,self.version,'labor',allowed,'edit'))
        self.assertFalse(can_edit_resource(rmm,self.version,'labor',allowed,'delete'))
        self.assertFalse(can_edit_resource(rmm,self.version,'labor',denied,'add'))
        self.assertFalse(can_edit_resource(rmm,self.version,'equipment',action='add'))
        self.assertFalse(can_edit_resource(rmm,self.version,'fuel',action='add'))

        invalid=PlanFormationRule(company=self.company,process='GPR',role_code='RMM_SERVICE',
            resource_kind='equipment',can_add=True,can_edit=False,can_delete=False)
        with self.assertRaisesMessage(ValidationError,'только раздел «Люди / должности»'):
            invalid.full_clean()
        all_groups=PlanFormationRule(company=self.company,process='GPR',role_code='RMM_SERVICE',
            resource_kind='labor',can_add=True,can_edit=True,can_delete=False)
        with self.assertRaisesMessage(ValidationError,'конкретную группу должностей'):
            all_groups.full_clean()

        from .independent_smg import create
        schedule=create(self.planner,self.obj,JAN)
        self.assertFalse(can_edit_resource(rmm,schedule,'labor',allowed,'add'))
        PlanFormationRule.objects.create(company=self.company,process='SMG',role_code='RMM_SERVICE',
            resource_kind='labor',group=first,can_add=True,can_edit=True,can_delete=False)
        self.delegate(schedule,{'RMM_SERVICE':rmm})
        self.assertTrue(can_edit_resource(rmm,schedule,'labor',allowed,'add'))

    def test_service_add_controls_and_positions_follow_each_matrix_scope(self):
        groups={
            role:BrigadeGroup.objects.create(company=self.company,name=label)
            for role,label in [
                ('TECH_HEAD','Должности технической службы'),
                ('SBO_HEAD','Должности СБО'),
                ('RMM_SERVICE','Должности РММ'),
            ]
        }
        positions={
            role:Brigade.objects.create(company=self.company,name=f'Позиция {role}',group=group,
                staffing_current=True)
            for role,group in groups.items()
        }
        users={
            role:User.objects.create_user(username=f'matrix-ui-{role.lower()}',company=self.company,
                role=Role.objects.get(code=role))
            for role in groups
        }
        for role,group in groups.items():
            PlanFormationRule.objects.create(company=self.company,process='GPR',role_code=role,
                resource_kind='labor',group=group,can_add=True,can_edit=True,can_delete=True)
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',
            resource_kind='equipment',can_add=True,can_edit=True,can_delete=True)
        self.delegate(assignees=users)

        expected_kinds={
            'TECH_HEAD':{'labor','equipment'},
            'SBO_HEAD':{'labor'},
            'RMM_SERVICE':{'labor'},
        }
        url=reverse('planning:workspace_edit',args=[self.version.pk])
        for role,user in users.items():
            self.client.force_login(user)
            page=self.client.get(url)
            self.assertEqual(page.status_code,200)
            form=page.context['plan_add_form']
            self.assertEqual({value for value,label in form.fields['kind'].choices},expected_kinds[role])
            self.assertEqual(set(form.fields['brigade'].queryset.values_list('pk',flat=True)),
                {positions[role].pk})
            html=page.content.decode()
            for kind in ('labor','equipment','fuel'):
                marker=f'data-plan-add-resource="{kind}"'
                if kind in expected_kinds[role]:self.assertIn(marker,html)
                else:self.assertNotIn(marker,html)

    def test_matrix_explicitly_allows_positions_without_a_group(self):
        from .formation_access import allowed_group_ids,can_edit_resource

        allowed_group=BrigadeGroup.objects.create(company=self.company,name='Технические должности')
        denied_group=BrigadeGroup.objects.create(company=self.company,name='Прочие должности')
        grouped=Brigade.objects.create(company=self.company,name='Механик',group=allowed_group)
        ungrouped=Brigade.objects.create(company=self.company,name='Новая должность без группы')
        denied=Brigade.objects.create(company=self.company,name='Монтажник',group=denied_group)
        tech=User.objects.create_user(username='ungrouped-tech',company=self.company,
            role=Role.objects.get(code='TECH_HEAD'))
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',
            resource_kind='labor',group=allowed_group,can_add=True,can_edit=True,can_delete=False)
        self.assertFalse(can_edit_resource(tech,self.version,'labor',ungrouped,'add'))
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',
            resource_kind='labor',ungrouped_only=True,can_add=True,can_edit=True,can_delete=False)
        self.delegate(assignees={'TECH_HEAD':tech})
        self.assertTrue(can_edit_resource(tech,self.version,'labor',grouped,'add'))
        self.assertTrue(can_edit_resource(tech,self.version,'labor',ungrouped,'add'))
        self.assertFalse(can_edit_resource(tech,self.version,'labor',denied,'add'))
        self.assertEqual(allowed_group_ids(tech,self.version,'add'),{allowed_group.pk,None})

    def test_manager_delegates_to_three_services_before_final_confirmation(self):
        group=BrigadeGroup.objects.create(company=self.company,name='Профильные должности')
        profile_brigade=Brigade.objects.create(company=self.company,name='Профильный сотрудник',group=group)
        tech=User.objects.create_user(username='stage-tech',company=self.company,role=Role.objects.get(code='TECH_HEAD'))
        sbo=User.objects.create_user(username='stage-sbo',company=self.company,role=Role.objects.get(code='SBO_HEAD'))
        rmm=User.objects.create_user(username='stage-rmm',company=self.company,role=Role.objects.get(code='RMM_SERVICE'))
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',resource_kind='equipment')
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='SBO_HEAD',resource_kind='labor',group=group)
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='RMM_SERVICE',resource_kind='labor',group=group)
        preparation.handoff(self.planner,self.version,self.manager,self.estimator)
        self.client.force_login(self.manager)
        page=self.client.get(reverse('planning:workspace_edit',args=[self.version.pk]))
        self.assertContains(page,'Передать профильным службам')
        for label in ['Техническая служба','Служба СБО','Служба РММ']:
            self.assertContains(page,label)
        from .formation_access import can_edit_kind
        self.assertFalse(can_edit_kind(tech,self.version,'equipment'))

        with self.assertRaisesMessage(ValidationError,'передайте ресурсы профильным службам'):
            preparation.ready(self.manager,self.version)
        assignees={'TECH_HEAD':tech,'SBO_HEAD':sbo,'RMM_SERVICE':rmm}
        with self.assertRaisesMessage(ValidationError,'Выберите сотрудника для «Техническая служба»'):
            preparation.delegate_services(self.manager,self.version,{**assignees,'TECH_HEAD':self.manager})
        delegation_url=reverse('planning:preparation_gpr',args=[self.version.pk])+'?delegate=1'
        delegation_page=self.client.get(delegation_url)
        for field in ['service_TECH_HEAD','service_SBO_HEAD','service_RMM_SERVICE']:
            self.assertContains(delegation_page,f'name="{field}"')
        self.assertNotContains(delegation_page,'name="month"')
        self.assertNotContains(delegation_page,'resources-TOTAL_FORMS')
        self.assertContains(delegation_page,tech.full_name)
        self.assertContains(delegation_page,sbo.full_name)
        self.assertContains(delegation_page,rmm.full_name)
        response=self.client.post(reverse('planning:preparation_gpr',args=[self.version.pk]),{
            'action':'delegate_services',
            **{f'service_{role}':actor.pk for role,actor in assignees.items()},
        })
        self.assertEqual(response.status_code,302)
        record=preparation.record(self.version)
        tasks=preparation.service_tasks(self.version,record)
        self.assertEqual(set(tasks.values_list('target_role',flat=True)),{'TECH_HEAD','SBO_HEAD','RMM_SERVICE'})
        self.assertEqual({task.target_role:task.assigned_to_id for task in tasks},
            {role:actor.pk for role,actor in assignees.items()})
        self.assertTrue(can_edit_kind(tech,self.version,'equipment'))
        with self.assertRaisesMessage(ValidationError,'всех профильных служб'):
            preparation.ready(self.manager,self.version)
        rmm_task=tasks.get(target_role='RMM_SERVICE')
        self.client.force_login(rmm)
        self.assertContains(self.client.get(reverse('planning:task_list')),rmm_task.title)
        self.assertContains(self.client.get(reverse('planning:task_detail',args=[rmm_task.pk])),'Мой раздел заполнен')
        self.assertEqual(self.client.post(reverse('planning:preparation_gpr',args=[self.version.pk]),{'action':'service_ready'}).status_code,302)
        rmm_task.refresh_from_db()
        self.assertEqual(rmm_task.status,'DONE')
        # A confirmed service may still fix its section while other services
        # are working. The successful change revokes only its confirmation.
        self.assertTrue(can_edit_kind(rmm,self.version,'labor','add'))
        from .plan_workbench import add_month_resource
        self.assertTrue(add_month_resource(rmm,self.version,JAN,{
            'kind':'labor','brigade':profile_brigade,'rate':0,
        }))
        rmm_task.refresh_from_db()
        self.assertEqual(rmm_task.status,'OPEN')
        self.assertFalse(preparation.services_ready(self.version,record))
        preparation.service_ready(rmm,self.version)
        for actor in [tech,sbo]:
            self.client.force_login(actor)
            self.assertEqual(self.client.post(reverse('planning:preparation_gpr',args=[self.version.pk]),
                {'action':'service_ready'}).status_code,302)
        record.refresh_from_db()
        self.assertTrue(preparation.services_current(self.version,record))
        self.assertFalse(can_edit_kind(rmm,self.version,'labor'))
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=JAN,kind='labor',brigade=self.brigade,count=1)
        self.assertFalse(preparation.services_current(self.version,record))
        with self.assertRaisesMessage(ValidationError,'Передайте их службам повторно'):
            preparation.ready(self.manager,self.version)
        preparation.delegate_services(self.manager,self.version,assignees)
        for actor in [tech,sbo,rmm]:preparation.service_ready(actor,self.version)
        preparation.ready(self.manager,self.version)
        self.assertFalse(can_edit_kind(tech,self.version,'equipment'))

    def test_service_assignee_can_inherit_sbo_role_from_a_secondary_access_group(self):
        commandant_group=AccessGroup.objects.create(company=self.company,name='Комендант Дудинка',
            role=Role.objects.get(code='COMMANDANT'))
        sbo_group=AccessGroup.objects.create(company=self.company,name='СБО',
            role=Role.objects.get(code='SBO_HEAD'))
        rovkova=User.objects.create_user(username='larovkova',first_name='Любовь',last_name='Ровкова',
            company=self.company,role=commandant_group.role)
        rovkova.access_groups.set([commandant_group,sbo_group])
        rovkova.refresh_from_db()
        group=BrigadeGroup.objects.create(company=self.company,name='Должности СБО')
        brigade=Brigade.objects.create(company=self.company,name='Работник СБО',group=group)
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='SBO_HEAD',
            resource_kind='labor',group=group)
        record=preparation.handoff(self.planner,self.version,self.manager,self.estimator)

        from .preparation_views import ServiceDelegationForm
        form=ServiceDelegationForm(owner=self.version,preparation_record=record)
        self.assertEqual(rovkova.role.code,'COMMANDANT')
        self.assertIn(rovkova,form.fields['service_SBO_HEAD'].queryset)
        preparation.delegate_services(self.manager,self.version,{'SBO_HEAD':rovkova})
        self.assertEqual(preparation.service_role(rovkova,self.version,record),'SBO_HEAD')
        from .formation_access import can_edit_resource
        self.assertTrue(can_edit_resource(rovkova,self.version,'labor',brigade,'add'))
        task=preparation.service_tasks(self.version).get(target_role='SBO_HEAD')
        self.client.force_login(rovkova)
        task_page=self.client.get(reverse('planning:task_detail',args=[task.pk]))
        current_url=reverse('planning:workspace_edit',args=[self.version.pk])
        self.assertEqual(task_page.context['target_url'],current_url+'#work-resources')
        old_page=self.client.get(reverse('planning:global_detail',args=[self.version.pk]))
        self.assertRedirects(old_page,current_url,fetch_redirect_response=False)
        current_page=self.client.get(current_url)
        self.assertEqual(current_page.status_code,200)
        self.assertContains(current_page,'data-month-grid')
        self.assertNotContains(current_page,'План работ и ресурсов по месяцам')
        task=preparation.service_ready(rovkova,self.version)
        self.assertEqual(task.target_role,'SBO_HEAD')
        self.assertEqual(task.status,'DONE')

    def test_service_tasks_stay_active_and_manager_can_fix_assignments(self):
        group=BrigadeGroup.objects.create(company=self.company,name='Служебные должности')
        tech=User.objects.create_user(username='active-tech',company=self.company,
            role=Role.objects.get(code='TECH_HEAD'))
        first_sbo=User.objects.create_user(username='active-sbo-first',company=self.company,
            role=Role.objects.get(code='SBO_HEAD'))
        replacement_sbo=User.objects.create_user(username='active-sbo-replacement',company=self.company,
            role=Role.objects.get(code='SBO_HEAD'))
        rmm=User.objects.create_user(username='active-rmm',company=self.company,
            role=Role.objects.get(code='RMM_SERVICE'))
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',resource_kind='equipment')
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='SBO_HEAD',resource_kind='labor',group=group)
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='RMM_SERVICE',resource_kind='labor',group=group)
        record=preparation.handoff(self.planner,self.version,self.manager,self.estimator)
        selected={'TECH_HEAD':tech,'SBO_HEAD':first_sbo,'RMM_SERVICE':rmm}
        preparation.delegate_services(self.manager,self.version,selected)
        record.refresh_from_db()
        tasks={task.target_role:task for task in preparation.service_tasks(self.version,record)}
        self.assertEqual({task.status for task in tasks.values()},{'OPEN'})

        # Re-saving the general formation participants used to cancel all
        # service tasks immediately.
        preparation.handoff(self.planner,self.version,self.manager,self.estimator)
        for task in tasks.values():
            task.refresh_from_db()
            self.assertEqual(task.status,'OPEN')

        # Simulate legacy data with a missed/cancelled SBO assignment. The
        # manager can repair only that assignment without restarting the work
        # of the other services.
        sbo_task=tasks['SBO_HEAD']
        sbo_task.assigned_to=None
        sbo_task.status='SUPERSEDED'
        sbo_task.save(update_fields=['assigned_to','status','updated_at'])
        preparation.service_ready(rmm,self.version)
        self.assertTrue(preparation.service_context(self.manager,self.version,record)['can_delegate_services'])
        selected['SBO_HEAD']=replacement_sbo
        preparation.delegate_services(self.manager,self.version,selected)
        record.refresh_from_db()
        for task in tasks.values():task.refresh_from_db()
        self.assertEqual(tasks['TECH_HEAD'].status,'OPEN')
        self.assertEqual(tasks['RMM_SERVICE'].status,'DONE')
        self.assertEqual((sbo_task.status,sbo_task.assigned_to_id),('OPEN',replacement_sbo.pk))
        self.assertEqual(record.services_round,1)

        self.client.force_login(replacement_sbo)
        inbox=self.client.get(reverse('planning:task_list'),{'scope':'incoming','status':'active'})
        self.assertContains(inbox,sbo_task.title)

    def test_admin_confirms_each_service_separately(self):
        admin=User.objects.create_user(username='service-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        group=BrigadeGroup.objects.create(company=self.company,name='Проверка служб')
        users={}
        for role in preparation.PROFILE_SERVICE_ROLES:
            users[role]=User.objects.create_user(username='service-'+role,company=self.company,role=Role.objects.get(code=role))
            PlanFormationRule.objects.create(company=self.company,process='GPR',role_code=role,
                resource_kind='equipment' if role=='TECH_HEAD' else 'labor',group=None if role=='TECH_HEAD' else group)
        record=self.delegate(assignees=users)
        endpoint=reverse('planning:preparation_gpr',args=[self.version.pk])
        page=reverse('planning:workspace_months',args=[self.version.pk])
        tasks=preparation.service_tasks(self.version,record)
        action={'action':'admin_service_ready','service_task':tasks.first().pk}
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(page),'admin_service_ready')
        self.assertEqual(self.client.post(endpoint,action).status_code,403)
        self.client.force_login(admin)
        self.assertContains(self.client.get(endpoint+'?delegate=1'),'admin_service_ready',count=3)
        response=self.client.get(page)
        for label in ['Подтвердить РММ','Подтвердить СБО','Подтвердить техническую службу']:
            self.assertContains(response,label)
        with self.assertRaises(ValidationError):
            preparation.service_ready(admin,self.version,admin_task_id=preparation.resource_tasks(self.version,record).first().pk)
        for count,role in enumerate(users,1):
            task=tasks.get(target_role=role)
            action['service_task']=task.pk
            self.assertEqual(self.client.post(endpoint,action).status_code,302)
            task.refresh_from_db()
            self.assertEqual((task.assigned_to_id,task.status),(users[role].pk,'DONE'))
            self.assertTrue(task.events.filter(actor=admin,text__contains='Администратор подтвердил').exists())
            self.assertEqual(tasks.filter(status='DONE').count(),count)
            self.assertContains(self.client.get(page),'admin_service_ready',count=3-count)
            self.assertEqual(preparation.services_current(self.version),count==3)
        with self.assertRaises(ValidationError):
            preparation.service_ready(admin,self.version,admin_task_id=task.pk)

    def test_admin_smg_confirmation_is_scoped_to_schedule(self):
        from .independent_smg import create
        admin=User.objects.create_user(username='smg-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        tech=User.objects.create_user(username='smg-tech-test',company=self.company,role=Role.objects.get(code='TECH_HEAD'))
        PlanFormationRule.objects.create(company=self.company,process='SMG',role_code='TECH_HEAD',resource_kind='equipment')
        schedule=create(self.planner,self.obj,JAN)
        record=self.delegate(schedule,{'TECH_HEAD':tech})
        task=preparation.service_tasks(schedule,record).get()
        self.client.force_login(admin)
        page=reverse('planning:daily_schedule_detail',args=[schedule.pk])
        self.assertContains(self.client.get(page),'Подтвердить техническую службу')
        response=self.client.post(reverse('planning:preparation_smg',args=[schedule.pk]),
            {'action':'admin_service_ready','service_task':task.pk,'return_to_smg':'1'})
        self.assertRedirects(response,page,fetch_redirect_response=False)
        self.assertTrue(preparation.services_current(schedule))

    def test_first_dispatch_after_gpr_return_requires_fresh_service_decisions(self):
        from .test_gpr_ui import SingleGPRTests
        group=BrigadeGroup.objects.create(company=self.company,name='Службы после возврата')
        users={}
        for role in preparation.PROFILE_SERVICE_ROLES:
            users[role]=self.approvers[role]
            PlanFormationRule.objects.create(company=self.company,process='GPR',role_code=role,
                resource_kind='equipment' if role=='TECH_HEAD' else 'labor',group=None if role=='TECH_HEAD' else group)
        record=self.delegate(assignees=users)
        for actor in users.values():
            preparation.service_ready(actor,self.version)
        self.check_estimate(self.version)
        preparation.ready(self.manager,self.version)
        version=GlobalPlanService.transition(self.version,self.manager,'submit')
        version=GlobalPlanService.transition(version,self.approvers['PRODUCTION_HEAD'],'reject','Уточните объёмы')
        version=SingleGPRTests.finish_parallel_after_production_return(self,version)
        self.assertEqual(version.status,'REJECTED')
        old_ids=list(preparation.service_tasks(version,record).values_list('pk',flat=True))
        self.assertEqual(len(old_ids),3)
        # A previous release updated this timestamp even when it kept every old decision.
        from django.utils import timezone
        record.services_dispatched_at=timezone.now()
        record.save(update_fields=['services_dispatched_at'])
        self.client.force_login(self.manager)
        url=reverse('planning:preparation_gpr',args=[version.pk])
        data={'action':'delegate_services',**{'service_'+role:user.pk for role,user in users.items()}}
        self.assertEqual(self.client.post(url,data).status_code,302)
        record.refresh_from_db()
        current=preparation.service_tasks(version,record)
        self.assertEqual(current.filter(status='OPEN').count(),3)
        self.assertEqual(preparation.service_tasks(version,record,all_rounds=True).filter(pk__in=old_ids,status='DONE').count(),3)
        self.assertEqual(TaskEmailNotice.objects.filter(task__in=current,status='PENDING').count(),3)
        self.assertFalse(record.services_fingerprint)
        self.assertIsNone(record.resources_ready_at)
        self.assertFalse(preparation.services_current(version,record))
        preparation.service_ready(users['RMM_SERVICE'],version)
        self.client.post(url,data)
        record.refresh_from_db()
        self.assertEqual(record.services_round,2)
        self.assertEqual(current.get(target_role='RMM_SERVICE').status,'DONE')
        for role in ['TECH_HEAD','SBO_HEAD']:
            preparation.service_ready(users[role],version)
        self.client.post(url,data)
        record.refresh_from_db()
        self.assertEqual(record.services_round,2)
        self.assertTrue(preparation.services_current(version,record))

    def test_manager_can_repeat_completed_service_tasks_and_emails(self):
        group=BrigadeGroup.objects.create(company=self.company,name='Повторные задания служб')
        users={
            role:User.objects.create_user(username='repeat-'+role.lower(),company=self.company,
                role=Role.objects.get(code=role))
            for role in preparation.PROFILE_SERVICE_ROLES
        }
        for role in preparation.PROFILE_SERVICE_ROLES:
            PlanFormationRule.objects.create(company=self.company,process='GPR',role_code=role,
                resource_kind='equipment' if role=='TECH_HEAD' else 'labor',
                group=None if role=='TECH_HEAD' else group)
        record=preparation.handoff(self.planner,self.version,self.manager,self.estimator)
        preparation.delegate_services(self.manager,self.version,users)
        for actor in users.values():preparation.service_ready(actor,self.version)
        record.refresh_from_db()
        tasks=list(preparation.service_tasks(self.version,record))
        for task in tasks:task.refresh_from_db()
        self.assertEqual({task.status for task in tasks},{'DONE'})
        TaskEmailNotice.objects.filter(task__in=tasks).update(status='SENT',sent_at=None)

        self.client.force_login(self.manager)
        page=self.client.get(reverse('planning:workspace_edit',args=[self.version.pk]))
        self.assertContains(page,'Повторно отправить задания служб')
        response=self.client.post(reverse('planning:preparation_gpr',args=[self.version.pk]),{
            'action':'repeat_services',
        })
        self.assertEqual(response.status_code,302)
        for task in tasks:
            task.refresh_from_db()
            self.assertEqual(task.status,'OPEN')
            self.assertIsNone(task.started_at)
            self.assertEqual(TaskEmailNotice.objects.get(task=task).status,'PENDING')
            self.assertTrue(task.events.filter(action='Открыто').exists())
        record.refresh_from_db()
        self.assertEqual(record.services_fingerprint,'')
        self.assertIsNone(record.resources_ready_at)

    def test_site_chief_returns_one_or_all_completed_services_with_comment(self):
        group=BrigadeGroup.objects.create(company=self.company,name='Возврат профильным службам')
        users={
            role:User.objects.create_user(username='return-'+role.lower(),company=self.company,
                role=Role.objects.get(code=role))
            for role in preparation.PROFILE_SERVICE_ROLES
        }
        for role in preparation.PROFILE_SERVICE_ROLES:
            PlanFormationRule.objects.create(company=self.company,process='GPR',role_code=role,
                resource_kind='equipment' if role=='TECH_HEAD' else 'labor',
                group=None if role=='TECH_HEAD' else group)
        record=preparation.handoff(self.planner,self.version,self.site_chief,self.estimator)
        preparation.delegate_services(self.site_chief,self.version,users)
        for actor in users.values():preparation.service_ready(actor,self.version)
        preparation.ready(self.site_chief,self.version)
        record.refresh_from_db()
        self.assertIsNotNone(record.resources_ready_at)
        tasks={task.target_role:task for task in preparation.service_tasks(self.version,record)}
        TaskEmailNotice.objects.filter(task__in=tasks.values()).update(status='SENT',sent_at=None)

        with self.assertRaises(PermissionDenied):
            preparation.return_services(self.planner,self.version,['SBO_HEAD'],'Чужое действие')
        self.client.force_login(self.site_chief)
        url=reverse('planning:preparation_gpr',args=[self.version.pk])
        page=self.client.get(reverse('planning:workspace_edit',args=[self.version.pk]))
        self.assertContains(page,'Вернуть службам')
        self.assertContains(page,'Все службы')
        invalid=self.client.post(url,{'action':'return_services','service_roles':['SBO_HEAD']})
        self.assertEqual(invalid.status_code,200)
        self.assertContains(invalid,'Укажите комментарий для профильных служб.')
        response=self.client.post(url,{
            'action':'return_services','service_roles':['SBO_HEAD'],
            'comment':'Проверьте численность комендантов.',
        })
        self.assertEqual(response.status_code,302)
        for role,task in tasks.items():
            task.refresh_from_db()
            self.assertEqual(task.status,'OPEN' if role=='SBO_HEAD' else 'DONE')
            self.assertEqual(TaskEmailNotice.objects.get(task=task).status,
                'PENDING' if role=='SBO_HEAD' else 'SENT')
        self.assertIn('Проверьте численность комендантов.',tasks['SBO_HEAD'].description)
        self.assertTrue(tasks['SBO_HEAD'].events.filter(
            action='Возвращено на доработку',text='Проверьте численность комендантов.').exists())
        record.refresh_from_db()
        self.assertEqual(record.services_fingerprint,'')
        self.assertIsNone(record.resources_ready_at)

        preparation.service_ready(users['SBO_HEAD'],self.version)
        TaskEmailNotice.objects.filter(task__in=tasks.values()).update(status='SENT',sent_at=None)
        response=self.client.post(url,{
            'action':'return_services','all_services':'1',
            'comment':'Всем службам повторно проверить расчёт.',
        })
        self.assertEqual(response.status_code,302)
        for task in tasks.values():
            task.refresh_from_db()
            self.assertEqual(task.status,'OPEN')
            self.assertIn('Всем службам повторно проверить расчёт.',task.description)
            self.assertEqual(TaskEmailNotice.objects.get(task=task).status,'PENDING')

    @override_settings(STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    })
    def test_assigned_project_participant_can_launch_smg_submission(self):
        from .independent_smg import create
        from .daily_schedule_table import add_entry

        schedule = create(self.planner, self.obj, JAN)
        add_entry(self.planner, schedule, {'kind': 'work', 'work': self.simple})
        self.prepare(schedule)
        with self.assertRaises(PermissionDenied):
            smg_transition(self.site_chief, schedule, 'submit')

        self.client.force_login(self.manager)
        page = self.client.get(reverse('planning:daily_schedule_detail', args=[schedule.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context['smg_can_launch_approval'])
        self.assertContains(page, 'Запустить согласование')

        submitted = smg_transition(self.manager, schedule, 'submit')
        self.assertEqual(submitted.status, 'SUBMITTED')

    @override_settings(STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
        'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
    })
    def test_assigned_site_chief_sees_and_can_launch_gpr_submission(self):
        preparation.handoff(self.planner, self.version, self.site_chief, self.estimator)
        preparation.ready(self.site_chief, self.version)

        self.client.force_login(self.site_chief)
        page = self.client.get(reverse('planning:workspace_edit', args=[self.version.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context['plan_can_launch_approval'])
        self.assertContains(page, 'Запустить согласование')

        response = self.client.post(reverse(
            'planning:global_action', args=[self.version.pk, 'submit'],
        ))
        self.assertEqual(response.status_code, 302)
        self.version.refresh_from_db()
        self.assertEqual(self.version.status, 'SUBMITTED')

    def test_planner_confirms_and_changes_plan_local_gpr_approval_route(self):
        alternate = User.objects.create_user(
            username='alternate-plan-hr', company=self.company,
            role=Role.objects.get(code='HR_HEAD'),
        )
        alternate_project = User.objects.create_user(
            username='alternate-plan-project', company=self.company,
            role=Role.objects.get(code='SITE_CHIEF'),
        )
        from apps.accounts.approval_assignments import add
        add(company=self.company, process='GPR', stage_code='HR', user=alternate,
            actor=self.planner)
        add(company=self.company, process='GPR', stage_code='PROJECT',
            user=alternate_project, actor=self.planner)
        self.prepare()
        self.client.force_login(self.planner)
        url = reverse('planning:workspace_edit', args=[self.version.pk])
        page = self.client.get(url)
        self.assertContains(page, 'data-approval-route-dialog')
        self.assertContains(page, 'class="approval-route-form"')
        self.assertContains(page, 'class="approval-route-actions d-flex flex-wrap gap-2"')
        self.assertContains(page, 'planning/plan_actions.js')
        self.assertNotContains(
            page,
            "document.addEventListener('DOMContentLoaded',()=>{const dialog=",
        )
        self.assertContains(page, 'Подтвердить маршрут и запустить')
        route = page.context['approval_route']
        data = {
            'approval_' + row['code']: [str(owner.pk) for owner in row['owners']]
            for row in route
        }
        data['approval_HR'] = [str(alternate.pk)]
        data['approval_PROJECT'] = [str(alternate_project.pk)]

        response = self.client.post(reverse(
            'planning:global_action', args=[self.version.pk, 'submit'],
        ), data)
        self.assertEqual(response.status_code, 302)
        self.version.refresh_from_db()
        self.assertEqual(self.version.status, 'SUBMITTED')
        record = preparation.record(self.version)
        self.assertEqual(record.approval_route['HR'], [alternate.pk])
        self.assertEqual(record.approval_route['PROJECT'], [alternate_project.pk])
        task = self.version.work_tasks.get(review__isnull=False, target_role='HR_HEAD')
        self.assertEqual(task.assigned_to, alternate)
        page=self.client.get(url)
        hr=next(section for section in page.context['approval_sections'] if section['label']=='Должность')
        self.assertEqual(hr['owners'],[alternate])
        self.assertContains(page,'Ожидается решение:')
        self.assertContains(page,alternate.full_name)
        with self.assertRaises(PermissionDenied):
            GlobalPlanService.transition(self.version, self.manager, 'approve_project')
        GlobalPlanService.transition(self.version, alternate_project, 'approve_project')
        page=self.client.get(url)
        self.assertContains(page,'Согласовал: '+alternate_project.full_name)
        from apps.accounts.models import ApprovalAssignment
        self.assertFalse(ApprovalAssignment.objects.filter(
            company=self.company, construction_object=self.obj, user=alternate,
        ).exists())

    def test_planner_confirms_and_changes_plan_local_smg_approval_route(self):
        from .independent_smg import create
        from .daily_schedule_table import add_entry

        alternate = User.objects.create_user(
            username='alternate-smg-tech', company=self.company,
            role=Role.objects.get(code='TECH_HEAD'),
        )
        schedule = create(self.planner, self.obj, JAN)
        add_entry(self.planner, schedule, {'kind': 'work', 'work': self.simple})
        self.prepare(schedule)
        self.client.force_login(self.planner)
        page = self.client.get(reverse('planning:daily_schedule_detail', args=[schedule.pk]))
        self.assertContains(page, 'Согласующие СМГ')
        self.assertContains(page, 'class="approval-route-form"')
        self.assertContains(page, 'class="approval-route-actions d-flex flex-wrap gap-2"')
        route = page.context['approval_route']
        data = {
            'action': 'submit', 'return_to_smg': '1',
            **{
                'approval_' + row['code']: [str(owner.pk) for owner in row['owners']]
                for row in route
            },
        }
        data['approval_TECH'] = [str(alternate.pk)]

        response = self.client.post(reverse('planning:preparation_smg', args=[schedule.pk]), data)
        self.assertRedirects(response, reverse('planning:daily_schedule_detail', args=[schedule.pk]))
        schedule.refresh_from_db()
        self.assertEqual(schedule.status, 'SUBMITTED')
        self.assertEqual(preparation.record(schedule).approval_route['TECH'], [alternate.pk])
        from .models import WorkTask
        task = WorkTask.objects.get(schedule=schedule, schedule_review__isnull=False,
            target_role='TECH_HEAD')
        self.assertEqual(task.assigned_to, alternate)
        page=self.client.get(reverse('planning:daily_schedule_detail',args=[schedule.pk]))
        tech=next(item for item in page.context['smg_actions'] if item['action']=='approve_tech')
        self.assertEqual(tech['owners'],[alternate])
        self.assertContains(page,'ожидается · '+alternate.full_name)

    def test_confirmed_smg_service_edit_reopens_only_its_task(self):
        from .daily_schedule_table import add_entry
        from .formation_access import can_edit_kind
        from .independent_smg import create

        group=BrigadeGroup.objects.create(company=self.company,name='СМГ профильные должности')
        brigade=Brigade.objects.create(company=self.company,name='СМГ профильный сотрудник',group=group)
        tech=User.objects.create_user(username='smg-stage-tech',company=self.company,role=Role.objects.get(code='TECH_HEAD'))
        sbo=User.objects.create_user(username='smg-stage-sbo',company=self.company,role=Role.objects.get(code='SBO_HEAD'))
        rmm=User.objects.create_user(username='smg-stage-rmm',company=self.company,role=Role.objects.get(code='RMM_SERVICE'))
        PlanFormationRule.objects.create(company=self.company,process='SMG',role_code='TECH_HEAD',resource_kind='equipment')
        PlanFormationRule.objects.create(company=self.company,process='SMG',role_code='SBO_HEAD',resource_kind='labor',group=group)
        PlanFormationRule.objects.create(company=self.company,process='SMG',role_code='RMM_SERVICE',resource_kind='labor',group=group)
        schedule=create(self.planner,self.obj,JAN)
        record=self.delegate(schedule,{'TECH_HEAD':tech,'SBO_HEAD':sbo,'RMM_SERVICE':rmm})
        task=preparation.service_tasks(schedule,record).get(target_role='RMM_SERVICE')
        preparation.service_ready(rmm,schedule)
        self.assertTrue(can_edit_kind(rmm,schedule,'labor','add'))
        add_entry(rmm,schedule,{'kind':'labor','brigade':brigade,'rate':0})
        task.refresh_from_db()
        self.assertEqual(task.status,'OPEN')
        preparation.service_ready(rmm,schedule)
        for actor in [tech,sbo]:preparation.service_ready(actor,schedule)
        record.refresh_from_db()
        self.assertTrue(preparation.services_current(schedule,record))
        self.assertFalse(can_edit_kind(rmm,schedule,'labor','add'))
        with self.assertRaises(PermissionDenied):
            add_entry(rmm,schedule,{'kind':'labor','brigade':brigade,'rate':0})
        preparation.return_services(self.manager,schedule,['RMM_SERVICE'],'Уточните людей в СМГ.')
        task.refresh_from_db()
        self.assertEqual(task.status,'OPEN')
        self.assertTrue(can_edit_kind(rmm,schedule,'labor','add'))
        self.assertEqual(set(preparation.service_tasks(schedule,record).exclude(
            target_role='RMM_SERVICE').values_list('status',flat=True)),{'DONE'})
