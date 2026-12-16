from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.personnel.models import Camp, RecruitmentRequest
from apps.projects.models import ConstructionObject, Project
from apps.resources.models import Brigade, BrigadeGroup, Employee, Position, PositionPlanningBrigade
from apps.personnel import recruitment_request_workflow

from .approval_assignments import add
from .approval_routes import decision, ensure_template, reassign, require_route, route_preview, stage_applies
from .approval_graphs import draft_revision, publish, published_revision, validate_revision
from .models import (ApprovalAssignment, ApprovalGraphNode, ApprovalNotice, ApprovalRouteEvent,
                     Company, OneCConnection, OneCDiagnosticRun, Role, User, ZupTimesheetEntry)


class UnifiedApprovalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Единые согласования')
        cls.admin = User.objects.create_user(username='route-admin', company=cls.company,
            role=Role.objects.get(code='ADMIN'))
        cls.manager = User.objects.create_user(username='route-manager', company=cls.company,
            role=Role.objects.get(code='MANAGER'), email='manager@example.org')
        cls.manager_alt = User.objects.create_user(username='route-manager-alt', company=cls.company,
            role=Role.objects.get(code='MANAGER'), email='manager-alt@example.org')
        cls.labor = User.objects.create_user(username='route-labor', company=cls.company,
            role=Role.objects.get(code='LABOR_ECONOMIST'), email='labor@example.org')
        cls.project = Project.objects.create(company=cls.company, name='Проект')
        cls.object = ConstructionObject.objects.create(company=cls.company, project=cls.project, name='Объект')
        cls.camp = Camp.objects.create(company=cls.company, name='Местонахождение')
        cls.position = Position.objects.create(company=cls.company, name='Монтажник')

    def setUp(self):
        for person in (self.manager, self.manager_alt):
            assignment = add(company=self.company, process='RECRUITMENT', stage_code='PROJECT', user=person, actor=self.admin)
            if person == self.manager:
                assignment.is_default = True
                assignment.save(update_fields=['is_default', 'updated_at'])
        add(company=self.company, process='RECRUITMENT', stage_code='LABOR', user=self.labor, actor=self.admin)

    def request(self):
        return RecruitmentRequest.objects.create(company=self.company, construction_object=self.object,
            camp=self.camp, position='Монтажник', position_ref=self.position, quantity=1,
            required_on=timezone.localdate(), created_by=self.admin)

    def selections(self, project=None):
        return {'PROJECT': [project or self.manager.pk], 'LABOR': [self.labor.pk]}

    def test_route_is_snapshotted_and_next_stage_starts_after_decision(self):
        row = self.request()
        instance = recruitment_request_workflow.submit(row, self.admin, self.selections())
        # submit returns the document; its immutable route is available through the instance relation.
        instance = row.company.approval_route_instances.get(process='RECRUITMENT', document_id=str(row.pk))
        self.assertEqual(instance.snapshot['stages'][0]['assignees'], [self.manager.pk])
        self.assertEqual(instance.stages.get(code='PROJECT').status, 'PENDING')
        self.assertEqual(instance.stages.get(code='LABOR').status, 'WAITING')
        decision(instance, 'PROJECT', self.manager, True, 'Согласовано')
        self.assertEqual(instance.stages.get(code='PROJECT').status, 'APPROVED')
        self.assertEqual(instance.stages.get(code='LABOR').status, 'PENDING')

    def test_incomplete_required_route_is_blocked(self):
        row = self.request()
        self.company.approval_assignments.filter(process='RECRUITMENT', stage_code='LABOR').update(is_active=False)
        with self.assertRaisesMessage(ValidationError, 'Главный эксперт'):
            require_route(row, 'RECRUITMENT')

    def test_new_route_pool_uses_previous_day_timesheet(self):
        present = Employee.objects.create(company=self.company, last_name='Работающий', first_name='Руководитель')
        absent = Employee.objects.create(company=self.company, last_name='Отсутствующий', first_name='Руководитель')
        labor = Employee.objects.create(company=self.company, last_name='Работающий', first_name='Эксперт')
        self.manager.timesheet_employee = present
        self.manager.save(update_fields=['timesheet_employee'])
        self.manager_alt.timesheet_employee = absent
        self.manager_alt.save(update_fields=['timesheet_employee'])
        self.labor.timesheet_employee = labor
        self.labor.save(update_fields=['timesheet_employee'])
        yesterday = timezone.localdate() - timedelta(days=1)
        connection = OneCConnection.objects.create(company=self.company)
        run = OneCDiagnosticRun.objects.create(
            connection=connection, server=connection.server, database=connection.database,
            status='DONE', report={'timesheets_import': True,
                'from_date': yesterday.isoformat(), 'to_date': yesterday.isoformat()},
        )
        for employee in (present, labor):
            ZupTimesheetEntry.objects.create(company=self.company, employee=employee, date=yesterday,
                source_key='work', time_code='Я', hours=8, is_present=True, import_run=run)

        preview = route_preview(self.request(), 'RECRUITMENT')
        project = next(item for item in preview if item['code'] == 'PROJECT')
        self.assertEqual([user.pk for user in project['pool']], [self.manager.pk])
        self.assertEqual([user.pk for user in project['selected']], [self.manager.pk])

        with self.assertRaisesMessage(ValidationError, 'вне допустимого пула'):
            route_preview(self.request(), 'RECRUITMENT', self.selections(self.manager_alt.pk))

    def test_office_fallback_and_explicit_admin_override_stay_within_pool(self):
        from .approval_routes import start
        for person, code in ((self.manager, 'ОТ'), (self.manager_alt, 'Я')):
            employee = Employee.objects.create(company=self.company, last_name=person.username)
            person.timesheet_employee = employee
            person.save(update_fields=['timesheet_employee'])
            ZupTimesheetEntry.objects.create(company=self.company, employee=employee,
                date=timezone.localdate()-timedelta(days=16), source_key=code,
                time_code=code, is_present=code == 'Я')
        row = self.request()
        project = next(r for r in route_preview(row, 'RECRUITMENT', actor=self.admin) if r['code']=='PROJECT')
        self.assertEqual(project['selected'], [self.manager_alt])
        with self.assertRaises(ValidationError):
            require_route(row, 'RECRUITMENT', self.selections(), actor=self.manager_alt)
        with self.assertRaises(ValidationError):
            require_route(row, 'RECRUITMENT', self.selections(self.admin.pk), actor=self.admin)
        instance = start(row, 'RECRUITMENT', self.admin, self.selections())
        project = next(r for r in instance.snapshot['stages'] if r['code']=='PROJECT')
        self.assertEqual(project['assignees'], [self.manager.pk])
        self.assertTrue(project['attendance'][0]['manual'])
        self.assertIn('отпуск', project['attendance'][0]['note'])

    def test_route_snapshot_records_timesheet_date(self):
        row = self.request()
        recruitment_request_workflow.submit(row, self.admin, self.selections())
        instance = row.company.approval_route_instances.get(process='RECRUITMENT', document_id=str(row.pk))
        expected = (timezone.localdate() - timedelta(days=1)).isoformat()
        self.assertEqual(instance.snapshot['timesheet_day'], expected)

    def test_all_rule_waits_for_every_selected_person(self):
        template = ensure_template(self.company, 'RECRUITMENT', self.admin)
        project_stage = template.stages.get(code='PROJECT')
        project_stage.decision_rule = 'ALL'
        project_stage.save(update_fields=['decision_rule', 'updated_at'])
        row = self.request()
        recruitment_request_workflow.submit(row, self.admin, {
            'PROJECT': [self.manager.pk, self.manager_alt.pk], 'LABOR': [self.labor.pk]})
        instance = self.company.approval_route_instances.get(process='RECRUITMENT', document_id=str(row.pk))
        recruitment_request_workflow.decide(self.manager, row, True)
        row.refresh_from_db()
        self.assertEqual(row.approval_status, 'PROJECT_APPROVAL')
        self.assertEqual(instance.stages.get(code='PROJECT').status, 'PENDING')
        recruitment_request_workflow.decide(self.manager_alt, row, True)
        row.refresh_from_db()
        self.assertEqual(row.approval_status, 'LABOR_APPROVAL')
        self.assertEqual(instance.stages.get(code='PROJECT').status, 'APPROVED')

    def test_reassignment_invalidates_old_link_and_preserves_audit(self):
        row = self.request()
        recruitment_request_workflow.submit(row, self.admin, self.selections())
        instance = self.company.approval_route_instances.get(process='RECRUITMENT', document_id=str(row.pk))
        old_notice = ApprovalNotice.objects.get(process='RECRUITMENT', stage_code='PROJECT',
            intended_user=self.manager)
        replacement = reassign(instance, 'PROJECT', self.manager, self.manager_alt, self.admin, 'Отпуск')
        old_notice.refresh_from_db()
        self.assertIsNotNone(old_notice.invalidated_at)
        self.assertIsNotNone(replacement.task_id)
        self.assertTrue(ApprovalNotice.objects.filter(process='RECRUITMENT', stage_code='PROJECT',
            intended_user=self.manager_alt, invalidated_at__isnull=True).exists())
        event = ApprovalRouteEvent.objects.get(instance=instance, event='REASSIGN')
        self.assertEqual((event.previous_user, event.new_user, event.comment),
            (self.manager, self.manager_alt, 'Отпуск'))

    def test_position_group_conditions_use_relations_not_text(self):
        drivers = BrigadeGroup.objects.create(company=self.company, name='Водительский состав')
        sbo = BrigadeGroup.objects.create(company=self.company, name='СБО')
        driver_brigade = Brigade.objects.create(company=self.company, name='Водители', group=drivers)
        sbo_brigade = Brigade.objects.create(company=self.company, name='Работники СБО', group=sbo)
        driver_mapping = PositionPlanningBrigade.objects.get(brigade=driver_brigade)
        sbo_mapping = PositionPlanningBrigade.objects.get(brigade=sbo_brigade)
        template = ensure_template(self.company, 'MOVEMENT', self.admin)
        self.assertFalse(template.stages.filter(code='SBO_RMM').exists())
        sbo_stage = template.stages.get(code='SBO')
        rmm_stage = template.stages.get(code='RMM')
        self.assertEqual(set(sbo_stage.position_groups.values_list('name',flat=True)),{'СБО'})
        self.assertEqual(set(rmm_stage.position_groups.values_list('name',flat=True)),{'Водительский состав'})
        self.assertTrue(sbo_stage.include_ungrouped)
        self.assertTrue(rmm_stage.include_ungrouped)
        document = self.request()
        document.position_ref = driver_mapping.position
        self.assertTrue(stage_applies(rmm_stage, document))
        self.assertFalse(stage_applies(sbo_stage, document))
        self.assertFalse(stage_applies(template.stages.get(code='DINING'), document))
        self.assertFalse(stage_applies(template.stages.get(code='AHO'), document))
        document.position_ref = sbo_mapping.position
        self.assertTrue(stage_applies(sbo_stage, document))
        self.assertFalse(stage_applies(rmm_stage, document))
        document.position_ref = self.position
        self.assertTrue(stage_applies(sbo_stage, document))
        self.assertTrue(stage_applies(rmm_stage, document))

    def test_migration_splits_sbo_from_rmm_and_preserves_configured_approver(self):
        from django.apps import apps
        from django.db import connection
        from importlib import import_module
        from types import SimpleNamespace
        sbo = BrigadeGroup.objects.create(company=self.company, name='СБО')
        drivers = BrigadeGroup.objects.create(company=self.company, name='Водительский состав')
        template = ensure_template(self.company, 'MOVEMENT', self.admin)
        old_stage = template.stages.get(code='SBO')
        old_stage.code='SBO_RMM';old_stage.name='СБО и РММ';old_stage.is_required=False
        old_stage.save(update_fields=['code','name','is_required','updated_at'])
        rmm_stage = template.stages.get(code='RMM')
        rmm_stage.code = 'RMM_MECHANIZATION'
        rmm_stage.save()
        rmm_stage.position_groups.set([sbo])
        assignment = ApprovalAssignment.objects.create(company=self.company, process='MOVEMENT',
            stage_code='SBO_RMM', user=self.manager, changed_by=self.admin)
        graph = published_revision(template, self.admin)
        node = graph.nodes.get(stage=old_stage)

        migration = import_module('apps.accounts.migrations.0073_split_movement_sbo_rmm_stage')
        migration.split_stage(apps, SimpleNamespace(connection=connection))

        old_stage.refresh_from_db();rmm_stage.refresh_from_db();assignment.refresh_from_db();node.refresh_from_db()
        self.assertEqual((old_stage.code,old_stage.name,old_stage.is_required),('SBO','СБО',True))
        self.assertEqual(set(old_stage.position_groups.values_list('pk',flat=True)),{sbo.pk})
        self.assertTrue(old_stage.include_ungrouped)
        self.assertEqual(set(rmm_stage.position_groups.values_list('pk',flat=True)),{drivers.pk})
        self.assertTrue(rmm_stage.include_ungrouped)
        self.assertEqual(assignment.stage_code,'SBO')
        self.assertEqual(node.name,'СБО')

    def test_center_contains_required_tabs(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('accounts:approval_center'))
        self.assertEqual(response.status_code, 200)
        for label in ('Требуют моего решения', 'Все согласования', 'История',
                      'Настройки маршрутов', 'Матрица ГПР/СМГ', 'Шаблоны заданий', 'Письма'):
            self.assertContains(response, label)

    def test_formation_matrix_is_available_in_unified_center_only_to_admin(self):
        url = reverse('accounts:approval_center')
        self.client.force_login(self.admin)
        response = self.client.get(url + '?tab=formation')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['active_tab'], 'formation')
        self.assertContains(response, 'Матрица формирования и корректировки ГПР/СМГ')
        self.assertContains(response, 'Добавить правило корректировки')
        self.assertContains(response, reverse('accounts:approval_settings') + '?return_to=center')

        requester = User.objects.create_user(username='route-requester', company=self.company,
            role=Role.objects.get(code='RECRUITMENT_REQUESTER'))
        self.client.force_login(requester)
        response = self.client.get(url + '?tab=formation')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['active_tab'], 'mine')
        self.assertNotContains(response, 'Матрица ГПР/СМГ')

    def test_graph_has_explicit_entry_and_is_frozen_in_document_snapshot(self):
        template = ensure_template(self.company, 'RECRUITMENT', self.admin)
        graph = published_revision(template, self.admin)
        self.assertTrue(graph.nodes.filter(node_type='ENTRY').exists())
        self.assertTrue(graph.nodes.filter(node_type='END').exists())
        row = self.request()
        recruitment_request_workflow.submit(row, self.admin, self.selections())
        instance = self.company.approval_route_instances.get(process='RECRUITMENT', document_id=str(row.pk))
        self.assertEqual(instance.snapshot['graph']['revision_id'], graph.pk)
        self.assertTrue(instance.snapshot['graph']['edges'])

    def test_graph_draft_is_validated_before_publication(self):
        template = ensure_template(self.company, 'RECRUITMENT', self.admin)
        draft = draft_revision(template, self.admin)
        ApprovalGraphNode.objects.create(revision=draft, key='BROKEN', node_type='CONDITION',
            name='Оторванное условие', x=100, y=100)
        self.assertTrue(any('Оторванное условие' in error for error in validate_revision(draft)))
        with self.assertRaises(ValidationError):
            publish(draft, self.admin)

    def test_graph_view_is_available_in_route_settings(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('accounts:approval_center') + '?tab=settings&view=graph')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Создать черновик')
        self.assertContains(response, 'Точка входа')
        self.assertContains(response, 'data-graph-zoom-in')
        self.assertContains(response, 'data-graph-zoom-out')
        self.assertContains(response, 'data-graph-fit')
        self.assertContains(response, 'data-graph-download')
        self.assertContains(response, 'Скачать PNG')
        self.assertContains(response, 'По размеру')
        self.assertContains(response, 'accounts/approval_graph.js')

    def test_document_graph_uses_the_same_zoomable_viewer(self):
        row = self.request()
        recruitment_request_workflow.submit(row, self.admin, self.selections())
        instance = self.company.approval_route_instances.get(process='RECRUITMENT', document_id=str(row.pk))
        self.client.force_login(self.admin)
        response = self.client.get(reverse('accounts:approval_detail', args=[instance.pk]) + '?view=graph')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-approval-graph')
        self.assertContains(response, 'data-graph-zoom-in')
        self.assertContains(response, 'data-graph-fit')
        self.assertContains(response, 'data-graph-download')
        self.assertContains(response, 'Скачать PNG')
        self.assertContains(response, 'accounts/approval_graph.js')

    def test_route_settings_submenu_shows_only_selected_process(self):
        self.client.force_login(self.admin)
        url = reverse('accounts:approval_center')
        response = self.client.get(url + '?tab=settings&view=table&process=GPR')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['settings_process'], 'GPR')
        self.assertEqual(len(response.context['routes']), 1)
        self.assertEqual(response.context['routes'][0]['route'].process, 'GPR')
        self.assertNotContains(response, 'href="?tab=settings&amp;view=table&amp;process=SMG"')
        self.assertContains(response, 'ГПР / СМГ')
        for code, label in ApprovalAssignment.PROCESS_CHOICES:
            if code == 'SMG':
                continue
            self.assertContains(response,
                f'href="?tab=settings&amp;view=table&amp;process={code}"')
            self.assertContains(response, label)
        self.assertContains(response,
            'href="?tab=settings&amp;view=graph&amp;process=GPR"')

    def test_plan_settings_share_table_graph_and_separate_document_snapshots(self):
        from apps.planning.models import DailySchedule, GlobalPlanVersion
        from .approval_routes import start

        self.client.force_login(self.admin)
        url = reverse('accounts:approval_center') + '?tab=settings&process=SMG'
        route = ensure_template(self.company, 'SMG', self.admin)
        self.assertEqual(route, ensure_template(self.company, 'GPR'))
        page = self.client.get(url + '&view=graph')
        self.assertEqual(page.context['settings_process'], 'GPR')
        self.assertContains(page, 'Граф маршрута ГПР / СМГ')
        self.assertEqual(page.context['routes'][0]['graph'], published_revision(route))

        plan = GlobalPlanVersion(pk=123, company=self.company, construction_object=self.object, title='План')
        schedule = DailySchedule(pk=123, company=self.company, construction_object=self.object, name='График')
        selections = {stage.code: [self.admin.pk] for stage in route.stages.all()}
        first = start(plan, 'GPR', self.admin, selections)
        stage = route.stages.get(code='RMM')
        response = self.client.post(url, {
            'action': 'save_stage', 'stage_id': stage.pk, 'name': 'Проверка РММ',
            'position': '10', 'launch_mode': 'PARALLEL', 'parallel_group': 'PLAN_SERVICES',
            'decision_rule': 'ALL', 'is_active': 'on', 'is_required': 'on',
            'construction_object': self.object.pk,
        })
        self.assertIn('process=GPR', response.url)
        stage.refresh_from_db()
        self.assertEqual(stage.construction_object_id, self.object.pk)
        from apps.planning.approval_route import configured_stages
        for document in (plan, schedule):
            self.assertEqual(dict(configured_stages(document))['RMM'][0], 'Проверка РММ')
        second = start(schedule, 'SMG', self.admin, selections)
        first.refresh_from_db()
        self.assertEqual(first.status, 'ACTIVE')
        self.assertEqual(first.template_id, second.template_id)
        self.assertEqual(first.snapshot['process'], 'GPR')
        self.assertEqual(second.snapshot['process'], 'SMG')
        self.assertEqual(first.stages.get(code='RMM').decision_rule, 'ANY')
        self.assertEqual(second.stages.get(code='RMM').decision_rule, 'ALL')
        self.assertEqual(second.stages.get(code='RMM').name, 'Проверка РММ')

    def test_legacy_plan_templates_prefer_gpr_and_preserve_smg_history(self):
        from .models import ApprovalRouteTemplate
        from apps.planning.task_templates import catalogue

        route = ensure_template(self.company, 'GPR', self.admin)
        legacy = ApprovalRouteTemplate.objects.create(company=self.company, process='SMG', name='Старый СМГ')
        self.assertEqual(ensure_template(self.company, 'SMG'), route)
        self.client.force_login(self.admin)
        page = self.client.post(reverse('accounts:approval_center') + '?tab=settings&process=SMG',
                                {'action': 'create_graph_draft', 'route_id': legacy.pk})
        self.assertEqual(page.status_code, 404)
        self.assertFalse(legacy.graph_revisions.exists())
        items = catalogue(self.company)['approval_task_templates']
        self.assertEqual(sum(row['source'] == 'ГПР / СМГ' for row in items), 8)
        route.is_active = False
        route.save()
        self.assertEqual(ensure_template(self.company, 'GPR'), legacy)

    def test_graph_pool_add_returns_to_the_same_graph_node(self):
        self.client.force_login(self.admin)
        template = ensure_template(self.company, 'RECRUITMENT', self.admin)
        graph = published_revision(template, self.admin)
        node = graph.nodes.filter(stage__isnull=False).select_related('stage').first()
        url = reverse('accounts:approval_center')

        page = self.client.get(url + '?tab=settings&view=graph&process=RECRUITMENT')
        self.assertContains(page, 'name="return_view" value="graph"')
        self.assertContains(page, f'name="return_anchor" value="graph-node-{node.pk}"')

        response = self.client.post(url + '?tab=settings&view=graph&process=RECRUITMENT', {
            'action': 'add_pool',
            'stage_id': node.stage_id,
            'user_id': self.manager_alt.pk,
            'return_view': 'graph',
            'return_anchor': f'graph-node-{node.pk}',
        })
        self.assertRedirects(
            response,
            url + f'?tab=settings&view=graph&process=RECRUITMENT#graph-node-{node.pk}',
            fetch_redirect_response=False,
        )

    def test_graph_node_displays_people_and_conditions_and_opens_dialog(self):
        self.client.force_login(self.admin)
        template = ensure_template(self.company, 'RECRUITMENT', self.admin)
        node = published_revision(template, self.admin).nodes.get(stage__code='PROJECT')
        node.stage.camp = self.camp
        node.stage.save()
        url = reverse('accounts:approval_center') + '?tab=settings&view=graph&process=RECRUITMENT'
        page = self.client.get(url)
        self.assertContains(page, f'data-open-editor="graph-node-{node.pk}"')
        self.assertNotContains(page, f'href="#graph-node-{node.pk}"')
        html = page.content.decode()
        svg = html.split('data-graph-content>')[1].split('</svg>')[0]
        self.assertIn('route-manager +1', svg)
        self.assertIn(self.camp.name, svg)
        dialog = html.split(f'<dialog class="graph-editor" id="graph-node-{node.pk}"')[1].split('</dialog>')[0]
        for field in ('user_id', 'camp', 'construction_object', 'position_groups'):
            self.assertIn(f'name="{field}"', dialog)

    def test_graph_save_rmm_groups_updates_incoming_rule(self):
        self.client.force_login(self.admin)
        BrigadeGroup.objects.create(company=self.company, name='Водительский состав')
        group = BrigadeGroup.objects.create(company=self.company, name='РММ')
        route = ensure_template(self.company, 'MOVEMENT', self.admin)
        node = published_revision(route, self.admin).nodes.get(stage__code='RMM')
        stage = node.stage
        url = reverse('accounts:approval_center') + '?tab=settings&view=graph&process=MOVEMENT'
        anchor = f'graph-node-{node.pk}'
        data = dict(action='save_stage', stage_id=stage.pk, name=stage.name, position=stage.position,
                    launch_mode=stage.launch_mode, parallel_group=stage.parallel_group,
                    decision_rule=stage.decision_rule, is_required='on', is_active='on',
                    position_groups=[group.pk], return_view='graph', return_anchor=anchor)
        for ungrouped in (True, False):
            if ungrouped:
                data['include_ungrouped'] = 'on'
            else:
                data.pop('include_ungrouped')
            response = self.client.post(url, data)
            self.assertEqual(response.url, url + '#' + anchor)
            stage.refresh_from_db()
            self.assertEqual(list(stage.position_groups.all()), [group])
            self.assertEqual(stage.include_ungrouped, ungrouped)
            html = self.client.get(url).content.decode()
            dialog = html.split(f'<dialog class="graph-editor" id="{anchor}"')[1].split('</dialog>')[0]
            self.assertIn(f'id="graph-stage-{node.pk}" data-stage-form', dialog)
            self.assertIn(f'form="graph-stage-{node.pk}">Сохранить изменения', dialog)
            self.assertIn('data-stage-discard', dialog)
            rule = 'РММ или без группы' if ungrouped else 'РММ'
            self.assertIn(f'<strong>{rule}</strong>', dialog)

    def test_graph_transition_condition_can_only_be_edited_in_draft(self):
        self.client.force_login(self.admin)
        template = ensure_template(self.company, 'RECRUITMENT', self.admin)
        published = published_revision(template, self.admin)
        draft = draft_revision(template, self.admin)
        url = reverse('accounts:approval_center') + '?tab=settings&view=graph&process=RECRUITMENT'

        def update(graph):
            edge = graph.edges.get(source__stage__code='PROJECT')
            response = self.client.post(url, {
                'action': 'save_graph_edge', 'revision_id': graph.pk, 'edge_id': edge.pk,
                'source_id': edge.source_id, 'target_id': edge.target_id,
                'condition_choice': f'CAMP:{self.camp.pk}', 'condition_label': 'Условие',
                'return_anchor': f'graph-node-{edge.source_id}',
            })
            edge.refresh_from_db()
            return response, edge

        response, edge = update(published)
        self.assertEqual(response.status_code, 404)
        self.assertFalse(edge.condition)
        response, edge = update(draft)
        self.assertRedirects(response, url + f'#graph-node-{edge.source_id}', fetch_redirect_response=False)
        self.assertEqual(edge.condition, {'field': 'CAMP', 'value': str(self.camp.pk)})
        self.assertContains(self.client.get(url), f'{self.camp.name} · Условие')

    def test_parallel_branch_shows_target_stage_conditions_on_its_line(self):
        self.client.force_login(self.admin)
        BrigadeGroup.objects.create(company=self.company, name='Водительский состав')
        BrigadeGroup.objects.create(company=self.company, name='СБО')
        template = ensure_template(self.company, 'MOVEMENT', self.admin)
        graph = published_revision(template, self.admin)
        rmm = graph.nodes.get(stage__code='RMM')
        sbo = graph.nodes.get(stage__code='SBO')
        url = reverse('accounts:approval_center') + '?tab=settings&view=graph&process=MOVEMENT'

        def line_to(page, node):
            return page.content.decode().split(f'data-target="{node.pk}">')[1].split('</g>')[0]

        page = self.client.get(url)
        self.assertIn('Параллельный запуск → РММ · Водительский состав или без группы',
                      line_to(page, rmm))
        self.assertNotIn('Водительский состав', line_to(page, sbo))
        self.assertIn('СБО или без группы', line_to(page, sbo))
        self.assertNotContains(page, 'Без условий')
        rmm.stage.include_ungrouped = False
        rmm.stage.save()
        edge = graph.edges.get(target=rmm)
        edge.condition = {'field': 'MOVEMENT_KIND', 'value': 'ARRIVAL'}
        edge.save()
        updated = line_to(self.client.get(url), rmm)
        self.assertIn('Заезд и Водительский состав', updated)
        self.assertNotIn('без группы', updated)

    def configure_lead(self):
        third = User.objects.create_user(username='manager-third', company=self.company, role=self.manager.role)
        add(company=self.company, process='RECRUITMENT', stage_code='PROJECT', user=third, actor=self.admin)
        stage = ensure_template(self.company, 'RECRUITMENT', self.admin).stages.get(code='PROJECT')
        stage.decision_rule = 'LEAD_ONE'
        stage.lead_user = self.manager
        stage.save()
        return stage, third

    def test_lead_and_one_in_either_order(self):
        from django.core.exceptions import PermissionDenied
        template, third = self.configure_lead()
        for first, last in [(self.manager_alt, self.manager), (self.manager, self.manager_alt)]:
            row = self.request()
            recruitment_request_workflow.submit(row, self.admin, self.selections(third.pk))
            instance = self.company.approval_route_instances.get(document_id=str(row.pk))
            stage = instance.stages.get(code='PROJECT')
            self.assertEqual(stage.assignees.count(), 3)
            decision(instance, 'PROJECT', first, True)
            stage.refresh_from_db()
            self.assertEqual(stage.status, 'PENDING')
            with self.assertRaises(PermissionDenied):
                decision(instance, 'PROJECT', self.admin, True)
            if first == self.manager_alt:
                with self.assertRaises(PermissionDenied):
                    decision(instance, 'PROJECT', third, True)
            decision(instance, 'PROJECT', last, True)
            stage.refresh_from_db()
            self.assertEqual(stage.status, 'APPROVED')
            self.assertEqual(stage.assignees.get(user=third).status, 'CANCELLED')
            self.assertEqual(instance.stages.get(code='LABOR').status, 'PENDING')

    def test_lead_reassignment_keeps_two_distinct_votes_and_snapshot(self):
        template, third = self.configure_lead()
        row = self.request()
        recruitment_request_workflow.submit(row, self.admin)
        instance = self.company.approval_route_instances.get(document_id=str(row.pk))
        reassign(instance, 'PROJECT', self.manager, self.manager_alt, self.admin, 'Замещение')
        self.assertEqual(instance.snapshot['stages'][0]['lead_user_id'], self.manager.pk)
        self.assertEqual(instance.stages.get(code='PROJECT').lead_user_id, self.manager_alt.pk)
        with self.assertRaises(ValidationError):
            reassign(instance, 'PROJECT', self.manager_alt, third, self.admin, 'Нет второго')
        recruitment_request_workflow.decide(third, row, True)
        row.refresh_from_db()
        self.assertEqual(row.approval_status, 'PROJECT_APPROVAL')
        recruitment_request_workflow.decide(self.manager_alt, row, True)
        row.refresh_from_db()
        self.assertEqual(row.approval_status, 'LABOR_APPROVAL')

    def test_lead_must_be_available_and_have_another_voter(self):
        template, third = self.configure_lead()
        self.company.approval_assignments.filter(user__in=[third, self.manager_alt]).update(is_active=False)
        with self.assertRaisesMessage(ValidationError, 'ещё один'):
            require_route(self.request(), 'RECRUITMENT')
        self.company.approval_assignments.filter(user=self.manager).update(is_active=False)
        with self.assertRaisesMessage(ValidationError, 'Обязательный согласующий недоступен'):
            require_route(self.request(), 'RECRUITMENT')

    def test_lead_setting_rejects_nonmember_and_marks_chosen_user(self):
        self.client.force_login(self.admin)
        stage = ensure_template(self.company, 'RECRUITMENT', self.admin).stages.get(code='PROJECT')
        url = reverse('accounts:approval_center') + '?tab=settings&view=graph&process=RECRUITMENT'
        data = dict(action='save_stage', stage_id=stage.pk, name=stage.name, position=stage.position,
                    launch_mode=stage.launch_mode, decision_rule='LEAD_ONE', is_required='on', is_active='on',
                    return_view='graph', lead_user=self.labor.pk)
        self.client.post(url, data)
        stage.refresh_from_db()
        self.assertIsNone(stage.lead_user_id)
        data['lead_user'] = self.manager_alt.pk
        self.client.post(url, data)
        stage.refresh_from_db()
        self.assertEqual(stage.lead_user_id, self.manager_alt.pk)
        self.assertContains(self.client.get(url), 'Обязательный + один из остальных')

    def test_movement_partial_vote_does_not_open_next_gate(self):
        from apps.personnel import departure_workflow
        from apps.personnel.models import Person, MovementReviewRequest
        stage = ensure_template(self.company, 'MOVEMENT', self.admin).stages.get(code='MANAGER')
        stage.lead_user = self.manager
        stage.decision_rule = 'LEAD_ONE'
        stage.save()
        for user in (self.manager, self.manager_alt):
            add(company=self.company, process='MOVEMENT', stage_code='MANAGER', user=user, actor=self.admin)
        person = Person.objects.create(company=self.company, full_name='Сотрудник')
        row = MovementReviewRequest.objects.create(company=self.company, person=person, kind='ARRIVAL',
            to_camp=self.camp, requested_by=self.admin, movement_date=timezone.localdate(), status='PENDING_APPROVAL')
        departure_workflow.create_approval(row)
        departure_workflow.decide(self.manager_alt, row, True, step='MANAGER')
        row.refresh_from_db()
        self.assertEqual(departure_workflow.active_route_roles(row), {'MANAGER'})
        self.assertEqual(row.approval_route['MANAGER']['assignees'], [self.manager.pk])

    def test_mechanization_waits_for_assignment_then_requires_its_own_vote(self):
        from apps.accounts.approval_routes import start
        from apps.personnel.models import Person, MovementReviewRequest
        person = Person.objects.create(company=self.company, full_name='Водитель')
        row = MovementReviewRequest.objects.create(company=self.company, person=person, kind='ARRIVAL',
            to_camp=self.camp, requested_by=self.admin, movement_date=timezone.localdate(), status='PENDING_APPROVAL')
        add(company=self.company, process='MOVEMENT', stage_code='RMM', user=self.manager, actor=self.admin)
        template = ensure_template(self.company, 'MOVEMENT', self.admin)
        graph = published_revision(template, self.admin)
        graph.number = 2
        graph.save()
        template.stages.exclude(code__in=['RMM', 'MECHANIZATION']).update(is_required=False)
        self.assertFalse(validate_revision(graph))
        first = start(row, 'MOVEMENT', self.admin)
        self.assertEqual(first.stages.get(code='MECHANIZATION').status, 'SKIPPED')
        self.assertEqual(first.stages.get(code='RMM').status, 'PENDING')
        add(company=self.company, process='MOVEMENT', stage_code='MECHANIZATION', user=self.manager_alt,
            actor=self.admin, camp=self.camp)
        decision(first, 'RMM', self.manager, True)
        first.refresh_from_db()
        self.assertEqual(first.status, 'APPROVED')
        second = start(row, 'MOVEMENT', self.admin, round_number=2)
        self.assertEqual(second.stages.get(code='MECHANIZATION').status, 'PENDING')
        decision(second, 'RMM', self.manager, True)
        second.refresh_from_db()
        self.assertEqual(second.status, 'ACTIVE')
        decision(second, 'MECHANIZATION', self.manager_alt, True)
        second.refresh_from_db()
        self.assertEqual(second.status, 'APPROVED')

    def test_split_keeps_pool_in_rmm_and_copies_branches_and_conditions(self):
        from django.apps import apps
        from django.db import connection
        from importlib import import_module
        from types import SimpleNamespace
        from apps.personnel.departure_workflow import COMBINED_ROUTE, initial_route, route_summary
        drivers = BrigadeGroup.objects.create(company=self.company, name='Водительский состав')
        template = ensure_template(self.company, 'MOVEMENT', self.admin)
        template.stages.get(code='MECHANIZATION').delete()
        old = template.stages.get(code='RMM')
        old.code = 'RMM_MECHANIZATION'
        old.name = 'РММ и механизация'
        old.save()
        member = ApprovalAssignment.objects.create(company=self.company, process='MOVEMENT', stage_code=old.code,
            user=self.manager, camp=self.camp, is_default=True)
        graph = published_revision(template, self.admin)
        edge = graph.edges.get(target__stage=old)
        edge.condition = {'field': 'MOVEMENT_KIND', 'value': 'ARRIVAL'}
        edge.save()
        draft = draft_revision(template, self.admin)
        migration = import_module('apps.accounts.migrations.0075_split_movement_mechanization')
        migration.split_mechanization(apps, SimpleNamespace(connection=connection))
        member.refresh_from_db()
        self.assertEqual((member.stage_code, member.camp, member.is_default), ('RMM', self.camp, True))
        self.assertFalse(self.company.approval_assignments.filter(stage_code='MECHANIZATION').exists())
        mech = template.stages.get(code='MECHANIZATION')
        self.assertEqual(list(mech.position_groups.all()), [drivers])
        for revision in (graph, draft):
            rmm = revision.nodes.get(stage__code='RMM')
            branch = revision.nodes.get(stage=mech)
            self.assertEqual((rmm.name, branch.name), ('РММ', 'Механизация'))
            self.assertEqual(branch.y, rmm.y + 105)
            self.assertEqual(branch.incoming_edges.get().source_id, rmm.incoming_edges.get().source_id)
            self.assertEqual(branch.incoming_edges.get().condition, edge.condition)
            self.assertEqual(branch.outgoing_edges.get().target_id, rmm.outgoing_edges.get().target_id)
        legacy = SimpleNamespace(approval_route=initial_route(COMBINED_ROUTE), status='PENDING_APPROVAL')
        codes = [item['code'] for item in route_summary(legacy)]
        self.assertIn('RMM_MECHANIZATION', codes)
        self.assertNotIn('MECHANIZATION', codes)
