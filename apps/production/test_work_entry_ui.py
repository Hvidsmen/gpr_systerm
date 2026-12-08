from datetime import timedelta
from decimal import Decimal
from django.test import TestCase
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from uuid import uuid4
from pathlib import Path
from apps.works.models import ComplexObject, MeasurementUnit, ProjectWork, ProjectWorkItem
from apps.projects.models import ConstructionObject,Section
from apps.planning.models import SubobjectWorkOrigin
from apps.planning.models import DailyScheduleEntry
from . import test_dispatch as fixtures
from .models import DailyFact, EmployeeActivity
from .dispatch_models import WorkFactClaim


def hierarchy_fixture(owner):
    complex_object = ComplexObject.objects.create(company=owner.company, section=owner.work.section,
        construction_object=owner.obj, name='ПК2763')
    package = ProjectWork.objects.create(company=owner.company, section=owner.work.section, complex_object=complex_object,
        name='Монтаж системы видеонаблюдения', kind='COMPOSITE', unit='компл')
    camera = ProjectWorkItem.objects.create(company=owner.company, project_work=package, name='Установка камеры', unit='шт', quantity_per_unit=1)
    cable = ProjectWorkItem.objects.create(company=owner.company, project_work=package, name='Прокладка кабеля', unit='м', quantity_per_unit=5)
    other_day = owner.day + timedelta(days=1 if owner.day.day < 28 else -1)
    entry = DailyScheduleEntry.objects.create(schedule=owner.schedule, key=f'work:{package.pk}', kind='work', label=package.name,
        metadata={'id':package.pk, 'kind':'COMPOSITE'}, rows=[{'date':str(owner.day),'item_id':camera.pk,'quantity':'30'},
            {'date':str(owner.day),'item_id':cable.pk,'quantity':'0'}, {'date':str(other_day),'item_id':camera.pk,'quantity':'90'}])
    return complex_object, package, camera, cable, entry, other_day


class WorkEntryPresentationTests(TestCase):
    setUpTestData = classmethod(fixtures.DispatcherTests.setUpTestData.__func__)
    payload = fixtures.DispatcherTests.payload

    def setUp(self):
        self.complex_object, self.package, self.camera, self.cable, self.entry, self.other_day = hierarchy_fixture(self)
        self.client.force_login(self.users['DISPATCHER'])

    def page(self, day=None):
        return self.client.get(self.url, {'construction_object':self.obj.pk,'date':str(day or self.day),'section':'works'})

    def test_parent_macro_object_work_is_materialised_and_searchable_on_child(self):
        parent=ConstructionObject.objects.create(company=self.company,project=self.obj.project,name='КТП')
        self.obj.parent=parent;self.obj.save(update_fields=['parent'])
        section=Section.objects.create(company=self.company,construction_object=parent,name='УЗА')
        complex_object=ComplexObject.objects.create(company=self.company,construction_object=parent,section=section,name='УЗА 30')
        source=ProjectWork.objects.create(company=self.company,section=section,complex_object=complex_object,name='Монтаж кабеля',kind='COMPOSITE',unit='компл',is_legacy_structure=True)
        source_item=ProjectWorkItem.objects.create(company=self.company,project_work=source,name='Прокладка кабеля',unit='м',quantity_per_unit=2)
        response=self.page();self.assertEqual(response.status_code,200)
        link=SubobjectWorkOrigin.objects.get(source_work=source)
        self.assertEqual(link.local_work.section.construction_object,self.obj)
        self.assertEqual(link.local_work.complex_object.name,'УЗА 30')
        self.assertTrue(link.local_work.is_legacy_structure)
        self.assertEqual(link.local_work.items.get().name,source_item.name)
        empty=response.context['groups'][0]['formset'].empty_form
        self.assertIn(link.local_work,list(empty.fields['project_work'].queryset))
        self.assertContains(response,'Монтаж кабеля')
        self.assertNotContains(response,'старая структура')
        from .production_entry import inherit_parent_works
        with CaptureQueriesContext(connection) as queries:inherit_parent_works(self.obj,self.users['DISPATCHER'])
        self.assertLessEqual(len(queries),6)
        self.assertFalse(any('production_projectworkitem' in query['sql'].lower() for query in queries))

    def test_hierarchy_shows_leaf_titles_exact_day_plan_units_and_zero(self):
        response = self.page(); self.assertEqual(response.status_code, 200)
        group = response.context['groups'][0]
        empty=group['formset'].empty_form
        self.assertEqual(empty.fields['project_work'].label,'Комплекс / самостоятельная работа')
        self.assertIn((str(self.complex_object.pk),self.complex_object.name),list(empty.fields['complex_object_filter'].choices))
        structured = next(g for g in group['work_groups'] if g['is_complex'] and g['label']=='Установка камеры')
        self.assertEqual(str(structured['objects'][0]['rows'][0]['complex_object_filter'].value()),str(self.complex_object.pk))
        self.assertEqual(structured['objects'][0]['label'], 'ПК2763')
        self.assertEqual(structured['object_count'], 1)
        self.assertEqual(structured['plan_total'], Decimal(30))
        self.assertEqual(structured['actual_total'], Decimal(0))
        rows = {g['label']:g['objects'][0]['rows'][0].work_display for g in group['work_groups'] if g['is_complex']}
        self.assertEqual(rows['Установка камеры']['path'], f'{self.work.section.name} → ПК2763')
        self.assertEqual(rows['Установка камеры']['plan'], Decimal(30))
        self.assertEqual(rows['Установка камеры']['unit'], 'шт')
        self.assertTrue(rows['Прокладка кабеля']['has_plan'])
        self.assertEqual(rows['Прокладка кабеля']['plan'], 0)
        self.assertContains(response, f'План СМГ на {self.day:%d.%m.%Y}')
        self.assertContains(response, '<h3 data-work-title>Установка камеры</h3>', html=True)
        self.assertContains(response,f'data-work-token="item:{self.package.pk}:{self.camera.pk}"')
        self.assertContains(response,'complex_object_filter')
        html = response.content.decode()
        import re
        planned=re.search(rf'<article[^>]+data-work-token="item:{self.package.pk}:{self.camera.pk}"[\s\S]*?</article>',html)
        self.assertIsNotNone(planned)
        self.assertNotIn('complex_object_filter',planned.group(), 'A prepared SMG row must not offer a misleading object selector')
        self.assertNotIn('Комплексная работа', html)
        self.assertLess(html.index('<span class="production-work-level">Работа в составе комплекса</span>'),html.index('<span class="production-work-level">Комплексный объект</span>'))
        self.assertIn('<span class="production-work-level">Работа в составе комплекса</span><strong>Установка камеры</strong>', html)
        self.assertIn('<span class="production-work-level">Комплексный объект</span><strong>ПК2763</strong>', html)
        self.assertContains(response,'Итого: план 30 шт · факт')
        self.assertEqual(WorkFactClaim.objects.count(), 0, 'Displaying planned work must not reserve it')
        self.assertEqual(DailyFact.objects.count(), 0)

    def test_whole_number_fact_is_rendered_without_scientific_notation(self):
        fact=DailyFact.objects.create(company=self.company,date=self.day,project_work=self.work,actual_quantity=10)
        response=self.page();row=next(form for form in response.context['groups'][0]['formset'] if form.instance.pk==fact.pk)
        self.assertEqual(row['actual_quantity'].value(),'10')
        self.assertNotContains(response,'value="1E+1"')

    def test_planned_current_revision_replaces_duplicate_legacy_candidate(self):
        legacy=ProjectWork.objects.create(company=self.company,section=self.work.section,complex_object=self.complex_object,
            name=self.package.name,kind='COMPOSITE',unit='компл',is_legacy_structure=True)
        old_item=ProjectWorkItem.objects.create(company=self.company,project_work=legacy,name=self.camera.name,
            unit=self.camera.unit,quantity_per_unit=1,is_legacy_structure=True)
        previous=self.day-timedelta(days=1)
        DailyScheduleEntry.objects.create(schedule=self.schedule,key=f'work:{legacy.pk}',kind='work',label=legacy.name,
            metadata={'id':legacy.pk,'kind':'COMPOSITE'},rows=[{'date':str(previous),'item_id':old_item.pk,'quantity':'40'}])
        DailyFact.objects.create(company=self.company,date=previous,project_work=legacy,work_item=old_item,actual_quantity=9)

        from .dispatch import plans
        from .production_entry import planned_revision_aliases,work_catalogue
        work_plan,_=plans(self.obj,self.day);catalogue=work_catalogue(self.obj)
        self.assertEqual(planned_revision_aliases(catalogue,work_plan),{(legacy.pk,old_item.pk):(self.package.pk,self.camera.pk)})
        response=self.page();self.assertEqual(response.status_code,200)
        group=next(group for group in response.context['groups'][0]['work_groups'] if group['label']==self.camera.name)
        rows=group['objects'][0]['rows']
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0].work_choice['token'],f'item:{self.package.pk}:{self.camera.pk}')
        self.assertEqual(rows[0].work_display['previous'],9)
        self.assertEqual(rows[0].work_display['plan_before'],40)

    def test_dispatcher_creates_item_only_in_enabled_other_object(self):
        self.complex_object.allow_dispatcher_work_items=True
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        MeasurementUnit.objects.get_or_create(company=self.company,symbol='м',defaults={'name':'метр'})
        page=self.page()
        self.assertContains(page,'name="works-0-operational_name"')
        self.assertNotContains(page,'+ Создать работу в составе комплекса')
        response=self.client.post(reverse('production:dispatcher_work_item_create'),{
            'construction_object':self.obj.pk,'date':self.day,'project_work':self.package.pk,
            'name':'Дополнительная прокладка','unit':'м',
        })
        self.assertEqual(response.status_code,200,response.content)
        item=ProjectWorkItem.objects.get(name='Дополнительная прокладка')
        self.assertEqual(item.project_work,self.package);self.assertEqual(item.unit,'м')
        self.assertEqual(response.json()['choice']['item'],item.pk)
        refreshed=self.page()
        self.assertTrue(any(choice['item']==item.pk for choice in refreshed.context['production_work_choices']))
        self.assertIn(item,refreshed.context['groups'][0]['formset'].empty_form.fields['work_item'].queryset)
        self.complex_object.allow_dispatcher_work_items=False
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        denied=self.client.post(reverse('production:dispatcher_work_item_create'),{
            'construction_object':self.obj.pk,'date':self.day,'project_work':self.package.pk,
            'name':'Запрещённая работа','unit':'м',
        })
        self.assertEqual(denied.status_code,404)

    def test_dispatcher_can_create_measurement_unit_with_item(self):
        self.complex_object.allow_dispatcher_work_items=True
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        response=self.client.post(reverse('production:dispatcher_work_item_create'),{
            'construction_object':self.obj.pk,'date':self.day,'project_work':self.package.pk,
            'name':'Разметка трассы','new_unit_symbol':'п.м.','new_unit_name':'Погонный метр',
        })
        self.assertEqual(response.status_code,200,response.content)
        unit=MeasurementUnit.objects.get(company=self.company,symbol='п.м.')
        self.assertEqual(unit.name,'Погонный метр')
        self.assertEqual(self.package.items.get(name='Разметка трассы').unit,'п.м.')
        self.assertTrue(response.json()['unit']['created'])

    def test_new_measurement_unit_requires_symbol_and_name(self):
        self.complex_object.allow_dispatcher_work_items=True
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        response=self.client.post(reverse('production:dispatcher_work_item_create'),{
            'construction_object':self.obj.pk,'date':self.day,'project_work':self.package.pk,
            'name':'Разметка трассы','new_unit_symbol':'п.м.',
        })
        self.assertEqual(response.status_code,400)
        self.assertFalse(MeasurementUnit.objects.filter(company=self.company,symbol='п.м.').exists())

    def test_dispatcher_saves_operational_work_without_catalogue_rows(self):
        from .dispatch import WorkForm
        self.complex_object.allow_dispatcher_work_items=True
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        item_count=ProjectWorkItem.objects.count();unit_count=MeasurementUnit.objects.count()
        form=WorkForm(data={
            'project_work':self.package.pk,'work_item':'','operational_name':'Уборка временного ограждения',
            'operational_unit':'м.п.','actual_quantity':'12.5','comment':'Оперативно',
            'actuation_type':'','actuation_reason':'','actuation_reasons_present':'1',
            'work_claim_token':'','work_editing':'1','complex_object_filter':self.complex_object.pk,
        },user=self.users['DISPATCHER'],obj=self.obj,day=self.day,work_plan={})
        self.assertTrue(form.is_valid(),form.errors)
        fact=form.save()
        self.assertIsNotNone(fact.operational_key)
        self.assertEqual((fact.operational_name,fact.operational_unit),('Уборка временного ограждения','м.п.'))
        self.assertEqual(ProjectWorkItem.objects.count(),item_count)
        self.assertEqual(MeasurementUnit.objects.count(),unit_count)

    def test_dispatcher_autosave_deletes_operational_work_completely(self):
        from .dispatch import WorkForm
        self.complex_object.allow_dispatcher_work_items=True
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        form=WorkForm(data={
            'project_work':self.package.pk,'work_item':'','operational_name':'Временная уборка',
            'operational_unit':'шт','actual_quantity':'4','comment':'Удалить',
            'actuation_type':'','actuation_reason':'','actuation_reasons_present':'1',
            'work_claim_token':'','work_editing':'1','complex_object_filter':self.complex_object.pk,
        },user=self.users['DISPATCHER'],obj=self.obj,day=self.day,work_plan={})
        self.assertTrue(form.is_valid(),form.errors);fact=form.save()
        data=self.payload('DISPATCHER','works')
        prefix=next(name[:-len('id')] for name,value in data.items() if name.startswith('works-') and name.endswith('-id') and str(value)==str(fact.pk))
        data.update({'autosave':'1','collaborative':'1',prefix+'DELETE':'on',prefix+'work_editing':'1'})
        response=self.client.post(self.url,data)
        self.assertEqual(response.status_code,200,response.content)
        self.assertFalse(DailyFact.objects.filter(pk=fact.pk).exists())
        self.assertTrue(next(row for row in response.json()['rows'] if row['prefix']==prefix[:-1])['deleted'])

    def test_empty_enabled_composite_is_available_for_first_dispatcher_item(self):
        empty=ProjectWork.objects.create(company=self.company,section=self.package.section,complex_object=self.complex_object,
            name='ЭМР. Прочее',kind='COMPOSITE',unit='компл')
        self.complex_object.allow_dispatcher_work_items=True
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        page=self.page();meta={row['id']:row for row in page.context['production_work_meta']}
        self.assertContains(page,'Фильтры работ');self.assertContains(page,'data-production-filters="works"',count=1)
        self.assertIn(empty.pk,meta);self.assertEqual(meta[empty.pk]['kind'],'COMPOSITE')
        self.assertEqual(meta[empty.pk]['complex_object_id'],self.complex_object.pk)
        self.assertIn(empty,page.context['groups'][0]['formset'].empty_form.fields['project_work'].queryset)

    def test_admin_can_create_item_in_enabled_operational_complex(self):
        self.complex_object.allow_dispatcher_work_items=True
        self.complex_object.save(update_fields=['allow_dispatcher_work_items'])
        MeasurementUnit.objects.get_or_create(company=self.company,symbol='шт',defaults={'name':'штука'})
        self.client.force_login(self.users['ADMIN'])
        page=self.page();self.assertContains(page,'name="works-0-operational_name"')
        response=self.client.post(reverse('production:dispatcher_work_item_create'),{
            'construction_object':self.obj.pk,'date':self.day,'project_work':self.package.pk,
            'name':'Работа администратора','unit':'шт',
        })
        self.assertEqual(response.status_code,200,response.content)
        self.assertTrue(self.package.items.filter(name='Работа администратора').exists())

    def test_autosave_resumes_dirty_bound_rows_after_claim_wiring(self):
        source=(Path(__file__).resolve().parents[2]/'static/production/production_autosave.js').read_text(encoding='utf-8')
        self.assertIn("if(dirty().length){",source)
        self.assertIn("if(dirty().length){pending=true;message(",source)
        self.assertIn("data-production-save",self.page().content.decode())
        self.assertIn("event.code==='KeyS'",source)
        self.assertIn('event.stopPropagation()',source)
        self.assertIn("if(running){pending=true;const current=running;await current",source)
        self.assertIn("if(!changed.length)break",source)
        self.assertIn('production-operation-progress',source)
        self.assertIn('Открываем выбранный объект и день',source)
        self.assertIn('yds-production-draft-v1',source)
        self.assertIn('function restoreDrafts()',source)
        self.assertIn('storeDraft(row)',source)
        self.assertIn('removeDraft(row)',source)
        self.assertIn('Восстановлен локальный черновик',source)
        claims=(Path(__file__).resolve().parents[2]/'static/production/work_claims.js').read_text(encoding='utf-8')
        self.assertIn("conflict.scrollIntoView({behavior:'smooth',block:'center'})",claims)
        self.assertIn('option.hidden=base.hidden||Boolean(existing)',claims)
        self.assertIn("form.addEventListener('remote-search-loaded'",claims)
        self.assertIn("if(wasDuplicate&&take)return",claims)
        self.assertIn("window.productionAutoSave?.discardDraft(row)",claims)
        self.assertIn("const workKinds=new Map",claims)
        self.assertIn("workKinds.get(String(work))==='COMPOSITE'",claims)
        self.assertIn("Эта работа уже добавлена за выбранный день",claims)
        self.assertIn("focusExistingWork(workRow,conflict)",claims)
        self.assertIn("field(row,'employee').value=''",claims)
        self.assertIn("discardDraft:removeDraft",source)
        picker=(Path(__file__).resolve().parents[2]/'static/production/people_picker.js').read_text(encoding='utf-8')
        self.assertIn('position:position.value,shift:shift.value',picker)
        self.assertIn('blocked=data.blocked||[]',picker)
        self.assertIn("target.searchParams.set('focus_person',record.activity)",picker)
        forms=(Path(__file__).resolve().parents[2]/'static/core/forms.js').read_text(encoding='utf-8')
        self.assertIn("['kind', 'camp', 'date', 'shift']",forms)
        self.assertIn('availability(item.id,present).available',picker)
        self.assertNotIn('productionAutoSave.flushPeople()',picker)
        self.assertIn('Добавлено в черновик',picker)
        forms=(Path(__file__).resolve().parents[2]/'static/core/forms.js').read_text(encoding='utf-8')
        self.assertIn("loading.textContent = 'Загрузка…'",forms)
        self.assertIn("new CustomEvent('remote-search-loaded'",forms)
        self.assertNotIn("new CustomEvent('search-select-existing'",forms)
        graph=(Path(__file__).resolve().parents[2]/'static/production/employee_graph.js').read_text(encoding='utf-8')
        self.assertIn("shared fact error summary returns to the exact row",graph)
        self.assertIn("showStep(next);",graph)
        self.assertIn("never trap the user on its tab",graph)
        self.assertIn("production-show-step",graph)
        self.assertIn('function incompleteNewWork(row)',source)
        self.assertIn("token.startsWith('work:')||token.startsWith('item:')",source)
        self.assertIn('const saveableDirty=()=>dirty().filter(row=>!incompleteNewWork(row))',source)
        self.assertIn('const deferredWorks=()=>dirty().filter(incompleteNewWork)',source)
        self.assertIn('function explainDeferredWork(row)',source)
        self.assertIn('Черновик не сохранён. Как исправить:',source)
        self.assertIn('while(pending||saveableDirty().length)',source)
        self.assertIn('незавершённых работ в черновике',source)
        self.assertIn('function actionableIssueText(issue,row)',source)
        self.assertIn('Как исправить: ',source)
        self.assertIn('Введите число 0 или больше',source)
        self.assertIn('Выберите комплекс и работу в его составе',source)
        self.assertIn('Выберите доступного сотрудника и смену',source)
        fact_entry=(Path(__file__).resolve().parents[2]/'static/core/fact_entry.js').read_text(encoding='utf-8')
        self.assertIn("if(first)reveal(first)",fact_entry)
        self.assertIn("row.hidden=false",fact_entry)
        template=self.page().content.decode()
        self.assertIn("data-added-work-area",template)
        self.assertIn("document.querySelector('[data-new-work-rows]').append(row)",template)
        self.assertIn("target.append(row);area.hidden=false",template)
        self.assertIn('data-unplanned-people',template)
        self.assertIn('data-unplanned-total',template)
        self.assertIn('production-people-add-more',template)
        self.assertIn('data-person-bulk-open>Выбрать сотрудников',template)
        self.assertIn("row.scrollIntoView({behavior:'smooth',block:'nearest'})",template)
        self.assertIn("production-autosave-committed",template)
        self.assertIn("production-new-row-focus",template)
        self.assertIn('production-recovery-advice',source)
        self.assertIn('Нет соединения с сервером',source)
        self.assertIn('Перезагрузить страницу',source)
        self.assertIn("addEventListener('offline'",source)
        self.assertIn('retryAttempt>=2',source)
        graph=(Path(__file__).resolve().parents[2]/'static/production/employee_graph.js').read_text(encoding='utf-8')
        self.assertIn('window.productionAutoSave?.pending',graph)
        self.assertIn("form.dataset.productionBound='0'",source)
        self.assertNotIn("dirty().some(row=>field(row,isPerson(row)?'person_editing':'work_editing')?.value==='1')",source)
        claims=(Path(__file__).resolve().parents[2]/'static/production/work_claims.js').read_text(encoding='utf-8')
        self.assertIn("key.startsWith('operational:')",claims)
        self.assertIn("[name$=\"-operational_name\"]",claims)
        self.assertIn("window.productionAutoSave?.fingerprint(row)===row.dataset.autoSavedStamp",claims)
        self.assertIn("autosaveState==='Сохранено'",claims)
        self.assertIn("field(row,'id')?.value?'Запись сохранена'",claims)
        self.assertIn("'Заполните объём работы'",claims)

    def test_saved_and_operational_rows_use_their_actual_object_in_work_filters(self):
        filters=(Path(__file__).resolve().parents[2]/'static/production/production_filters.js').read_text(encoding='utf-8')
        self.assertIn("function rowChoice(row,key)",filters)
        self.assertIn("field(row,'complex_object_filter')?.value||meta.complex_object_id",filters)
        self.assertIn("workMatches(key,'works',w)",filters)
        self.assertIn("function syncGraph(works,rows)",filters)
        self.assertIn("function cascadeWorkFilters(kind)",filters)
        self.assertIn("allowedObject(w.complex_id)&&allowedPackage(w.work)",filters)
        self.assertIn("function cascadePeopleFilters(kind)",filters)
        self.assertIn("allowedGroup(row)&&allowedRole(row)",filters)
        self.assertIn("form.productionFilters={workMatches,personMatches,syncGraph}",filters)
        live=(Path(__file__).resolve().parents[2]/'static/production/production_live.js').read_text(encoding='utf-8')
        self.assertIn("row.dataset.entryVersion=record.version||''",live)
        self.assertIn("row.dataset.factId=String(record.id)",live)
        graph=(Path(__file__).resolve().parents[2]/'static/production/employee_graph.js').read_text(encoding='utf-8')
        self.assertIn("hit.style.pointerEvents='stroke'",graph)
        self.assertIn("svg.append(path,hit)",graph)
        autosave=(Path(__file__).resolve().parents[2]/'static/production/production_autosave.js').read_text(encoding='utf-8')
        self.assertIn("if(issue.version)item.row.dataset.entryVersion=issue.version",autosave)
        self.assertIn("allow_duplicate_operational:row.dataset.allowOperationalDuplicate==='1'",autosave)
        self.assertIn("['existing_work','existing_person','operational_duplicate'].includes(issue.code)",autosave)
        self.assertIn("form.dataset.safeNavigation='1';location.href=target",autosave)
        self.assertIn("if(form.dataset.safeNavigation==='1')return",autosave)
        self.assertIn("Открыть запись · ${issue.construction_object_name}",autosave)
        self.assertIn("summaryLabels={works:'Работы',people:'Сотрудники',crews:'Бригады',links:'Связи'}",autosave)
        self.assertIn('function finishSummary()',autosave)
        self.assertIn("form.productionSaveSummary={begin:beginSummary,finish:finishSummary}",autosave)
        self.assertIn("quantity.value='0';quantity.removeAttribute('aria-invalid')",autosave)
        self.assertNotIn('Пустое поле не сохраняется',autosave)
        self.assertIn('for(let attempt=0;attempt<2;attempt++)',autosave)
        self.assertIn('form.productionForgetClaims?.(changed,true)',autosave)
        self.assertNotIn('Failed to fetch',autosave)
        self.assertIn('changed.forEach(row=>delete row.dataset.batchId)',autosave)
        self.assertIn("return save(changed,true)",autosave)
        self.assertIn("const staleDeletes=response.status===409",autosave)
        self.assertIn("field(sent.get(issue.prefix).row,'DELETE')?.checked",autosave)
        self.assertIn("return save(changed,batchResetRetry,versionRetryCount+1)",autosave)
        people_picker_template=(Path(__file__).resolve().parents[2]/'templates/production/_people_picker.html').read_text(encoding='utf-8')
        self.assertIn('Сотрудники добавятся в черновик',people_picker_template)
        self.assertNotIn('Сотрудники сохранятся автоматически',people_picker_template)
        entry=(Path(__file__).resolve().parents[2]/'static/production/work_entry.js').read_text(encoding='utf-8')
        self.assertIn("savedSelection=Boolean(row.dataset.workToken||row.dataset.operationalName)",entry)
        self.assertIn("savedSelection?'':'Заполните объём работы.'",entry)
        self.assertIn("operationalName?.value.trim()||row.dataset.operationalName",entry)
        self.assertIn("clear.hidden=!display?.has_plan",entry)
        self.assertIn("row.classList.add('production-work-card-ready')",entry)
        self.assertIn("row.classList.remove('production-work-card-ready')",entry)
        styles=(Path(__file__).resolve().parents[2]/'static/production/production_entry.css').read_text(encoding='utf-8')
        self.assertIn('.production-report-comment[hidden]{display:none!important}',styles)
        self.assertIn('.production-work-field-project_work{grid-column:2/7}',styles)
        grouping=(Path(__file__).resolve().parents[2]/'static/production/report_grouping.js').read_text(encoding='utf-8')
        self.assertIn('function collapseComments(scope=document)',grouping)
        self.assertIn("document.addEventListener('production-report-loaded'",grouping)
        report_filters=(Path(__file__).resolve().parents[2]/'static/production/report_filters.js').read_text(encoding='utf-8')
        self.assertIn("if(row.hasAttribute('data-report-comment')){row.hidden=true;return;}",report_filters)
        self.assertIn("!row.hasAttribute('data-report-comment')",report_filters)
        self.assertIn('.production-work-field-operational_name{grid-column:1/3}',styles)
        autosave=(Path(__file__).resolve().parents[2]/'static/production/production_autosave.js').read_text(encoding='utf-8')
        self.assertIn("for(const name of ['comment','actuation_type','actuation_reason'])",autosave)
        self.assertIn("row.dataset.planned!=='1'",autosave)
        self.assertIn("row.querySelector('[data-work-remove]')?.click()",autosave)
        self.assertIn("else form.productionLinks?.cancelWork(Number(field(row,'id').value))",autosave)
        self.assertIn("field(row,'DELETE').checked=true",autosave)
        self.assertIn("renderPendingDelete(row,true)",autosave)
        self.assertIn("[data-person-restore],[data-work-restore]",autosave)
        self.assertIn("restore.hidden=!deleted",autosave)
        self.assertIn("renderPendingDelete(row);if(row.dataset.autoSavedStamp",autosave)
        self.assertIn("field(row,'DELETE').checked=false",autosave)
        self.assertNotIn("row.dataset.entryDirty='1';row.hidden=true",autosave)
        claims=(Path(__file__).resolve().parents[2]/'static/production/work_claims.js').read_text(encoding='utf-8')
        self.assertIn("row.dataset.claimRetry?'Нужно повторить сохранение'",claims)
        self.assertIn("delete row.dataset.claimRetry",claims)
        self.assertIn('error instanceof TypeError',claims)
        self.assertIn("const restore=deleted(row)&&button.matches",claims)
        self.assertIn("blocked&&!restore",claims)
        self.assertIn("form.productionRenderPendingDelete?.(row,true)",claims)
        self.assertNotIn("row.isConnected&&field(row,'DELETE').checked",autosave)
        self.assertIn("if(field(row,'DELETE')?.checked)row.hidden=false",autosave)
        self.assertIn("form.addEventListener('input',relevant,true)",autosave)
        links=(Path(__file__).resolve().parents[2]/'static/production/production_entry.js').read_text(encoding='utf-8')
        self.assertIn("factToken=f=>f.operational_name?'operational:'+f.id",links)
        self.assertIn("saved.filter(f=>f.operational_name)",links)
        self.assertIn("saved.find(w=>factToken(w)===target)",links)
        self.assertNotIn("form.productionLinks.flush()",links)
        graph=(Path(__file__).resolve().parents[2]/'static/production/employee_graph.js').read_text(encoding='utf-8')
        self.assertNotIn("await form.productionLinks.flush()",graph)
        self.assertIn("Связь добавлена в черновик",graph)
        self.assertIn("await form.productionLinks.flush()",autosave)
        outbox=(Path(__file__).resolve().parents[2]/'static/production/links_outbox.js').read_text(encoding='utf-8')
        self.assertNotIn('this.schedule(',outbox)
        self.assertIn('await this.send(true)',outbox)
        self.assertIn('Boolean(form.productionLinks?.pending)',autosave)
        self.assertNotIn("function applyConfirmed(row,op)",graph)
        self.assertNotIn("data-graph-lines-toggle",graph)
        self.assertIn("activePersonRow",graph)
        self.assertIn("port.draggable=true",graph)
        self.assertIn("if(activePersonRow)connect(work.token,activePersonRow)",graph)
        self.assertIn("active=null;activePerson=null;activePersonRow=null",graph)
        self.assertIn("saved.filter(fact=>hasPositiveQuantity(fact.actual_quantity))",graph)
        self.assertIn("!hasPositiveQuantity(field(row,'actual_quantity')?.value)",graph)
        self.assertIn("async function undoLastLink()",graph)
        self.assertIn("event.ctrlKey",graph)
        self.assertIn("event.code!=='KeyZ'",graph)
        keyboard=(Path(__file__).resolve().parents[2]/'static/production/keyboard_navigation.js').read_text(encoding='utf-8')
        self.assertIn("event.code!=='KeyZ'",keyboard)
        self.assertIn("syncGraph(works,people.map(person=>person.row))",graph)
        self.assertIn("function renderCrews()",graph)
        self.assertIn("openCrewIds=new Set()",graph)
        self.assertIn("details.open=openCrewIds.has(String(crew.id))",graph)
        self.assertIn("if(details.open)openCrewIds.add(String(crew.id))",graph)
        self.assertIn("async function connectCrew",graph)
        self.assertIn("member.person?.row||",graph)
        self.assertIn("employee-graph-crew",graph)
        self.assertIn("details.open?crew.common",graph)
        self.assertIn("suppressedMemberLinks.has(activity+':'+token)",graph)
        self.assertIn("structureStamp='';if(step===4)render()",graph)
        self.assertIn("addEventListener('contextmenu'",graph)
        self.assertIn("Оставить карточку и её связи",graph)
        self.assertIn("Сбросить фильтр",graph)
        self.assertIn("function openEdgeContext",graph)
        self.assertIn("menuAction('Удалить связь'",graph)
        self.assertIn("часть бригады: ${linked} из ${crew.members.length}",graph)
        self.assertIn("partial:brigade?'0':'1'",graph)
        self.assertIn("if(undoLinks.length>20)undoLinks.shift();render();",graph)
        self.assertIn("render();message.textContent='Индивидуальные связи удалены в черновике",graph)
        styles=(Path(__file__).resolve().parents[2]/'static/production/production_entry.css').read_text(encoding='utf-8')
        self.assertIn('path[data-partial="1"]',styles)
        self.assertIn('stroke-dasharray:7 5',styles)
        self.assertIn('.employee-graph-canvas svg{position:absolute;z-index:2',styles)
        self.assertIn('.employee-graph-card{position:relative;z-index:3',styles)
        live=(Path(__file__).resolve().parents[2]/'static/production/production_live.js').read_text(encoding='utf-8')
        self.assertIn("work.operational_name?`operational:${work.id}`",live)
        self.assertIn(".map(factToken)",live)
        self.assertIn("person.links_revision)<currentRevision",live)
        self.assertIn("setValues(row,{work_targets:person.targets",live)
        self.assertIn("changed:()=>{lastActivity=Date.now();published='';publish();}",live)
        self.assertIn('failures>=3',live)
        self.assertIn('form.productionRecovery?.reload',live)
        self.assertIn("highlight(null,null);const changed=await operation(row",graph)
        template=(Path(__file__).resolve().parents[2]/'templates/production/_employee_graph.html').read_text(encoding='utf-8')
        self.assertIn('graph-lines-visible',template)
        self.assertNotIn('data-graph-lines-toggle',template)
        daily=(Path(__file__).resolve().parents[2]/'static/production/daily_summary_report.js').read_text(encoding='utf-8')
        period=(Path(__file__).resolve().parents[2]/'static/production/smg_period_report.js').read_text(encoding='utf-8')
        self.assertIn('if(event.detail===5){renderSummary();load();}',daily)
        self.assertIn('if(event.detail===6)load()',period)

    def test_work_screen_batches_expensive_refreshes_and_exposes_performance_metrics(self):
        root=Path(__file__).resolve().parents[2]/'static/production'
        filters=(root/'production_filters.js').read_text(encoding='utf-8')
        works=(root/'work_entry.js').read_text(encoding='utf-8')
        metrics=(root/'production_performance.js').read_text(encoding='utf-8')
        self.assertIn('requestAnimationFrame(()=>{refreshPending=false;refresh();})',filters)
        self.assertIn('requestAnimationFrame(()=>{totalsPending=false;refreshGroupTotals();})',works)
        self.assertIn("const selected=work.value||savedWork",works)
        self.assertIn("option.value===savedWork",works)
        self.assertIn("work.tagName!=='SELECT'",works)
        self.assertIn("form.dispatchEvent(new Event('production-background-ready'))",metrics)
        self.assertIn("form.dataset.backgroundReady='1'",metrics)
        self.assertIn('window.productionPerformance=',metrics)
        positions=(root/'production_positions.js').read_text(encoding='utf-8')
        self.assertIn("form.dataset.backgroundReady==='1'",positions)
        self.assertIn("addEventListener('production-background-ready',start",positions)
        self.assertIn('setTimeout(start,1700)',positions)
        self.assertIn("form.dataset.backgroundReady==='1'",filters)

    def test_position_assignment_uses_full_server_employee_search(self):
        root=Path(__file__).resolve().parents[2]
        template=(root/'templates/production/_position_plan.html').read_text(encoding='utf-8')
        positions=(root/'static/production/production_positions.js').read_text(encoding='utf-8')
        picker=(root/'static/production/people_picker.js').read_text(encoding='utf-8')
        forms=(root/'static/core/forms.js').read_text(encoding='utf-8')
        self.assertIn('data-person-bulk-position',template)
        self.assertIn('data-position-group-visible',template)
        self.assertIn('data-position-visible',template)
        self.assertIn('data-unplanned-visible',template)
        self.assertNotIn('data-add-for-position',template)
        self.assertNotIn("closest('[data-add-for-position]')",positions)
        self.assertIn("fetch(url+'?'",picker)
        self.assertIn("function unplannedTarget(employee,row)",positions)
        self.assertIn('form.productionRememberEmployee=person',positions)
        self.assertIn('form.productionRememberEmployee?.(person)',picker)
        self.assertIn('row.dataset.staffGroup=person.staff_group',picker)
        self.assertIn('option.dataset.employeeStaffGroup',forms)
        self.assertIn("function markAdded(row)",positions)
        self.assertIn("function updateAddedLink()",positions)
        self.assertIn("Сотрудник добавлен — открыть",positions)
        self.assertIn("url.searchParams.set('focus_person',lastAddedId)",positions)
        self.assertIn("write(host.querySelector('[data-unplanned-total]'),unplanned.size)",positions)
        self.assertIn("write(host.querySelector('[data-unplanned-visible]')",positions)
        self.assertIn('· Показано ${number.format(visible.size)} из ${number.format(total)}',positions)
        self.assertIn("info.staff_group||'Без группы'",positions)
        self.assertIn('staffGroup=row.staff_group||old.staff_group',positions)
        self.assertIn('visible.dataset.staffGroup=staffGroup',positions)
        self.assertIn('function ensureEmptyPersonRow()',positions)
        self.assertIn("total.value=index+1;(containers.get('')||host).append(row)",positions)

    def test_smg_period_has_independent_measure_toggles(self):
        response = self.page()
        for measure in ('plan', 'actual', 'deviation', 'percent'):
            self.assertContains(response, f'value="{measure}" data-report-measure-toggle checked')
        source = (Path(__file__).resolve().parents[2] / 'static/production/report_filters.js').read_text(encoding='utf-8')
        styles = (Path(__file__).resolve().parents[2] / 'static/production/production_entry.css').read_text(encoding='utf-8')
        self.assertIn("measureToggles.forEach(input=>input.addEventListener('change',apply))", source)
        self.assertIn("measureToggles.length?measureToggles.filter", source)
        self.assertIn("element.hidden=!visibleMeasures.has(element.dataset.reportMeasure)", source)
        self.assertIn("row.hidden=!visibleMeasures.has(row.dataset.reportMeasure)", source)
        self.assertIn('.smg-period-number{text-align:center', styles)
        self.assertIn('.smg-period-table thead th[data-report-measure]{text-align:center}', styles)

    def test_plan_changes_with_selected_day_and_previous_fact_excludes_this_day(self):
        DailyFact.objects.create(company=self.company, project_work=self.package, work_item=self.camera, date=self.day-timedelta(days=2), actual_quantity=3)
        DailyFact.objects.create(company=self.company, project_work=self.package, work_item=self.camera, date=self.day, actual_quantity=7)
        page = self.page()
        choice = next(c for c in page.context['production_work_choices'] if c['item']==self.camera.pk)
        self.assertEqual(choice['display']['previous'], 3)
        self.assertEqual(choice['display']['plan'], 30)
        other = self.page(self.other_day)
        choice = next(c for c in other.context['production_work_choices'] if c['item']==self.camera.pk)
        self.assertEqual(choice['display']['plan'], 90)

    def test_without_applied_smg_previous_work_is_unplanned_not_a_zero_plan(self):
        self.schedule.status='DRAFT';self.schedule.save(update_fields=['status'])
        DailyFact.objects.create(company=self.company, project_work=self.package, work_item=self.camera, date=self.day-timedelta(days=1), actual_quantity=2)
        response = self.page()
        choice = next(c for c in response.context['production_work_choices'] if c['item']==self.camera.pk)
        self.assertFalse(choice['display']['has_plan']);self.assertIsNone(choice['display']['plan'])
        self.assertContains(response, 'Вне СМГ')

    def test_previous_month_fact_and_person_do_not_add_work_rows(self):
        from .production_entry import candidate_keys, work_catalogue
        month_start=self.day.replace(day=1);previous=month_start-timedelta(days=1)
        old_fact=ProjectWork.objects.create(company=self.company,section=self.work.section,name='Факт прошлого месяца',unit='шт')
        old_person=ProjectWork.objects.create(company=self.company,section=self.work.section,name='Назначение прошлого месяца',unit='шт')
        current_fact=ProjectWork.objects.create(company=self.company,section=self.work.section,name='Факт текущего месяца',unit='шт')
        current_person=ProjectWork.objects.create(company=self.company,section=self.work.section,name='Назначение текущего месяца',unit='шт')
        DailyFact.objects.create(company=self.company,project_work=old_fact,date=previous,actual_quantity=1,reported_by=self.users['DISPATCHER'])
        DailyFact.objects.create(company=self.company,project_work=current_fact,date=month_start,actual_quantity=1,reported_by=self.users['DISPATCHER'])
        EmployeeActivity.objects.create(company=self.company,construction_object=self.obj,date=previous,employee=self.employee,
            position=self.employee.position,work=old_person,entry_direction='works',reported_by=self.users['DISPATCHER'])
        EmployeeActivity.objects.create(company=self.company,construction_object=self.obj,date=month_start,employee=self.employee,
            position=self.employee.position,work=current_person,entry_direction='works',reported_by=self.users['DISPATCHER'])
        keys=candidate_keys(self.obj,self.day,{},work_catalogue(self.obj),user=self.users['DISPATCHER'])
        self.assertNotIn((old_fact.pk,None),keys)
        self.assertNotIn((old_person.pk,None),keys)
        self.assertIn((current_fact.pk,None),keys)
        self.assertIn((current_person.pk,None),keys)
        response=self.page();labels={group['label'] for group in response.context['groups'][0]['work_groups']}
        self.assertNotIn(old_fact.name,labels)
        self.assertNotIn(old_person.name,labels)
        self.assertIn(current_fact.name,labels)
        self.assertIn(current_person.name,labels)

    def test_grouping_preserves_form_names_and_saving_all_leaf_quantities(self):
        data = self.payload('ADMIN', 'works')
        for field,value in list(data.items()):
            if field.endswith('-project_work') and str(value)==str(self.package.pk):
                prefix=field[:-len('project_work')]
                data[prefix+'actual_quantity']='30' if str(data[prefix+'work_item'])==str(self.camera.pk) else '0'
            elif field.endswith('-project_work') and str(value)==str(self.work.pk):
                data[field[:-len('project_work')]+'actual_quantity']='5'
        original = self.entry.rows
        result = self.client.post(self.url, data)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(DailyFact.objects.get(project_work=self.package,work_item=self.camera).actual_quantity,30)
        self.assertEqual(DailyFact.objects.get(project_work=self.package,work_item=self.cable).actual_quantity,0)
        self.entry.refresh_from_db();self.assertEqual(self.entry.rows,original)

    def test_composite_claim_requires_an_item_from_the_selected_work(self):
        scope={'construction_object':self.obj.pk,'date':str(self.day),'session':str(uuid4()),'action':'take'}
        missing=self.client.post(reverse('production:work_claims'),{**scope,'key':f'work:{self.package.pk}'},content_type='application/json')
        self.assertEqual(missing.status_code,400);self.assertIn('Сначала выберите',missing.json()['error'])
        other_package=ProjectWork.objects.create(company=self.company,section=self.package.section,complex_object=self.complex_object,
            name='Другой комплекс работ',kind='COMPOSITE',unit='компл')
        other=ProjectWorkItem.objects.create(company=self.company,project_work=other_package,name='Чужая позиция',unit='шт')
        mismatch=self.client.post(reverse('production:work_claims'),{**scope,'key':f'item:{self.package.pk}:{other.pk}'},content_type='application/json')
        self.assertEqual(mismatch.status_code,400);self.assertIn('не относится',mismatch.json()['error'])
