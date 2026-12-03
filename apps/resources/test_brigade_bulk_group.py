from django.test import TestCase,override_settings
from django.urls import reverse
from apps.accounts.models import Company, Role
from apps.audit.models import AuditLog
from .models import Brigade, BrigadeGroup, BrigadeMacroGroup, BrigadeGroupAssignmentBatch
from . import test_brigade_catalogs as catalogue_fixtures


@override_settings(STORAGES={
    'default': {'BACKEND':'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND':'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class BulkPositionGroupTests(TestCase):
    def setUp(self):
        catalogue_fixtures.BrigadeCatalogTests.setUp(self)
        self.a = Brigade.objects.create(company=self.company, name='Электромонтажник 4 разряда', macro_group=self.macro)
        self.b = Brigade.objects.create(company=self.company, name='Электромонтажник 5 разряда')
        self.other = Brigade.objects.create(company=self.company, name='Сварщик')
        self.url = reverse('resources:brigade_bulk_group')

    def post(self, **kwargs):
        return self.client.post(self.url, {'selected': [self.a.pk, self.b.pk], **kwargs})

    def test_assigns_selected_only_and_preserves_unspecified_fields(self):
        response = self.post(**{'assignment-group': self.group.pk, 'return_query': 'name=Электромонтажник'})
        self.assertEqual(response.status_code, 302)
        self.assertIn('name=', response.url)
        self.a.refresh_from_db(); self.b.refresh_from_db(); self.other.refresh_from_db()
        self.assertEqual(self.a.group, self.group); self.assertEqual(self.b.group, self.group)
        self.assertEqual(self.a.macro_group, self.macro); self.assertIsNone(self.b.macro_group)
        self.assertIsNone(self.other.group)
        logs=AuditLog.objects.filter(entity_type='resources.Brigade', action='UPDATE')
        self.assertEqual(logs.count(), 2)
        self.assertEqual(logs.get(entity_id=str(self.a.pk)).old_value, {'group_id': None})
        self.assertEqual(self.post(**{'assignment-group': self.group.pk}).status_code, 302)
        self.assertEqual(logs.count(), 2, 'Unchanged assignments should not create duplicate audit entries')

    def test_macro_group_is_not_editable_and_group_can_be_cleared(self):
        self.post(**{'assignment-group':self.group.pk,'assignment-macro_group':self.macro.pk})
        self.a.refresh_from_db();self.b.refresh_from_db()
        self.assertEqual(self.b.group,self.group);self.assertIsNone(self.b.macro_group)
        self.assertEqual(self.a.macro_group,self.macro)
        self.post(**{'assignment-group':'clear'});self.b.refresh_from_db();self.assertIsNone(self.b.group)

    def test_empty_or_invalid_values_keep_selection_and_do_not_change_records(self):
        for values in [{}, {'assignment-group': 'invalid'}]:
            response=self.post(**values)
            self.assertEqual(response.status_code, 400)
            self.assertEqual([row.pk for row in response.context['rows']], [self.a.pk, self.b.pk])
            self.assertContains(response, f'name="selected" value="{self.a.pk}"', status_code=400)
        self.assertEqual(self.client.post(self.url, {'assignment-group': self.group.pk}).status_code, 302)
        self.assertEqual(self.client.post(self.url, {'selected':['invalid'], 'assignment-group':self.group.pk}).status_code,404)
        self.a.refresh_from_db(); self.assertIsNone(self.a.group)
        self.assertFalse(AuditLog.objects.exists())

    def test_rejects_foreign_targets_or_selected_rows_without_partial_updates(self):
        foreign=Company.objects.create(name='Foreign assignment')
        group=BrigadeGroup.objects.create(company=foreign,name='Чужая группа')
        macro=BrigadeMacroGroup.objects.create(company=foreign,name='Чужая макрогруппа')
        row=Brigade.objects.create(company=foreign,name='Чужая должность')
        for values in [{'assignment-group':group.pk},{'assignment-macro_group':macro.pk}]:
            self.assertEqual(self.post(**values).status_code,400)
        self.assertEqual(self.post(selected=[self.a.pk,row.pk],**{'assignment-group':self.group.pk}).status_code,404)
        self.a.refresh_from_db(); self.assertIsNone(self.a.group)
        self.assertFalse(AuditLog.objects.exists())
        response=self.client.get(reverse('resources:brigade_list'),{'staffing_current':''})
        self.assertNotContains(response,'Чужая группа'); self.assertNotContains(response,'Чужая макрогруппа')

    def test_planner_can_select_and_assign_without_delete_permission(self):
        response=self.client.get(reverse('resources:brigade_list'),{'staffing_current':''})
        self.assertContains(response,'data-bulk-group-open')
        self.assertContains(response,'data-bulk-row')
        self.assertNotContains(response,'Удалить выбранные')
        self.assertEqual(self.client.get(self.url).status_code,405)
        for code in ['MANAGER','FOREMAN','OBSERVER']:
            self.user.role=Role.objects.get(code=code); self.user.save()
            self.assertEqual(self.post(**{'assignment-group':self.group.pk}).status_code,403)
            if code!='FOREMAN':
                self.assertNotContains(self.client.get(reverse('resources:brigade_list')),'data-bulk-group-open')
        self.a.refresh_from_db(); self.assertIsNone(self.a.group)

    def test_zup_refresh_keeps_assigned_groups(self):
        from .zup_positions import sync_names
        self.post(**{'assignment-group':self.group.pk,'assignment-macro_group':self.macro.pk})
        sync_names(self.company.pk,[self.a.name,self.b.name])
        self.a.refresh_from_db(); self.b.refresh_from_db()
        self.assertEqual((self.a.group,self.a.macro_group),(self.group,self.macro))
        self.assertEqual(self.b.group,self.group);self.assertIsNone(self.b.macro_group)

    def test_assignment_can_be_undone_when_groups_did_not_change(self):
        self.post(**{'assignment-group':self.group.pk})
        batch=BrigadeGroupAssignmentBatch.objects.get()
        preview=self.client.get(reverse('resources:brigade_group_undo',args=[batch.pk]))
        self.assertContains(preview,'Проверка пройдена')
        response=self.client.post(reverse('resources:brigade_group_undo',args=[batch.pk]),
            {'reason':'Ошибочно выбрана группа водителей','confirm':'on'})
        self.assertRedirects(response,reverse('resources:brigade_list'))
        self.a.refresh_from_db();self.b.refresh_from_db();batch.refresh_from_db()
        self.assertIsNone(self.a.group);self.assertIsNone(self.b.group);self.assertIsNotNone(batch.reverted_at)
        self.assertEqual(AuditLog.objects.filter(comment__contains='Отмена назначения группы').count(),2)

    def test_later_group_change_blocks_undo_but_other_fields_do_not(self):
        self.post(**{'assignment-group':self.group.pk})
        batch=BrigadeGroupAssignmentBatch.objects.get()
        self.a.description='Допустимое изменение вне групп';self.a.save(update_fields=['description'])
        other_group=BrigadeGroup.objects.create(company=self.company,name='Другая группа')
        Brigade.objects.filter(pk=self.b.pk).update(group=other_group)
        response=self.client.post(reverse('resources:brigade_group_undo',args=[batch.pk]),
            {'reason':'Проверка','confirm':'on'})
        self.assertContains(response,'Отмена заблокирована')
        self.assertContains(response,'группа уже изменена повторно')
        self.a.refresh_from_db();self.b.refresh_from_db();batch.refresh_from_db()
        self.assertEqual(self.a.group,self.group);self.assertEqual(self.b.group,other_group)
        self.assertIsNone(batch.reverted_at)


import json, os, shutil, subprocess
from pathlib import Path
from unittest import skipUnless
from django.contrib.staticfiles.testing import StaticLiveServerTestCase


@skipUnless(os.environ.get('BULK_GROUP_BROWSER_TESTS') == '1', 'Optional group-assignment browser scenario')
class BulkPositionGroupBrowserTests(StaticLiveServerTestCase):
    serialized_rollback = True

    def test_selected_positions_can_be_grouped_from_catalogue(self):
        catalogue_fixtures.BrigadeCatalogTests.setUp(self)
        a=Brigade.objects.create(company=self.company,name='Электромонтажник 4 разряда')
        b=Brigade.objects.create(company=self.company,name='Электромонтажник 5 разряда')
        other=Brigade.objects.create(company=self.company,name='Сварщик')
        config={'base':self.live_server_url,'list':reverse('resources:brigade_list'),
                'cookie':self.client.cookies['sessionid'].value,'chromium':shutil.which('chromium')}
        script=Path(__file__).resolve().parents[2]/'tests/browser/brigade_bulk_group.js'
        result=subprocess.run(['node',str(script)],cwd=script.parents[2],text=True,capture_output=True,
                              env=dict(os.environ,BULK_GROUP_BROWSER_CONFIG=json.dumps(config)),timeout=100)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
        a.refresh_from_db();b.refresh_from_db();other.refresh_from_db()
        self.assertIsNone(a.group);self.assertIsNone(a.macro_group)
        self.assertIsNone(b.group);self.assertIsNone(b.macro_group)
        self.assertIsNone(other.group);self.assertIsNone(other.macro_group)
        print(result.stdout.strip())
