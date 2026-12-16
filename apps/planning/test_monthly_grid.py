from datetime import date
from decimal import Decimal
from django.test import TestCase
from django.urls import reverse
from apps.accounts.models import User,Role,Company
from apps.resources.models import Employee,EquipmentCrewPosition
from apps.resources.position_catalog import position_for
from apps.works.models import ComplexObject
from . import test_workspace as fixtures,monthly_grid
from .models import WorkMonthAllocation,ResourceMonthAllocation,GlobalPlanVersion,WorkResourceAssignment
from .workspace_services import WorkspaceService

JAN=fixtures.JAN;FEB=fixtures.FEB;MAR=fixtures.MAR


class MonthlyGridTests(TestCase):
    setUpTestData=classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)
    def setUp(self):
        self.workspace=WorkspaceService.create(self.planner,self.obj,'Помесячный ввод',JAN,date(2026,3,31));self.version=self.workspace.baseline_version
        self.simple_row=WorkMonthAllocation.objects.create(company=self.company,version=self.version,work=self.simple,month=JAN,quantity=5)
        self.complex_row=WorkMonthAllocation.objects.create(company=self.company,version=self.version,work=self.composite,month=JAN,quantity=0,item_quantities={str(self.a.pk):'20',str(self.b.pk):'15'})
        self.position=position_for(self.brigade);Employee.objects.create(company=self.company,first_name='Тест',last_name='Сотрудник',position=self.position)
        self.people=ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=JAN,kind='labor',brigade=self.brigade,count=2,hours=160,rate=10)
        self.url=reverse('planning:workspace_months',args=[self.version.pk]);self.client.force_login(self.planner)
    def patch(self,row,month,field,value):
        model=type(row);target=model.objects.filter(version=self.version,month=month,**({'work_id':row.work_id} if isinstance(row,WorkMonthAllocation) else {'kind':row.kind,'brigade_id':row.brigade_id,'equipment_type_id':row.equipment_type_id,'equipment_number':row.equipment_number,'fuel_type':row.fuel_type,'equipment_ref':row.equipment_ref})).first()
        return {'kind':'work' if isinstance(row,WorkMonthAllocation) else 'resource','source':row.pk,'key':monthly_grid.identity(row),'month':str(month),'field':field,'value':str(value),'id':target.pk if target else '', 'revision':target.updated_at.isoformat() if target else 'missing'}
    def send(self,patches):return self.client.post(self.url,{'changes':patches},content_type='application/json')
    def test_grid_skips_inline_assignment_editor_and_reuses_monthly_items(self):
        from unittest.mock import patch
        WorkMonthAllocation.objects.create(company=self.company,version=self.version,
                                           work=self.composite,month=FEB,quantity=2)
        with patch('apps.planning.resource_editor.work_plan_volumes') as volumes, \
                patch.object(monthly_grid,'item_values',wraps=monthly_grid.item_values) as values:
            page=self.client.get(self.url)
        self.assertEqual(page.status_code,200)
        volumes.assert_not_called()
        self.assertEqual(values.call_count,2)
        self.assertContains(page,'data-grid-input')

    def test_view_renders_all_months_without_single_month_navigation(self):
        page=self.client.get(self.url);self.assertEqual(page.status_code,200)
        self.assertEqual(page.context['months'],[JAN,FEB,MAR]);self.assertContains(page,'data-grid-month="2026-03-01"')
        self.assertContains(page,'Показатель / ед.');self.assertContains(page,'Связи работ и ресурсов')
        self.assertNotContains(page,'form="allocation-editor" name="action" value="save"')
        self.assertNotContains(page,'Один месяц')
        header=page.content.decode().split('data-grid-header-scroll',1)[1].split('</thead>',1)[0]
        self.assertNotIn(reverse('planning:workspace_edit',args=[self.version.pk]),header)
        self.assertContains(page,'data-grid-delete-work',count=2)
        self.assertContains(page,'data-grid-delete-resource data-source',count=1)
        self.assertContains(page,'month-grid-delete-work',count=2)
        self.assertContains(page,'Удалить работу из плана?')
        legacy=self.client.get(reverse('planning:workspace_edit',args=[self.version.pk])+'?month=2026-01-01')
        self.assertEqual(legacy.status_code,200)
        self.assertContains(legacy,'data-month-grid')
        self.assertContains(legacy,'data-grid-month="2026-03-01"')
        self.assertContains(legacy,'весь период')
        self.assertNotContains(legacy,'Вернуться к плану за весь период')
        self.assertNotContains(legacy,'data-workbench-month-picker')

    def test_people_and_equipment_open_the_catalogue_in_a_new_tab(self):
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=JAN,kind='equipment',equipment_type=self.equipment,count=1)
        page=self.client.get(self.url);self.assertEqual(page.status_code,200)
        for route,pk in [('brigade_update',self.brigade.pk),('equipment_type_update',self.equipment.pk)]:
            self.assertContains(page,'href="'+reverse('resources:'+route,args=[pk])+'" target="_blank" rel="noopener noreferrer" data-resource-catalogue')

    def test_collapsed_resource_sections_show_period_totals(self):
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=JAN,
            kind='equipment',equipment_type=self.equipment,count=4)
        page=self.client.get(self.url);self.assertEqual(page.status_code,200)
        labor=next(section for section in page.context['sections'] if section['kind']=='labor')
        equipment=next(section for section in page.context['sections'] if section['kind']=='equipment')
        self.assertEqual(labor['period_total'],1)
        self.assertEqual(equipment['period_total'],2)
        self.assertEqual([cell['value'] for cell in labor['totals']],[2,0,0])
        self.assertEqual([cell['value'] for cell in equipment['totals']],[4,0,0])
        self.assertContains(page,'data-grid-resource-section',count=2)
        self.assertContains(page,'data-grid-section-total-period',count=2)
        self.assertContains(page,'data-grid-section-total-month="2026-01-01"',count=2)
        self.assertContains(page,'data-grid-section-total-month="2026-02-01"',count=2)
        self.assertContains(page,'data-grid-section-total-month="2026-03-01"',count=2)
        self.assertContains(page,'data-grid-section-scroll',count=2)
        self.assertContains(page,'Средняя численность')
        self.assertContains(page,'Среднее количество')

    def test_remove_resource_deletes_the_same_row_from_every_month(self):
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=FEB,kind='labor',brigade=self.brigade,count=3)
        response=self.client.post(self.url,{'action':'remove_resource','source':self.people.pk,'key':monthly_grid.identity(self.people)})
        self.assertEqual(response.status_code,302,response.content)
        self.assertFalse(self.version.resource_allocations.filter(kind='labor',brigade=self.brigade).exists())
        self.assertTrue(type(self.brigade).objects.filter(pk=self.brigade.pk).exists())

    def test_remove_work_deletes_every_month_but_keeps_catalogue_work(self):
        WorkMonthAllocation.objects.create(company=self.company,version=self.version,work=self.simple,month=FEB,quantity=8)
        response=self.client.post(self.url,{'action':'remove_work','source':self.simple_row.pk,'key':monthly_grid.identity(self.simple_row)})
        self.assertEqual(response.status_code,302,response.content)
        self.assertFalse(self.version.work_allocations.filter(work=self.simple).exists())
        self.assertTrue(type(self.simple).objects.filter(pk=self.simple.pk).exists())
        self.assertTrue(self.version.work_allocations.filter(work=self.composite).exists())

    def test_remove_work_requires_planning_rights_and_unlinked_resources(self):
        WorkResourceAssignment.objects.create(company=self.company,version=self.version,work=self.simple,position=self.position,start_date=JAN,end_date=JAN,count=1)
        payload={'action':'remove_work','source':self.simple_row.pk,'key':monthly_grid.identity(self.simple_row)}
        response=self.client.post(self.url,payload,follow=True)
        self.assertContains(response,'Сначала снимите связи этой работы с ресурсами')
        self.assertTrue(self.version.work_allocations.filter(work=self.simple).exists())
        self.client.force_login(self.manager)
        self.assertEqual(self.client.post(self.url,payload).status_code,403)
    def test_work_and_resource_rows_show_period_totals(self):
        WorkMonthAllocation.objects.create(company=self.company,version=self.version,work=self.simple,month=FEB,quantity=Decimal('7.5'))
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=FEB,kind='labor',brigade=self.brigade,count=3)
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=JAN,kind='equipment',equipment_type=self.equipment,count=2)
        ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=FEB,kind='equipment',equipment_type=self.equipment,count=4)
        page=self.client.get(self.url);self.assertEqual(page.status_code,200)
        work_section=next(section for section in page.context['sections'] if section['kind']=='work')
        simple=next(entry for group in work_section['groups'] for entry in group['entries'] if entry['metadata']['id']==self.simple.pk)
        self.assertEqual(simple['measures'][0]['total'],Decimal('12.5'))
        labor_section=next(section for section in page.context['sections'] if section['kind']=='labor')
        labor=next(entry for group in labor_section['groups'] for entry in group['entries'] if not entry.get('assignment'))
        self.assertEqual(labor['measures'][0]['total'],Decimal(2))
        self.assertEqual(labor['measures'][0]['total_mode'],'average')
        self.assertTrue(labor['measures'][0]['total_editable'])
        labor_group=next(group for group in labor_section['groups'] if labor in group['entries'])
        self.assertEqual(labor_group['period_total'],Decimal(2))
        equipment_section=next(section for section in page.context['sections'] if section['kind']=='equipment')
        self.assertEqual(equipment_section['groups'][0]['period_total'],Decimal(2))
        self.assertTrue(equipment_section['groups'][0]['entries'][0]['measures'][0]['total_editable'])
        self.assertContains(page,'data-grid-period-header')
        self.assertContains(page,'data-grid-row-total')
        self.assertContains(page,'data-grid-total-period',count=2)
        self.assertContains(page,'data-grid-total-input',count=5)
        self.assertContains(page,'Средняя численность')
        self.assertContains(page,'Среднее количество')
        self.assertContains(page,'--grid-column-count:4')
        header=page.content.decode().split('data-grid-header-scroll',1)[1].split('</thead>',1)[0]
        self.assertLess(header.index('data-grid-period-header'),header.index('Показатель / ед.'))
    def test_period_grid_flattens_redundant_single_work_package_and_keeps_finance(self):
        self.composite.name=self.a.name;self.composite.unit=self.a.unit
        self.composite.save(update_fields=['name','unit']);self.b.delete()
        for params in [{},{'work_order':'work_object'}]:
            page=self.client.get(self.url,params);self.assertEqual(page.status_code,200)
            section=next(section for section in page.context['sections'] if section['kind']=='work')
            if params:
                parent=next(parent for root in section['hierarchy_by_work'] for parent in root['packages']
                    if any(work['label']==self.a.name for work in parent['works']))
                self.assertFalse(parent['is_package'])
                work=next(work for work in parent['works'] if work['label']==self.a.name)
                self.assertEqual(work['period_total'],Decimal(20))
            else:
                branch=next(branch for root in section['hierarchy'] for obj in root['objects']
                    for branch in obj['branches'] if branch['label']==self.a.name)
                self.assertFalse(branch['is_package']);self.assertTrue(branch['collapsed_package'])
            html=page.content.decode();self.assertNotIn('Комплексная работа</span> '+self.a.name,html)
            if params:self.assertIn('data-grid-work-total-period',html)
            row=html.split(f'data-work-id="{self.composite.pk}"',1)[1].split('</tbody>',1)[0]
            self.assertIn('data-work-finance',row);self.assertIn('data-grid-delete-work',row)
    def test_atomic_save_of_different_months_creates_only_changed_cells(self):
        response=self.send([self.patch(self.simple_row,JAN,'quantity',8),self.patch(self.simple_row,FEB,'quantity','12,5'),self.patch(self.people,MAR,'count',4)])
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(response.json()['rows'],3);self.assertEqual(len(response.json()['cells']),3)
        self.assertEqual(self.version.work_allocations.get(work=self.simple,month=JAN).quantity,8)
        self.assertEqual(self.version.work_allocations.get(work=self.simple,month=FEB).quantity,Decimal('12.5'))
        self.assertFalse(self.version.work_allocations.filter(work=self.simple,month=MAR).exists())
        self.assertEqual(self.version.resource_allocations.get(kind='labor',month=MAR).count,4)
        self.people.refresh_from_db();self.assertEqual((self.people.hours,self.people.rate),(160,10))

    def test_save_returns_fresh_cell_revision_for_the_next_edit_without_reload(self):
        first=self.send([self.patch(self.simple_row,FEB,'quantity',8)])
        self.assertEqual(first.status_code,200,first.content)
        cell=first.json()['cells'][0]
        self.assertTrue(cell['id']);self.assertNotEqual(cell['revision'],'missing')
        patch=self.patch(self.simple_row,FEB,'quantity',9)
        patch.update(id=cell['id'],revision=cell['revision'])
        second=self.send([patch])
        self.assertEqual(second.status_code,200,second.content)
        self.assertEqual(self.version.work_allocations.get(work=self.simple,month=FEB).quantity,9)
    def test_partial_composite_quantities_preserve_other_components_and_reset_override(self):
        before=self.complex_row.quantity
        response=self.send([self.patch(self.complex_row,JAN,'item:'+str(self.a.pk),'30')]);self.assertEqual(response.status_code,200,response.content)
        self.complex_row.refresh_from_db();self.assertEqual(self.complex_row.item_quantities[str(self.a.pk)],'30');self.assertEqual(Decimal(self.complex_row.item_quantities[str(self.b.pk)]),15)
        self.assertIsNone(self.complex_row.daily_override)
    def test_bad_value_or_stale_cell_rolls_back_entire_batch(self):
        one=self.patch(self.simple_row,JAN,'quantity',9);bad=self.patch(self.people,FEB,'count',-1)
        self.assertEqual(self.send([one,bad]).status_code,400);self.simple_row.refresh_from_db();self.assertEqual(self.simple_row.quantity,5)
        stale=self.patch(self.simple_row,JAN,'quantity',12);self.simple_row.quantity=7;self.simple_row.save()
        self.assertEqual(self.send([self.patch(self.people,FEB,'count',3),stale]).status_code,400)
        self.assertFalse(self.version.resource_allocations.filter(month=FEB).exists())
        self.assertEqual(self.send([self.patch(self.simple_row,JAN,'quantity','')]).status_code,400)
    def test_company_roles_past_months_and_submitted_versions_are_protected(self):
        other=Company.objects.create(name='Чужая компания');user=User.objects.create_user(username='grid-outsider',company=other,role=Role.objects.get(code='ADMIN'))
        payload=self.patch(self.simple_row,JAN,'quantity',8);self.client.force_login(user);self.assertEqual(self.send([payload]).status_code,404)
        self.client.force_login(self.planner);self.version.status='SUBMITTED';GlobalPlanVersion.objects.filter(pk=self.version.pk).update(status='SUBMITTED')
        self.assertEqual(self.send([payload]).status_code,403);self.assertEqual(self.client.get(self.url).status_code,302)
    def test_grid_honors_forecast_months_and_does_not_convert_automatic_months(self):
        self.version.planning_month=FEB;self.version.scenario='BASELINE';self.version.version_kind='FORECAST';self.version.save()
        self.assertEqual(monthly_grid.editable_months(self.version),[FEB])
        self.assertEqual(self.send([self.patch(self.simple_row,JAN,'quantity',8)]).status_code,400)
        self.assertEqual(self.send([self.patch(self.simple_row,MAR,'quantity',8)]).status_code,400)
    def test_adding_a_branch_adds_selected_months_without_overwriting_existing_values(self):
        response=self.client.post(self.url,{'action':'add_work','selection':'package:'+str(self.simple.pk),'months':[str(JAN),str(FEB)]})
        self.assertEqual(response.status_code,302,response.content);self.simple_row.refresh_from_db();self.assertEqual(self.simple_row.quantity,5)
        self.assertIn(f'focus_work={self.simple.pk}',response.url)
        self.assertTrue(self.version.work_allocations.filter(work=self.simple,month=FEB,quantity=0).exists())
    def test_adding_resource_redirects_to_its_period_row(self):
        response=self.client.post(self.url,{'action':'add_resource','kind':'equipment','equipment':self.equipment.pk,'months':[str(FEB)]})
        self.assertEqual(response.status_code,302,response.content)
        row=self.version.resource_allocations.get(kind='equipment',equipment_type=self.equipment,month=FEB)
        self.assertIn('focus_key='+monthly_grid.identity(row),response.url)
    def test_adding_checked_object_scope_to_grid_uses_only_selected_work(self):
        facility=ComplexObject.objects.create(company=self.company,construction_object=self.obj,section=self.composite.section,name='УЗА 44')
        self.composite.complex_object=facility;self.composite.save(update_fields=['complex_object'])
        response=self.client.post(self.url,{'action':'add_work','selection':f'object:{facility.pk}','object_customized':'1',
            'branch_selections':[f'item:{self.b.pk}'],'months':[str(FEB)]})
        self.assertEqual(response.status_code,302,response.content)
        row=self.version.work_allocations.get(work=self.composite,month=FEB)
        self.assertEqual(row.selected_item_ids,[self.b.pk])
    def test_yearly_equipment_reads_crew_once_and_keeps_month_overrides(self):
        self.version.end_date = date(2026, 12, 31)
        self.version.save(update_fields=["end_date"])
        from .table_resource_crew import monthly_crew_brigades, MonthlyCrews
        EquipmentCrewPosition.objects.create(company=self.company, equipment_type=self.equipment,
            position=self.position, count=2)
        for month in range(1, 13):
            data = {} if month <= 6 else {'members': [{'brigade_id': self.brigade.pk, 'count': month}]}
            ResourceMonthAllocation.objects.create(company=self.company, version=self.version,
                kind='equipment', equipment_type=self.equipment, month=date(2026, month, 1), crew_data=data)
        rows = list(self.version.resource_allocations.filter(kind='equipment').order_by('month'))
        with self.assertNumQueries(2):
            self.assertEqual(monthly_crew_brigades(self.company, rows), {self.brigade.pk})
        crews = MonthlyCrews(self.company)
        first = crews.members(self.equipment, rows[0].crew_data)
        first[0]['count'] = 99
        with self.assertNumQueries(1):
            counts = [crews.members(self.equipment, row.crew_data)[0]['count'] for row in rows]
        self.assertEqual(counts, [2] * 6 + list(range(7, 13)))
        with self.assertNumQueries(0):
            self.assertEqual(crews.members(self.equipment, {'members': []}), [])

    def test_equipment_count_recalculates_monthly_crew(self):
        EquipmentCrewPosition.objects.create(company=self.company,equipment_type=self.equipment,position=self.position,count=2)
        machine=ResourceMonthAllocation.objects.create(company=self.company,version=self.version,month=JAN,kind='equipment',equipment_type=self.equipment,count=0)
        response=self.send([self.patch(machine,FEB,'count',3)]);self.assertEqual(response.status_code,200,response.content)
        labor=self.version.resource_allocations.get(month=FEB,kind='labor',brigade=self.brigade)
        self.assertEqual(labor.count,6)
        crew_cell=next(cell for cell in response.json()['cells'] if cell['kind']=='resource' and cell['key']==monthly_grid.identity(labor) and cell['month']==FEB.isoformat())
        self.assertEqual(crew_cell['values']['count'],'6')
        response=self.send([self.patch(labor,FEB,'count',1)])
        self.assertEqual(response.status_code,200,response.content)
        labor.refresh_from_db();self.assertEqual(labor.count,1)
        self.assertIn('указано 1 чел., для экипажа техники требуется 6 чел.',response.json()['warnings'][0])

    def test_manager_cannot_smuggle_work_changes_with_resource_edits(self):
        from .preparation import handoff
        estimator=User.objects.create_user(username='grid-estimator',company=self.company,role=Role.objects.get(code='ESTIMATOR'))
        handoff(self.planner,self.version,self.manager,estimator)
        self.client.force_login(self.manager)
        response=self.send([self.patch(self.people,JAN,'count',4),self.patch(self.simple_row,JAN,'quantity',99)])
        self.assertEqual(response.status_code,403);self.people.refresh_from_db();self.assertEqual(self.people.count,2)
        self.assertEqual(self.send([self.patch(self.people,JAN,'count',4)]).status_code,200)

    def test_saved_values_use_existing_daily_projection(self):
        from .workspace_services import build_workspace_snapshot
        self.assertEqual(self.send([self.patch(self.simple_row,FEB,'quantity','12.5')]).status_code,200)
        snapshot=build_workspace_snapshot(self.version)
        work=next(work for work in snapshot['works'] if work['id']==self.simple.pk)
        self.assertEqual(sum(Decimal(row['quantity']) for row in work['plans'] if row['date'].startswith('2026-02')),Decimal('12.5'))

    def test_subset_and_missing_component_permissions_are_preserved(self):
        self.complex_row.selected_item_ids=[self.a.pk];self.complex_row.item_quantities={str(self.a.pk):'20'};self.complex_row.save()
        self.assertEqual(self.send([self.patch(self.complex_row,JAN,'item:'+str(self.b.pk),3)]).status_code,400)
        self.assertEqual(self.send([self.patch(self.complex_row,FEB,'item:'+str(self.a.pk),6)]).status_code,200)
        row=self.version.work_allocations.get(month=FEB,work=self.composite)
        self.assertEqual(row.selected_item_ids,[self.a.pk]);self.assertEqual(row.quantity,0)
