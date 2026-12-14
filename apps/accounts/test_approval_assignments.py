from unittest.mock import patch
from datetime import timedelta

from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase,override_settings
from django.urls import reverse
from django.utils import timezone

from apps.planning.models import GlobalPlanVersion,PlanFormationRule,WorkTask
from apps.personnel.models import Camp
from apps.projects.models import ConstructionObject,Project
from .approval_assignments import add,assignee,assignees,authorized,disable,replace
from .approval_mail import queue_task,send_notice
from .invitation_models import CompanyMailSettings
from .models import AccessGroup,ApprovalAssignment,ApprovalAssignmentChange,ApprovalNotice,ApprovalObserver,Company,Role,User


@override_settings(STORAGES={
    'default': {'BACKEND':'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class ApprovalAssignmentTests(TestCase):
    def setUp(self):
        self.company=Company.objects.create(name='Approval settings')
        self.admin=User.objects.create_user(username='approval-settings-admin',company=self.company,
            role=Role.objects.get(code='ADMIN'),email='admin@example.org')
        self.first=User.objects.create_user(username='approval-hr-first',company=self.company,
            role=Role.objects.get(code='HR_HEAD'),email='first@example.org')
        self.second=User.objects.create_user(username='approval-hr-second',company=self.company,
            role=Role.objects.get(code='HR_HEAD'),email='second@example.org')
        self.third=User.objects.create_user(username='approval-hr-third',company=self.company,
            role=Role.objects.get(code='HR_HEAD'),email='third@example.org')
        manager_role=Role.objects.get(code='MANAGER')
        self.manager_first=User.objects.create_user(username='approval-manager-first',company=self.company,role=manager_role)
        self.manager_second=User.objects.create_user(username='approval-manager-second',company=self.company,role=manager_role)
        self.manager_third=User.objects.create_user(username='approval-manager-third',company=self.company,role=manager_role)
        self.project=Project.objects.create(company=self.company,name='Проект условий')
        self.parent=ConstructionObject.objects.create(company=self.company,project=self.project,name='Объект')
        self.child=ConstructionObject.objects.create(company=self.company,project=self.project,parent=self.parent,name='Участок')
        self.other=ConstructionObject.objects.create(company=self.company,project=self.project,name='Другой объект')
        self.camp=Camp.objects.create(company=self.company,name='ВЖГ условий')

    def test_single_owner_and_audited_manual_replacement(self):
        row=replace(company=self.company,process='GPR',stage_code='HR',user=self.first,actor=self.admin)
        self.assertTrue(authorized(self.first,'GPR','HR','HR_HEAD'))
        self.assertFalse(authorized(self.second,'GPR','HR','HR_HEAD'))
        with self.assertRaisesMessage(ValidationError,'причину'):
            replace(company=self.company,process='GPR',stage_code='HR',user=self.second,actor=self.admin)
        replace(company=self.company,process='GPR',stage_code='HR',user=self.second,actor=self.admin,reason='Отпуск')
        row.refresh_from_db();self.assertEqual(row.user,self.second)
        change=ApprovalAssignmentChange.objects.first()
        self.assertEqual(change.previous_user,self.first);self.assertEqual(change.new_user,self.second);self.assertEqual(change.reason,'Отпуск')

    def test_admin_page_assigns_and_requires_reason_for_replacement(self):
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        page=self.client.get(url)
        self.assertContains(page,'Матрицы планирования и согласования')
        for target,label in [
            ('formation-matrix','Матрица формирования и корректировки ГПР/СМГ'),
            ('approval-movement','Заявки на заезд и выезд'),
            ('approval-recruitment','Заявки на подбор персонала'),
            ('approval-plan','ГПР и СМГ'),
        ]:
            self.assertContains(page,f'href="#{target}"')
            self.assertContains(page,f'id="{target}"')
            self.assertContains(page,label)
        self.assertEqual([process['code'] for process in page.context['processes']],['MOVEMENT','RECRUITMENT','PLAN'])
        self.assertEqual(page.context['processes'][1]['label'],'Заявки на подбор персонала')
        self.assertEqual([stage['code'] for stage in page.context['processes'][1]['stages']],['PROJECT','LABOR'])
        movement=next(process for process in page.context['processes'] if process['code']=='MOVEMENT')
        self.assertIn('SBO',[stage['code'] for stage in movement['stages']])
        self.assertNotIn('SBO_RMM',[stage['code'] for stage in movement['stages']])
        self.assertEqual(next(stage['label'] for stage in movement['stages'] if stage['code']=='SBO'),'СБО')
        rmm=next(stage for stage in page.context['processes'][2]['stages'] if stage['code']=='RMM')
        self.assertEqual((rmm['label'],rmm['role']),('Служба РММ','RMM_SERVICE'))
        self.assertContains(page,'Служба РММ')
        response=self.client.post(url,{'process':'GPR','stage_code':'HR','user':self.first.pk})
        self.assertRedirects(response,url)
        self.assertEqual(set(ApprovalAssignment.objects.filter(stage_code='HR').values_list('process',flat=True)),{'GPR','SMG'})
        response=self.client.post(url,{'process':'GPR','stage_code':'HR','user':self.second.pk})
        self.assertContains(response,'При замене согласующего укажите причину.')
        self.assertEqual(ApprovalAssignment.objects.get(process='GPR',stage_code='HR').user,self.first)
        self.assertEqual(ApprovalAssignment.objects.get(process='SMG',stage_code='HR').user,self.first)

    def test_sbo_approval_choices_include_primary_and_additional_access_groups(self):
        sbo_role=Role.objects.get(code='SBO_HEAD')
        commandant_role=Role.objects.get(code='COMMANDANT')
        primary=User.objects.create_user(username='approval-sbo-primary',company=self.company,
            role=sbo_role,first_name='Основной',last_name='Сотрудник')
        group=AccessGroup.objects.create(company=self.company,name='СБО согласование',role=sbo_role)
        secondary=User.objects.create_user(username='approval-sbo-secondary',company=self.company,
            role=commandant_role,first_name='Любовь',last_name='Ровкова')
        secondary.access_groups.add(group)

        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        page=self.client.get(url)
        plan=next(process for process in page.context['processes'] if process['code']=='PLAN')
        stage=next(row for row in plan['stages'] if row['code']=='SBO')
        choice_ids=set(stage['choices'].values_list('pk',flat=True))
        self.assertTrue({self.admin.pk,primary.pk,secondary.pk}<=choice_ids)
        self.assertContains(page,secondary.full_name)

        response=self.client.post(url,{'action':'add_assignment','process':'PLAN','stage_code':'SBO',
            'construction_object':'','camp':'','user':secondary.pk})
        self.assertRedirects(response,url)
        rows=ApprovalAssignment.objects.filter(company=self.company,stage_code='SBO',user=secondary)
        self.assertEqual(set(rows.values_list('process',flat=True)),{'GPR','SMG'})
        self.assertEqual(assignee(self.company,'GPR','SBO','SBO_HEAD'),secondary)
        self.assertTrue(authorized(secondary,'GPR','SBO','SBO_HEAD'))

    def test_rmm_can_be_assigned_as_plan_approver(self):
        rmm=User.objects.create_user(username='approval-route-rmm',company=self.company,
            role=Role.objects.get(code='RMM_SERVICE'))
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        page=self.client.get(url)
        plan=next(process for process in page.context['processes'] if process['code']=='PLAN')
        stage=next(row for row in plan['stages'] if row['code']=='RMM')
        self.assertIn(rmm.pk,set(stage['choices'].values_list('pk',flat=True)))
        response=self.client.post(url,{'action':'add_assignment','process':'PLAN','stage_code':'RMM',
            'construction_object':'','camp':'','user':rmm.pk})
        self.assertRedirects(response,url)
        rows=ApprovalAssignment.objects.filter(company=self.company,stage_code='RMM',user=rmm,is_active=True)
        self.assertEqual(set(rows.values_list('process',flat=True)),{'GPR','SMG'})
        self.assertTrue(authorized(rmm,'GPR','RMM','RMM_SERVICE'))

    def test_combined_plan_matrix_changes_and_deletes_both_processes(self):
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        self.client.post(url,{'action':'add_assignment','process':'PLAN','stage_code':'HR','user':self.first.pk,
            'construction_object':self.parent.pk})
        rows=ApprovalAssignment.objects.filter(company=self.company,stage_code='HR',construction_object=self.parent)
        self.assertEqual(set(rows.values_list('process',flat=True)),{'GPR','SMG'})
        representative=rows.get(process='GPR')
        response=self.client.post(url,{'action':'save_assignment','assignment_id':representative.pk,
            'user':self.second.pk,'reason':'Единый новый согласующий'})
        self.assertRedirects(response,url)
        self.assertEqual(set(rows.values_list('user_id',flat=True)),{self.second.pk})
        response=self.client.post(url,{'action':'delete_assignment','assignment_id':representative.pk,
            'reason':'Условие больше не применяется'})
        self.assertRedirects(response,url)
        self.assertFalse(rows.filter(is_active=True).exists())

    def test_same_condition_accepts_multiple_approvers_and_deletes_only_selected_one(self):
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        for person in (self.first,self.second):
            response=self.client.post(url,{'action':'add_assignment','process':'PLAN','stage_code':'HR',
                'user':person.pk,'construction_object':'','camp':''})
            self.assertRedirects(response,url)
        rows=ApprovalAssignment.objects.filter(company=self.company,stage_code='HR',is_active=True)
        self.assertEqual(rows.count(),4)
        self.assertEqual(set(assignees(self.company,'GPR','HR','HR_HEAD')),{self.first,self.second})
        self.assertTrue(authorized(self.first,'GPR','HR','HR_HEAD'))
        self.assertTrue(authorized(self.second,'GPR','HR','HR_HEAD'))
        page=self.client.get(url)
        plan=next(process for process in page.context['processes'] if process['code']=='PLAN')
        stage=next(row for row in plan['stages'] if row['code']=='HR')
        self.assertEqual({row.user_id for row in stage['assignments']},{self.first.pk,self.second.pk})
        first_gpr=rows.get(process='GPR',user=self.first)
        response=self.client.post(url,{'action':'delete_assignment','assignment_id':first_gpr.pk,
            'reason':'Оставить второго согласующего'})
        self.assertRedirects(response,url)
        self.assertEqual(set(rows.filter(is_active=True).values_list('user_id',flat=True)),{self.second.pk})

    def test_movement_approvers_are_selected_by_department_or_position(self):
        add(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.first,actor=self.admin,
            department_pattern='СБО; РММ')
        add(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.second,actor=self.admin,
            department_pattern='механизация',position_pattern='водитель; машинист')

        selected=assignees(self.company,'MOVEMENT','MANAGER','MANAGER',
            department='Служба РММ',position='Машинист крана')
        self.assertEqual(set(selected),{self.first,self.second})
        self.assertTrue(authorized(self.first,'MOVEMENT','MANAGER','MANAGER',
            department='Служба РММ',position='Электромонтёр'))
        self.assertTrue(authorized(self.second,'MOVEMENT','MANAGER','MANAGER',
            department='Строительный участок',position='Водитель автомобиля'))
        self.assertEqual(assignees(self.company,'MOVEMENT','MANAGER','MANAGER',
            department='Столовая',position='Повар'),[])

    def test_movement_matrix_seed_creates_requested_surname_rules(self):
        from django.apps import apps
        from importlib import import_module
        for index,surname in enumerate(('Банников','Ворожцов','Сидоров','Шашкова','Ровкова')):
            User.objects.create_user(username=f'matrix-{index}',company=self.company,role=Role.objects.get(code='HR_HEAD'),
                last_name=surname,first_name='Тест')
        migration=import_module('apps.accounts.migrations.0065_alter_approvalassignment_options_and_more')
        migration.seed_movement_personnel_matrix(apps,None)
        rows=ApprovalAssignment.objects.filter(company=self.company,process='MOVEMENT',stage_code='MANAGER',
            user__username__startswith='matrix-')
        self.assertEqual(rows.count(),6)
        self.assertTrue(rows.filter(user__last_name='Сидоров',department_pattern='',position_pattern='').exists())
        self.assertTrue(rows.filter(user__last_name='Шашкова',department_pattern='столовая').exists())
        self.assertTrue(rows.filter(user__last_name='Ровкова',department_pattern='АХО').exists())

    def test_existing_different_plan_assignments_are_unified_by_migration(self):
        from django.apps import apps
        from importlib import import_module
        gpr=ApprovalAssignment.objects.create(company=self.company,process='GPR',stage_code='HR',user=self.first)
        smg=ApprovalAssignment.objects.create(company=self.company,process='SMG',stage_code='HR',user=self.second)
        ApprovalAssignment.objects.filter(pk=gpr.pk).update(updated_at=timezone.now()-timedelta(days=1))
        ApprovalAssignment.objects.filter(pk=smg.pk).update(updated_at=timezone.now())
        import_module('apps.accounts.migrations.0056_unify_gpr_smg_approval_assignments').unify_plan_assignments(apps,None)
        self.assertEqual(set(ApprovalAssignment.objects.filter(stage_code='HR',is_active=True)
            .values_list('user_id',flat=True)),{self.second.pk})

    def test_admin_configures_gpr_and_smg_correction_matrix(self):
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        response=self.client.post(url,{'action':'add_formation_rule','formation_process':'GPR',
            'formation_role':'TECH_HEAD','formation_resource':'equipment','formation_object':self.parent.pk,
            'can_add':'on','can_edit':'on'})
        self.assertRedirects(response,url)
        rule=PlanFormationRule.objects.get(company=self.company,process='GPR',role_code='TECH_HEAD')
        paired=PlanFormationRule.objects.get(company=self.company,process='SMG',role_code='TECH_HEAD')
        self.assertEqual(rule.resource_kind,'equipment');self.assertEqual(rule.construction_object,self.parent)
        self.assertEqual(paired.resource_kind,'equipment');self.assertEqual(paired.construction_object,self.parent)
        self.assertTrue(rule.can_add);self.assertTrue(rule.can_edit);self.assertFalse(rule.can_delete)
        page=self.client.get(url);self.assertContains(page,'Матрица формирования и корректировки ГПР/СМГ')
        response=self.client.post(url,{'action':'save_formation_rule','rule_id':rule.pk,
            'can_add':'on','can_edit':'on','can_delete':'on','reason':'Разрешить очистку плана'})
        self.assertRedirects(response,url);rule.refresh_from_db();self.assertTrue(rule.can_delete)
        response=self.client.post(url,{'action':'delete_formation_rule','rule_id':rule.pk,'reason':''})
        self.assertRedirects(response,url);self.assertTrue(PlanFormationRule.objects.filter(pk=rule.pk).exists())
        response=self.client.post(url,{'action':'delete_formation_rule','rule_id':rule.pk,'reason':'Передача функции'})
        self.assertRedirects(response,url);self.assertFalse(PlanFormationRule.objects.filter(
            company=self.company,role_code='TECH_HEAD').exists())

    def test_admin_matrix_offers_rmm_only_for_labor(self):
        from apps.resources.models import BrigadeGroup
        group=BrigadeGroup.objects.create(company=self.company,name='Должности РММ')
        second_group=BrigadeGroup.objects.create(company=self.company,name='Вторая группа РММ')
        rmm=User.objects.create_user(username='approval-rmm',company=self.company,
            role=Role.objects.get(code='RMM_SERVICE'))
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        page=self.client.get(url);self.assertContains(page,'Служба РММ');self.assertContains(page,'Системное правило')
        response=self.client.post(url,{'action':'add_formation_rule','formation_process':'GPR',
            'formation_role':'RMM_SERVICE','formation_resource':'equipment','can_add':'on'})
        self.assertRedirects(response,url)
        self.assertFalse(PlanFormationRule.objects.filter(company=self.company,role_code='RMM_SERVICE').exists())
        response=self.client.post(url,{'action':'add_formation_rule','formation_process':'GPR',
            'formation_role':'RMM_SERVICE','formation_resource':'labor',
            'formation_groups':[group.pk,second_group.pk],'formation_users':[rmm.pk],
            'can_add':'on','can_edit':'on'})
        self.assertRedirects(response,url)
        rules=PlanFormationRule.objects.filter(company=self.company,role_code='RMM_SERVICE')
        self.assertEqual(rules.count(),4);self.assertEqual(set(rules.values_list('group_id',flat=True)),{group.pk,second_group.pk})
        self.assertEqual(set(rules.values_list('process',flat=True)),{'GPR','SMG'})
        for rule in rules:
            self.assertEqual(rule.resource_kind,'labor');self.assertTrue(rule.can_add);self.assertTrue(rule.can_edit)
            self.assertEqual(list(rule.users.all()),[rmm])

    def test_admin_matrix_combines_groups_into_one_role_row_and_edits_them_together(self):
        from apps.resources.models import BrigadeGroup
        first=BrigadeGroup.objects.create(company=self.company,name='Водители спецтехники')
        second=BrigadeGroup.objects.create(company=self.company,name='Водительский состав')
        rules=[PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',
            resource_kind='labor',group=group,can_add=True,can_edit=True,can_delete=True)
            for group in (first,second)]
        ungrouped=PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',
            resource_kind='labor',ungrouped_only=True,can_add=True,can_edit=True,can_delete=True)
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        page=self.client.get(url)
        bundle=next(row for row in page.context['formation_rules']
            if row['role_code']=='TECH_HEAD' and row['resource_kind']=='labor')
        self.assertEqual(len(bundle['rules']),3);self.assertTrue(bundle['ungrouped'])
        self.assertContains(page,'Без группы')
        response=self.client.post(url,{'action':'save_formation_rule',
            'rule_ids':','.join(str(rule.pk) for rule in [*rules,ungrouped]),
            'formation_groups_submitted':'1','formation_groups':[str(first.pk),'__ungrouped__'],
            'can_add':'on','reason':'Уточнили группы технической службы'})
        self.assertRedirects(response,url)
        saved=PlanFormationRule.objects.filter(company=self.company,role_code='TECH_HEAD',
            resource_kind='labor')
        self.assertEqual(saved.count(),4)
        self.assertEqual(set(saved.values_list('group_id','ungrouped_only')),{(first.pk,False),(None,True)})
        self.assertEqual(set(saved.values_list('process',flat=True)),{'GPR','SMG'})
        self.assertTrue(all(rule.can_add and not rule.can_edit and not rule.can_delete for rule in saved))

    def test_formation_matrix_visually_groups_rows_by_role_and_employee_scope(self):
        for resource_kind in ('equipment','fuel','labor'):
            PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='MANAGER',
                resource_kind=resource_kind,can_add=True,can_edit=True,can_delete=True)
        self.client.force_login(self.admin)

        page=self.client.get(reverse('accounts:approval_settings'))

        group=next(row for row in page.context['formation_role_groups'] if row['role_code']=='MANAGER')
        self.assertEqual(len(group['rows']),3)
        self.assertContains(page,'data-formation-role-group="MANAGER"',count=1)
        self.assertContains(page,'rowspan="3"',count=2)

    def test_existing_gpr_and_smg_rules_are_merged_without_losing_access(self):
        from django.apps import apps
        from importlib import import_module
        from apps.resources.models import BrigadeGroup

        first=BrigadeGroup.objects.create(company=self.company,name='Группа только ГПР')
        second=BrigadeGroup.objects.create(company=self.company,name='Группа только СМГ')
        PlanFormationRule.objects.create(company=self.company,process='GPR',role_code='TECH_HEAD',
            resource_kind='labor',group=first,can_add=True,can_edit=False,can_delete=False)
        PlanFormationRule.objects.create(company=self.company,process='SMG',role_code='TECH_HEAD',
            resource_kind='labor',group=second,can_add=False,can_edit=True,can_delete=False)
        import_module('apps.planning.migrations.0060_unify_gpr_smg_formation_rules').unify_rules(apps,None)
        rules=PlanFormationRule.objects.filter(company=self.company,role_code='TECH_HEAD',resource_kind='labor')
        self.assertEqual(rules.count(),4)
        self.assertEqual(set(rules.values_list('process',flat=True)),{'GPR','SMG'})
        self.assertEqual(set(rules.values_list('group_id',flat=True)),{first.pk,second.pk})
        self.assertTrue(all(rule.can_add and rule.can_edit and not rule.can_delete for rule in rules))

    def test_portal_role_change_synchronizes_open_gpr_and_smg_routes(self):
        with patch('apps.accounts.approval_assignments.sync_active') as sync:
            with self.captureOnCommitCallbacks(execute=True):
                self.first.role=Role.objects.get(code='MANAGER');self.first.save(update_fields=['role'])
        self.assertEqual({call.args[1] for call in sync.call_args_list},{'GPR','SMG'})

    def test_scope_conditions_resolve_from_most_specific_to_global(self):
        replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_first,actor=self.admin)
        replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_second,actor=self.admin,
            construction_object=self.parent)
        replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_third,actor=self.admin,camp=self.camp)
        replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_first,actor=self.admin,
            construction_object=self.parent,camp=self.camp)
        self.assertEqual(assignee(self.company,'MOVEMENT','MANAGER','MANAGER'),self.manager_first)
        self.assertEqual(assignee(self.company,'MOVEMENT','MANAGER','MANAGER',construction_object=self.child),self.manager_second)
        self.assertEqual(assignee(self.company,'MOVEMENT','MANAGER','MANAGER',construction_object=self.other,camp=self.camp),self.manager_third)
        self.assertEqual(assignee(self.company,'MOVEMENT','MANAGER','MANAGER',construction_object=self.child,camp=self.camp),self.manager_first)
        self.assertTrue(authorized(self.manager_first,'MOVEMENT','MANAGER','MANAGER',construction_object=self.child,camp=self.camp))
        self.assertFalse(authorized(self.manager_second,'MOVEMENT','MANAGER','MANAGER',construction_object=self.child,camp=self.camp))

    def test_admin_page_saves_object_and_location_condition(self):
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        response=self.client.post(url,{'process':'MOVEMENT','stage_code':'MANAGER','user':self.admin.pk,
            'construction_object':self.parent.pk,'camp':self.camp.pk})
        self.assertRedirects(response,url)
        row=ApprovalAssignment.objects.get(process='MOVEMENT',stage_code='MANAGER')
        self.assertEqual(row.construction_object,self.parent);self.assertEqual(row.camp,self.camp)
        page=self.client.get(url)
        self.assertContains(page,'Приоритет условий')
        self.assertContains(page,'Все строительные объекты')
        self.assertContains(page,'Все местонахождения')

    def test_admin_page_has_explicit_add_edit_and_delete_controls(self):
        replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_first,
            actor=self.admin,construction_object=self.parent,camp=self.camp)
        self.client.force_login(self.admin)
        page=self.client.get(reverse('accounts:approval_settings'))
        self.assertContains(page,'Добавить условие')
        self.assertContains(page,'Изменить')
        self.assertContains(page,'Удалить')
        self.assertContains(page,self.parent.name)
        self.assertContains(page,self.camp.name)

    def test_admin_can_replace_approver_in_one_rule(self):
        row=replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_first,
            actor=self.admin,construction_object=self.parent,camp=self.camp)
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        response=self.client.post(url,{'action':'save_assignment','assignment_id':row.pk,
            'user':self.manager_second.pk,'reason':'Новый ответственный'})
        self.assertRedirects(response,url)
        row.refresh_from_db()
        self.assertTrue(row.is_active);self.assertEqual(row.user,self.manager_second)
        change=row.history.first()
        self.assertEqual(change.previous_user,self.manager_first)
        self.assertEqual(change.new_user,self.manager_second)
        self.assertEqual(change.reason,'Новый ответственный')

    def test_admin_soft_deletes_rule_and_can_add_same_scope_again(self):
        row=replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_first,
            actor=self.admin,construction_object=self.parent,camp=self.camp)
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        response=self.client.post(url,{'action':'delete_assignment','assignment_id':row.pk,'reason':''})
        self.assertRedirects(response,url)
        row.refresh_from_db();self.assertTrue(row.is_active)
        response=self.client.post(url,{'action':'delete_assignment','assignment_id':row.pk,
            'reason':'Условие больше не применяется'})
        self.assertRedirects(response,url)
        row.refresh_from_db();self.assertFalse(row.is_active)
        self.assertIsNone(row.history.first().new_user)
        response=self.client.post(url,{'action':'add_assignment','process':'MOVEMENT','stage_code':'MANAGER',
            'construction_object':self.parent.pk,'camp':self.camp.pk,'user':self.manager_second.pk})
        self.assertRedirects(response,url)
        row.refresh_from_db()
        self.assertTrue(row.is_active);self.assertEqual(row.user,self.manager_second)
        self.assertEqual(ApprovalAssignment.objects.filter(company=self.company,process='MOVEMENT',
            stage_code='MANAGER',construction_object=self.parent,camp=self.camp).count(),1)

    def test_disabled_specific_rule_falls_back_to_global_rule(self):
        replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_first,actor=self.admin)
        scoped=replace(company=self.company,process='MOVEMENT',stage_code='MANAGER',user=self.manager_second,
            actor=self.admin,construction_object=self.parent)
        disable(company=self.company,assignment_id=scoped.pk,actor=self.admin,reason='Отключено')
        self.assertEqual(assignee(self.company,'MOVEMENT','MANAGER','MANAGER',
            construction_object=self.child),self.manager_first)

    def test_admin_can_add_and_remove_company_wide_observer(self):
        self.client.force_login(self.admin);url=reverse('accounts:approval_settings')
        response=self.client.post(url,{'action':'add_observer','observer':self.second.pk})
        self.assertRedirects(response,url)
        observer=ApprovalObserver.objects.get(company=self.company,user=self.second)
        self.assertContains(self.client.get(url),'Общие наблюдатели согласований')
        response=self.client.post(url,{'action':'remove_observer','observer_id':observer.pk})
        self.assertRedirects(response,url)
        self.assertFalse(ApprovalObserver.objects.filter(pk=observer.pk).exists())

    @override_settings(STAGING_MODE=False,EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        PORTAL_PUBLIC_URL='http://main.portal.example.org/')
    def test_plan_notice_goes_to_approver_and_links_to_plan_without_actions(self):
        CompanyMailSettings.objects.create(company=self.company,host='smtp.example.org',port=25,security='NONE',
            from_email='portal@example.org',portal_url='http://portal.example.org/')
        version=GlobalPlanVersion.objects.create(company=self.company,construction_object=self.parent,
            start_date=timezone.localdate(),end_date=timezone.localdate()+timedelta(days=30),version_number=1,
            title='ГПР для письма',created_by=self.admin)
        task=WorkTask.objects.create(company=self.company,key='approval:test:HR',kind='APPROVAL',title='Согласовать ГПР: должности',
            description='Должность: Электромонтёр\nКоличество: 5',target_role='HR_HEAD',assigned_to=self.first,
            created_by=self.admin,construction_object=self.parent,version=version)
        notice=ApprovalNotice.objects.create(company=self.company,process='GPR',stage_code='HR',task_id=task.pk,
            intended_user=self.first,intended_email=self.first.email)
        send_notice(notice.pk);notice.refresh_from_db()
        self.assertEqual(notice.status,'SENT');self.assertEqual(notice.delivered_to,[self.first.email])
        self.assertEqual(mail.outbox[0].to,[self.first.email]);self.assertNotIn(self.admin.email,mail.outbox[0].to)
        html=mail.outbox[0].alternatives[0].content
        self.assertNotIn('<form',html);self.assertNotIn('<textarea',html);self.assertNotIn('<button',html)
        self.assertIn('Открыть план',html);self.assertIn('Согласующий',html)
        self.assertNotIn('Временная отправка администраторам',html)
        self.assertIn('http://main.portal.example.org'+reverse('planning:global_detail',args=[version.pk]),html)
        self.assertNotIn('http://portal.example.org/',html)
        for content in [html,mail.outbox[0].body]:
            self.assertNotIn('Согласовать всех',content)
            self.assertNotIn('Не согласовать',content)
            self.assertNotIn('Что согласовывается',content)
            self.assertNotIn('/accounts/approval/action/',content)
            self.assertNotIn('Электромонтёр',content)

    @override_settings(STAGING_MODE=False,EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_observer_receives_information_without_decision_actions(self):
        ApprovalObserver.objects.create(company=self.company,user=self.second,added_by=self.admin)
        CompanyMailSettings.objects.create(company=self.company,host='smtp.example.org',port=25,security='NONE',
            from_email='portal@example.org',portal_url='http://portal.example.org/')
        task=WorkTask.objects.create(company=self.company,key='approval:observer:HR',kind='APPROVAL',
            title='Согласовать ГПР: должности',description='Должность: Электромонтёр\nКоличество: 5',
            target_role='HR_HEAD',assigned_to=self.first,created_by=self.admin)
        notice=ApprovalNotice.objects.create(company=self.company,process='GPR',stage_code='HR',task_id=task.pk,
            intended_user=self.first,intended_email=self.first.email)
        send_notice(notice.pk);notice.refresh_from_db()
        self.assertEqual(notice.status,'SENT')
        self.assertEqual({message.to[0] for message in mail.outbox},{self.first.email,self.second.email})
        observer_message=next(message for message in mail.outbox if message.to==[self.second.email])
        observer_html=observer_message.alternatives[0].content
        self.assertIn('Информационное письмо общему наблюдателю',observer_html)
        self.assertIn('Действие от вас не требуется',observer_html)
        self.assertNotIn('Согласовать</button>',observer_html)
        self.assertNotIn('/approval/action/',observer_html)

    @override_settings(APPROVAL_EMAIL_FORCE_SMTP=True, APPROVAL_EMAIL_ASYNC_ENABLED=True)
    @patch('apps.accounts.approval_mail._mailer.submit')
    def test_smtp_is_scheduled_only_after_commit(self, submit):
        from .approval_mail import _deliver
        task = WorkTask.objects.create(company=self.company, key='approval:async:HR', kind='APPROVAL',
            title='Согласовать документ', target_role='HR_HEAD', assigned_to=self.first, created_by=self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            notice = queue_task(task, 'GPR', 'HR', self.first)
            queue_task(task, 'GPR', 'HR', self.first)
            submit.assert_not_called()
        submit.assert_called_once_with(_deliver, notice.pk)
        self.assertEqual(notice.status, 'PENDING')

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend',
                       APPROVAL_EMAIL_ASYNC_ENABLED=True)
    def test_smtp_delivery_runs_outside_request_thread(self):
        from threading import Event, get_ident
        from .approval_mail import dispatch_notice
        finished = Event()
        worker_ids = []

        def record_worker(pk):
            worker_ids.append((pk, get_ident()))
            finished.set()

        with patch('apps.accounts.approval_mail.send_notice', side_effect=record_worker):
            dispatch_notice(123)
            self.assertTrue(finished.wait(5))
        self.assertEqual(len(worker_ids), 1)
        self.assertEqual(worker_ids[0][0], 123)
        self.assertNotEqual(worker_ids[0][1], get_ident())

    @override_settings(APPROVAL_EMAIL_FORCE_SMTP=True, APPROVAL_EMAIL_ASYNC_ENABLED=False)
    @patch('apps.accounts.approval_mail.send_notice')
    def test_legacy_dummy_success_is_requeued_once_for_live_staging_smtp(self,send):
        task=WorkTask.objects.create(company=self.company,key='approval:legacy-dummy:HR',kind='APPROVAL',
            title='Согласовать документ',target_role='HR_HEAD',assigned_to=self.first,created_by=self.admin)
        notice=ApprovalNotice.objects.create(company=self.company,process='GPR',stage_code='HR',task_id=task.pk,
            intended_user=self.first,intended_email=self.first.email,status='SENT',
            delivered_to=[self.admin.email],sent_at=timezone.now())
        with self.captureOnCommitCallbacks(execute=True):queue_task(task,'GPR','HR',self.first)
        notice.refresh_from_db()
        self.assertEqual(notice.status,'PENDING');self.assertEqual(notice.delivered_to,[])
        send.assert_called_once_with(notice.pk)
        notice.status='SENT';notice.delivery_backend='SMTP';notice.save(update_fields=['status','delivery_backend'])
        with self.captureOnCommitCallbacks(execute=True):queue_task(task,'GPR','HR',self.first)
        send.assert_called_once_with(notice.pk)
