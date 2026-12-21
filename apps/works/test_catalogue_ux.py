from datetime import date
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase, SimpleTestCase
from django.urls import reverse
from apps.accounts.models import Company, Role
from apps.planning import test_workspace as fixtures
from apps.planning.models import (
    DailySchedule,
    DailyScheduleEntry,
    LoadProfile,
    LoadProfileItem,
    WorkMonthAllocation,
)
from apps.planning.workspace_services import WorkspaceService, build_workspace_snapshot
from apps.production.models import DailyFact
from .models import ComplexObject, MeasurementUnit, ProjectWorkItem
from .structure import structure_revision
from .templatetags.work_catalogue import highlight


class CatalogueHighlightTests(SimpleTestCase):
    def test_literal_case_insensitive_highlight_escapes_all_input(self):
        self.assertEqual(str(highlight('<img>Кабель [А]</img>', 'кабель [а]')),
            '&lt;img&gt;<mark>Кабель [А]</mark>&lt;/img&gt;')
        self.assertEqual(str(highlight('<script>', '.*')), '&lt;script&gt;')
        self.assertEqual(str(highlight('<script>', '')), '&lt;script&gt;')


class CatalogueUXTests(TestCase):
    setUpTestData = classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)

    def setUp(self):
        self.client.force_login(self.planner)
        self.profile = LoadProfile.objects.create(company=self.company, name='Равномерный')
        LoadProfileItem.objects.create(company=self.company, profile=self.profile, workday_number=1, percentage=100)
        self.a.load_profile = self.b.load_profile = self.profile
        self.a.save(); self.b.save()
        self.url = reverse('works:work_structure_update', args=[self.composite.pk])

    def data(self, **extra):
        data = {'revision': structure_revision(list(self.composite.items.order_by('sequence', 'pk')))}
        for item in [self.a, self.b]:
            data.update({f'norm_{item.pk}':str(item.quantity_per_unit), f'unit_{item.pk}':item.unit,
                f'profile_{item.pk}':str(self.profile.pk), f'share_{item.pk}':str(item.weight)})
        return {**data, **extra}

    def post_confirmed(self,url,data):
        response=self.client.post(url,data)
        if response.status_code==200 and response.context and response.context.get('token'):
            self.assertContains(response,'Подтвердить')
            return self.client.post(reverse('works:work_change_confirm'),{'token':response.context['token']})
        return response

    def test_global_search_finds_children_preserves_full_path_and_highlights_safely(self):
        facility = ComplexObject.objects.create(company=self.company, construction_object=self.obj,
            section=self.composite.section, name='УЗА 26')
        self.composite.complex_object = facility; self.composite.save()
        self.a.name = 'Кабель [А] <img>'; self.a.save()
        response = self.client.get(reverse('works:work_list'), {'q':'кабель [а]'})
        self.assertEqual(response.context['view_mode'], 'tree')
        self.assertEqual([w.pk for w in response.context['works']], [self.composite.pk])
        self.assertContains(response, '<mark>Кабель [А]</mark> &lt;img&gt;', html=False)
        self.assertContains(response, 'data-tree-reveal')
        self.assertContains(response, 'УЗА 26')
        self.assertContains(response, f'#work-item-{self.a.pk}')
        self.assertNotContains(response, '<img>')
        self.assertEqual(response.context['works'][0].items_count, 2)
        self.assertEqual(len(response.context['works'][0].catalogue_items), 2)
        self.assertEqual(self.client.get(reverse('works:work_list'), {'q':'Composite'}).context['result_count'], 1)
        self.assertEqual(self.client.get(reverse('works:work_list'), {'q':'.*'}).context['result_count'], 0)

    def test_combined_filters_readonly_and_company_scope(self):
        response = self.client.get(reverse('works:work_list'), {'q':'A', 'package':self.composite.pk})
        self.assertTrue(response.context['advanced_filters_open'])
        self.assertContains(response, 'data-bulk-contextual hidden')
        other_object = self.obj.project.construction_objects.create(company=self.company, name='Другой объект')
        self.planner.assigned_objects.set([other_object])
        self.assertFalse(self.client.get(reverse('works:work_list'), {'q':'A'}).context['works'])
        self.assertEqual(self.post_confirmed(self.url, self.data()).status_code, 404)
        self.planner.role = Role.objects.get(code='OBSERVER'); self.planner.save()
        self.assertEqual(self.post_confirmed(self.url, self.data()).status_code, 403)
        response = self.client.get(reverse('works:work_detail', args=[self.composite.pk]))
        self.assertNotContains(response, 'data-catalogue-edit')
        self.assertNotContains(response, 'Сохранить состав')

    def test_atomic_update_all_fields_and_audit_and_reject_stale_tab(self):
        data = self.data(**{f'norm_{self.a.pk}':'2,500', f'unit_{self.a.pk}':'м',
            f'share_{self.a.pk}':'25', f'share_{self.b.pk}':'75'})
        self.assertEqual(self.post_confirmed(self.url, data).status_code, 302)
        self.a.refresh_from_db(); self.b.refresh_from_db()
        self.assertEqual((self.a.quantity_per_unit,self.a.unit,self.a.weight,self.b.weight),
            (Decimal('2.5'),'м',25,75))
        from apps.audit.models import AuditLog
        self.assertTrue(AuditLog.objects.filter(entity_type='works.descendant_update').exists())
        response = self.post_confirmed(self.url, data)
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'Состав изменился в другой вкладке', status_code=400)

    def test_invalid_norm_share_unit_or_foreign_profile_never_partially_save(self):
        foreign = Company.objects.create(name='Other company')
        other_profile = LoadProfile.objects.create(company=foreign, name='Чужой')
        MeasurementUnit.objects.create(company=foreign, symbol='foreign-only', name='Foreign only')
        for invalid in [{f'norm_{self.a.pk}':'0'}, {f'norm_{self.a.pk}':'NaN'},
            {f'unit_{self.a.pk}':'foreign-only'}, {f'profile_{self.a.pk}':other_profile.pk},
            {f'share_{self.a.pk}':'5'}, {f'profile_{self.a.pk}':''}]:
            with self.subTest(invalid=invalid):
                response = self.post_confirmed(self.url, self.data(**{f'norm_{self.b.pk}':'8', **invalid}))
                self.assertEqual(response.status_code, 400)
                self.a.refresh_from_db(); self.b.refresh_from_db()
                self.assertEqual((self.a.quantity_per_unit,self.b.quantity_per_unit,self.a.weight),(2,3,40))
                self.assertEqual(response.context['structure_form'][f'norm_{self.b.pk}'].value(), '8')

    def test_norm_with_fact_updates_same_work_and_all_rows(self):
        DailyFact.objects.create(company=self.company, project_work=self.composite, work_item=self.a,
            date=date(2026,1,5), actual_quantity=1, reported_by=self.planner)
        response = self.post_confirmed(self.url, self.data(**{f'norm_{self.a.pk}':'4',f'norm_{self.b.pk}':'8'}))
        self.assertEqual(response.status_code, 302)
        self.composite.refresh_from_db();self.assertFalse(self.composite.is_legacy_structure)
        self.a.refresh_from_db();self.b.refresh_from_db()
        self.assertEqual((self.a.quantity_per_unit,self.b.quantity_per_unit),(4,8))

    def test_audit_failure_rolls_back_whole_structure(self):
        with patch('apps.audit.models.AuditLog.objects.create', side_effect=RuntimeError('audit')):
            with self.assertRaises(RuntimeError):
                self.post_confirmed(self.url, self.data(**{f'norm_{self.a.pk}':'8'}))
        self.a.refresh_from_db();self.assertEqual(self.a.quantity_per_unit, 2)

    def test_existing_plan_displays_current_catalogue_but_keeps_price_history(self):
        version = WorkspaceService.create(self.planner,self.obj,'Snapshot',fixtures.JAN,date(2026,1,31)).baseline_version
        WorkMonthAllocation.objects.create(company=self.company,version=version,work=self.composite,month=fixtures.JAN,quantity=1)
        version = fixtures.WorkspaceTests.approve(self, version)
        before = version.snapshot
        response = self.post_confirmed(self.url,self.data(**{f'share_{self.a.pk}':'25',f'share_{self.b.pk}':'75'}))
        self.assertEqual(response.status_code,302)
        version.refresh_from_db();self.assertEqual(version.snapshot,before)
        self.assertEqual(self.post_confirmed(self.url,self.data(**{f'norm_{self.a.pk}':'8',f'share_{self.a.pk}':'25',f'share_{self.b.pk}':'75'})).status_code,302)
        from apps.planning.report_projection import period_snapshot
        visible=period_snapshot(version,fixtures.JAN,date(2026,1,31))['works'][0]
        items={item['id']:item for item in visible['items']}
        self.assertEqual((items[self.a.pk]['norm'],items[self.a.pk]['weight']),('8.000','25.00'))

    def test_return_links_are_local_and_preserve_catalogue_query(self):
        target = reverse('works:work_list') + '?q=A&view=tree'
        response = self.client.get(reverse('works:work_detail',args=[self.composite.pk]), {'return_to':target})
        self.assertEqual(response.context['catalogue_return'], target)
        for unsafe in ['https://example.com/works/', '//example.com/works/', '/accounts/users/', '/works/\\example.com']:
            response = self.client.get(reverse('works:work_detail',args=[self.composite.pk]), {'return_to':unsafe})
            self.assertEqual(response.context['catalogue_return'], reverse('works:work_list'))
        self.assertEqual(self.client.get(self.url).status_code,405)
        response = self.client.post(reverse('works:work_item_update', args=[self.a.pk]), {
            'name':self.a.name,'unit':'м','load_profile':self.profile.pk,
            'quantity_per_unit':2,'weight':40,'return_to':target})
        self.assertContains(response,'Подтвердить')
        response=self.client.post(reverse('works:work_change_confirm'),{'token':response.context['token']})
        self.assertRedirects(response,target)

    def test_create_in_complex_preselects_the_location(self):
        self.planner.role = Role.objects.get(code='ADMIN')
        self.planner.save(update_fields=['role'])
        self.client.force_login(self.planner)
        facility = ComplexObject.objects.create(company=self.company,construction_object=self.obj,
            section=self.composite.section,name='УЗА 27')
        response = self.client.get(reverse('works:work_create'), {'kind':'COMPOSITE',
            'project':self.obj.project_id,'construction_object':self.obj.pk,
            'section':self.composite.section_id,'complex_object':facility.pk})
        form = response.context['form']
        self.assertEqual(int(form['complex_object'].value()),facility.pk)
        self.assertEqual(int(form['section'].value()),self.composite.section_id)
        self.assertEqual(list(form.fields['complex_object'].queryset),[facility])

    def test_explicit_archive_is_reversible_and_separate_from_internal_revisions(self):
        facility = ComplexObject.objects.create(company=self.company,construction_object=self.obj,
            section=self.composite.section,name='Архивируемый объект')
        self.composite.complex_object=facility;self.composite.save()
        self.a.name='Архивируемая работа в комплексе';self.a.save()
        ProjectWorkItem.objects.filter(pk=self.a.pk).update(is_legacy_structure=True)

        # The technical revision marker never hides a catalogue row.
        response=self.client.get(reverse('works:work_list'))
        self.assertContains(response,self.a.name)
        self.assertNotContains(response,'Старая структура')

        target=reverse('works:work_list')+'?view=tree'
        response=self.client.post(reverse('works:catalogue_archive',args=['item',self.a.pk]),{
            'action':'archive','return_to':target})
        self.assertRedirects(response,target)
        self.a.refresh_from_db();self.assertTrue(self.a.is_archived)
        self.assertNotContains(self.client.get(reverse('works:work_list')),self.a.name)
        archive=self.client.get(reverse('works:work_archive_list'))
        self.assertContains(archive,self.a.name);self.assertContains(archive,'Восстановить')

        self.client.post(reverse('works:catalogue_archive',args=['item',self.a.pk]),{
            'action':'restore','return_to':reverse('works:work_archive_list')})
        self.a.refresh_from_db();self.assertFalse(self.a.is_archived)
        self.assertContains(self.client.get(reverse('works:work_list')),self.a.name)

        self.client.post(reverse('works:catalogue_archive',args=['object',facility.pk]),{
            'action':'archive','return_to':reverse('works:work_list')})
        facility.refresh_from_db();self.assertTrue(facility.is_archived)
        active=self.client.get(reverse('works:work_list'))
        self.assertNotIn(self.composite.pk,[work.pk for work in active.context['works']])
        self.assertContains(self.client.get(reverse('works:work_archive_list')),facility.name)
        from apps.audit.models import AuditLog
        self.assertTrue(AuditLog.objects.filter(entity_type='works.ComplexObject',entity_id=str(facility.pk),
            new_value__is_archived=True).exists())

    def test_selected_works_can_be_archived_together_after_confirmation(self):
        target=reverse('works:work_list')+'?view=tree'
        page=self.client.get(target)
        self.assertContains(page,'data-bulk-archive')
        preview=self.client.post(reverse('works:catalogue_bulk_archive'),{
            'selected':[self.simple.pk,self.composite.pk],
            'return_to':target,
        })
        self.assertEqual(preview.status_code,200)
        self.assertContains(preview,'Перенести выбранные работы в архив')
        self.assertContains(preview,self.simple.name)
        self.assertContains(preview,self.composite.name)
        self.simple.refresh_from_db();self.composite.refresh_from_db()
        self.assertFalse(self.simple.is_archived);self.assertFalse(self.composite.is_archived)

        response=self.client.post(reverse('works:catalogue_bulk_archive'),{
            'confirm':'1','selection':preview.context['selection'],'return_to':target,
        })
        self.assertRedirects(response,target)
        self.simple.refresh_from_db();self.composite.refresh_from_db()
        self.assertTrue(self.simple.is_archived);self.assertTrue(self.composite.is_archived)
        from apps.audit.models import AuditLog
        self.assertEqual(AuditLog.objects.filter(
            entity_type='works.ProjectWork',entity_id__in=[str(self.simple.pk),str(self.composite.pk)],
            new_value__is_archived=True,
        ).count(),2)

    def test_selected_archive_rows_can_be_restored_together_with_parent_object(self):
        self.planner.role=Role.objects.get(code='ADMIN')
        self.planner.save(update_fields=['role'])
        self.client.force_login(self.planner)
        facility=ComplexObject.objects.create(
            company=self.company,construction_object=self.obj,
            section=self.composite.section,name='Архивный УЗА',is_archived=True,
        )
        self.composite.complex_object=facility
        self.composite.is_archived=True
        self.composite.save()
        self.simple.is_archived=True
        self.simple.save(update_fields=['is_archived','updated_at'])
        target=reverse('works:work_archive_list')+'?view=tree'
        page=self.client.get(target)
        self.assertContains(page,'data-bulk-restore')
        self.assertContains(page,'Вернуть из архива')
        self.assertNotContains(page,'Добавить в комплекс')
        self.assertContains(page,'Удалить выбранные')

        preview=self.client.post(reverse('works:catalogue_bulk_archive'),{
            'action':'restore','selected':[self.simple.pk,self.composite.pk],
            'return_to':target,
        })
        self.assertEqual(preview.status_code,200)
        self.assertTrue(preview.context['restore'])
        self.assertContains(preview,'Вернуть выбранные работы из архива')
        self.assertContains(preview,facility.name)

        response=self.client.post(reverse('works:catalogue_bulk_archive'),{
            'confirm':'1','selection':preview.context['selection'],'return_to':target,
        })
        self.assertRedirects(response,target)
        self.simple.refresh_from_db();self.composite.refresh_from_db();facility.refresh_from_db()
        self.assertFalse(self.simple.is_archived)
        self.assertFalse(self.composite.is_archived)
        self.assertFalse(facility.is_archived)
        from apps.audit.models import AuditLog
        self.assertTrue(AuditLog.objects.filter(
            entity_type='works.ComplexObject',entity_id=str(facility.pk),
            new_value__is_archived=False,
        ).exists())

    def test_catalogue_marks_only_approved_gpr_and_smg(self):
        workspace=WorkspaceService.create(
            self.planner,self.obj,'Approved markers',fixtures.JAN,date(2026,1,31),
        )
        WorkMonthAllocation.objects.create(
            company=self.company,version=workspace.baseline_version,work=self.simple,
            month=fixtures.JAN,quantity=10,
        )
        type(workspace.baseline_version).objects.filter(pk=workspace.baseline_version.pk).update(
            status='APPROVED',
        )
        approved=DailySchedule.objects.create(
            company=self.company,construction_object=self.obj,month=fixtures.JAN,
            revision=1,status='APPROVED',created_by=self.planner,
        )
        DailyScheduleEntry.objects.create(
            schedule=approved,key=f'work:{self.simple.pk}',kind='work',label=self.simple.name,
            metadata={'id':self.simple.pk},
        )
        draft=DailySchedule.objects.create(
            company=self.company,construction_object=self.obj,month=fixtures.FEB,
            revision=1,status='DRAFT',created_by=self.planner,
        )
        DailyScheduleEntry.objects.create(
            schedule=draft,key=f'work:{self.composite.pk}',kind='work',label=self.composite.name,
            metadata={'id':self.composite.pk},
        )

        response=self.client.get(reverse('works:work_list'))
        by_id={work.pk:work for work in response.context['works']}
        self.assertTrue(by_id[self.simple.pk].has_approved_gpr)
        self.assertTrue(by_id[self.simple.pk].has_approved_smg)
        self.assertFalse(by_id[self.composite.pk].has_approved_gpr)
        self.assertFalse(by_id[self.composite.pk].has_approved_smg)
        self.assertContains(response,'Есть ГПР',count=1)
        self.assertContains(response,'Есть СМГ',count=1)

    def test_work_detail_returns_to_the_original_overview_with_filters(self):
        detail = reverse('works:work_detail', args=[self.composite.pk])
        for route in ('dashboard:index', 'dashboard:revenue'):
            target = reverse(route) + '?mode=smg&objects=6&objects=7'
            page = self.client.get(detail, {'return_to': target})
            self.assertTrue(page.context['return_to_revenue'])
            self.assertEqual(page.context['catalogue_return'], target)
        page = self.client.get(detail, {'return_to': '//example.org/dashboard/'})
        self.assertFalse(page.context['return_to_revenue'])
        self.assertEqual(page.context['catalogue_return'], reverse('works:work_list'))

    def test_archived_object_allows_only_confirmed_shares_and_preserves_dashboard(self):
        from urllib.parse import parse_qs, urlsplit
        from .cost_shares import revision
        facility = ComplexObject.objects.create(company=self.company, construction_object=self.obj,
            section=self.composite.section, name='УЗА 26', is_archived=True)
        self.composite.complex_object = facility
        self.composite.save()
        self.a.is_archived = True
        self.a.save()
        detail = reverse('works:work_detail', args=[self.composite.pk])
        shares = reverse('works:work_cost_shares', args=[self.composite.pk])
        target = reverse('dashboard:revenue') + '?start=2026-01-01&object=6'
        page = self.client.get(detail, {'return_to':target})
        self.assertContains(page, 'Комплексный объект «УЗА 26» в архиве')
        self.assertContains(page, 'Восстановить комплексный объект')
        self.assertContains(page, 'Сохранить доли')
        self.assertContains(page, f'action="{shares}"')
        self.assertNotContains(page, 'Сохранить состав')
        self.assertNotContains(page, 'В архив</button>')
        self.assertNotContains(page, 'Название и дополнительные данные')
        self.assertNotContains(page, 'class="catalogue-menu"')
        for item in [self.a, self.b]:
            self.assertContains(page, f'href="#id_share_{item.pk}" data-edit-share>Изменить долю')
            self.assertContains(page, f'name="share_{item.pk}"')
            self.assertNotContains(page, f'name="norm_{item.pk}"')
        self.assertEqual(self.client.post(self.url, self.data()).status_code, 403)
        self.assertEqual(self.client.post(reverse('works:work_update', args=[self.composite.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('works:work_item_update', args=[self.b.pk])).status_code, 403)
        data = {'revision':revision(page.context['items']), 'return_to':target,
            f'share_{self.a.pk}':'33,50', f'share_{self.b.pk}':'66,50', f'norm_{self.b.pk}':'8'}
        self.assertContains(page, f'value="{data["revision"]}"')
        invalid = self.client.post(shares, {**data, f'share_{self.a.pk}':'0'})
        self.assertContains(invalid, 'Сумма долей всех работ комплекса должна быть 100%', status_code=400)
        preview = self.client.post(shares, data)
        self.assertContains(preview, 'Подтвердить')
        self.a.refresh_from_db()
        self.assertEqual(self.a.weight, 40)
        saved = self.client.post(reverse('works:work_change_confirm'), {'token':preview.context['token']})
        url = urlsplit(saved.url)
        self.assertEqual((url.path, parse_qs(url.query), url.fragment),
            (detail, {'return_to':[target]}, 'work-structure'))
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        facility.refresh_from_db()
        self.assertTrue(facility.is_archived and self.a.is_archived)
        self.assertEqual((self.a.weight, self.b.weight, self.b.quantity_per_unit),
            (Decimal('33.50'), Decimal('66.50'), 3))
        self.assertContains(self.client.post(shares, data), 'изменились в другой вкладке', status_code=400)

    def test_archived_package_requires_restoration_for_structure_and_rechecks_parent(self):
        facility = ComplexObject.objects.create(company=self.company, construction_object=self.obj,
            section=self.composite.section, name='Архив', is_archived=True)
        self.composite.complex_object = facility
        self.composite.is_archived = True
        self.composite.save()
        detail = reverse('works:work_detail', args=[self.composite.pk])
        parent_restore = reverse('works:catalogue_archive', args=['object', facility.pk])
        work_restore = reverse('works:catalogue_archive', args=['work', self.composite.pk])
        before = self.client.get(detail)
        self.assertContains(before, parent_restore)
        self.assertNotContains(before, work_restore)
        response = self.client.post(parent_restore, {'action':'restore', 'return_to':detail}, follow=True)
        self.assertContains(response, work_restore)
        self.assertContains(response, 'Сохранить доли')
        self.assertEqual(self.client.post(self.url, self.data()).status_code, 403)
        response = self.client.post(work_restore, {'action':'restore', 'return_to':detail}, follow=True)
        self.assertContains(response, 'Сохранить состав')
        preview = self.client.post(self.url, self.data(**{f'norm_{self.b.pk}':'8'}))
        facility.is_archived = True
        facility.save()
        rejected = self.client.post(reverse('works:work_change_confirm'), {'token':preview.context['token']})
        self.assertContains(rejected, 'Справочник изменился', status_code=400)
        self.b.refresh_from_db()
        self.assertEqual(self.b.quantity_per_unit, 3)

    def test_active_composition_excludes_archived_rows_and_subset_is_read_only(self):
        from .cost_shares import revision
        self.b.is_archived = True
        self.b.save()
        detail = reverse('works:work_detail', args=[self.composite.pk])
        shares = reverse('works:work_cost_shares', args=[self.composite.pk])
        target = reverse('works:work_archive_list') + '?view=tree'
        subset = self.client.get(detail, {'return_to':target})
        self.assertContains(subset, 'показаны только архивные работы')
        self.assertContains(subset, 'Открыть состав')
        self.assertNotContains(subset, 'data-catalogue-edit')
        self.assertNotContains(subset, 'data-share-hint')
        self.assertEqual([x.pk for x in subset.context['items']], [self.b.pk])
        for url in [shares, self.url]:
            self.assertEqual(self.client.post(url, {'return_to':target}).status_code, 403)
        page = self.client.get(detail)
        self.assertNotContains(page, f'name="share_{self.b.pk}"')
        self.assertContains(page, 'form="archive-work-item"')
        content = page.content.decode()
        structure = content.split('id="work-structure-form"',1)[1].split('</form>',1)[0]
        self.assertNotIn('<form', structure)
        self.assertIn('</table>', structure)
        self.assertNotIn('name="action"', structure)
        visible = page.context['items']
        self.assertEqual([item.pk for item in visible], [self.a.pk])
        self.assertEqual(self.post_confirmed(shares, {'revision':revision(visible),
            f'share_{self.a.pk}':'100'}).status_code, 302)
        page = self.client.get(detail)
        data = self.data(**{f'norm_{self.a.pk}':'9', f'share_{self.a.pk}':'100',
            'revision':page.context['structure_form']['revision'].value()})
        data = {k:v for k,v in data.items() if not k.endswith(f'_{self.b.pk}')}
        self.assertEqual(self.post_confirmed(self.url, data).status_code, 302)
        self.a.refresh_from_db()
        self.b.refresh_from_db()
        self.assertEqual((self.a.weight, self.a.quantity_per_unit, self.b.weight), (100, 9, 60))

    def test_archive_observer_and_merged_source_cannot_edit_or_restore_from_card(self):
        from .models import WorkMergeSource
        WorkMergeSource.objects.create(company=self.company, source_work=self.simple, item=self.a)
        card = self.client.get(reverse('works:work_detail', args=[self.simple.pk]))
        self.assertContains(card, 'Исходная работа объединена')
        self.assertNotContains(card, 'class="catalogue-menu"')
        self.assertEqual(self.client.post(reverse('works:work_cost_shares', args=[self.simple.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('works:catalogue_archive', args=['work', self.simple.pk]),
            {'action':'restore'}).status_code, 403)
        self.composite.is_archived = True
        self.composite.save()
        self.planner.role = Role.objects.get(code='OBSERVER')
        self.planner.save()
        page = self.client.get(reverse('works:work_detail', args=[self.composite.pk]))
        self.assertContains(page, 'Комплекс работ в архиве')
        self.assertNotContains(page, 'data-row-menu')
        self.assertNotContains(page, 'Восстановить комплекс работ')
        self.assertNotContains(page, 'data-catalogue-edit')
        self.assertEqual(self.client.post(reverse('works:work_cost_shares', args=[self.composite.pk])).status_code, 403)
