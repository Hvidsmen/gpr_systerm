import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.models import Company, Role, User
from apps.audit.models import AuditLog
from core.permissions import EQUIPMENT_CATALOG_MANAGER
from .models import Equipment, EquipmentCategory, EquipmentType


class EquipmentBulkGroupTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name='Массовые группы техники')
        self.user = User.objects.create_user(username='equipment-bulk-group', company=self.company,
            role=Role.objects.get(code='ADMIN'))
        self.client.force_login(self.user)
        self.old = EquipmentCategory.objects.create(company=self.company, name='Старая группа')
        self.new = EquipmentCategory.objects.create(company=self.company, name='Новая группа')
        self.root = EquipmentType.objects.create(company=self.company, name='Спецавтомобили', category=self.old)
        self.model = EquipmentType.objects.create(company=self.company, name='ПРМ 7721Р4', parent=self.root)
        self.model_two = EquipmentType.objects.create(company=self.company, name='ПРМ 7721Р4-10', parent=self.root)
        self.machine = Equipment.objects.create(company=self.company, type=self.model, plate_number='А001АА')
        self.direct = Equipment.objects.create(company=self.company, type=self.root, plate_number='А002АА')
        self.other = EquipmentType.objects.create(company=self.company, name='Краны', category=self.old)
        self.other_machine = Equipment.objects.create(company=self.company, type=self.other, plate_number='А003АА')
        self.url = reverse('resources:equipment_bulk_group')

    def post(self, selected=None, category=None, **extra):
        return self.client.post(self.url, {
            'selected': selected or [self.model.pk, self.model_two.pk],
            'assignment-category': category if category is not None else self.new.pk,
            **extra,
        })

    def test_selected_models_change_their_planning_root_once_and_propagate(self):
        response = self.post(return_query='view=table&name=ПРМ&page=2')
        self.assertEqual(response.status_code, 302)
        self.assertIn('view=table', response.url); self.assertIn('name=', response.url)
        for row, field in [(self.root, 'category_id'), (self.model, 'category_id'),
                           (self.model_two, 'category_id'), (self.machine, 'catalogue_group_id'),
                           (self.direct, 'catalogue_group_id')]:
            row.refresh_from_db(); self.assertEqual(getattr(row, field), self.new.pk)
        self.other.refresh_from_db(); self.other_machine.refresh_from_db()
        self.assertEqual(self.other.category_id, self.old.pk)
        self.assertEqual(self.other_machine.catalogue_group_id, self.old.pk)
        logs = AuditLog.objects.filter(entity_type='resources.EquipmentType', action='UPDATE')
        self.assertEqual(logs.count(), 1)
        self.assertEqual(logs.get().entity_id, str(self.root.pk))
        self.assertEqual(logs.get().old_value, {'category_id': self.old.pk})
        self.assertEqual(self.post().status_code, 302)
        self.assertEqual(AuditLog.objects.filter(entity_type='resources.EquipmentType', action='UPDATE').count(), 1,
            'Повторное назначение не должно создавать лишний аудит')

    def test_group_can_be_cleared_for_multiple_planning_positions(self):
        response = self.post(selected=[self.model.pk, self.other.pk], category='clear')
        self.assertEqual(response.status_code, 302)
        for row, field in [(self.root, 'category_id'), (self.model, 'category_id'),
                           (self.machine, 'catalogue_group_id'), (self.other, 'category_id'),
                           (self.other_machine, 'catalogue_group_id')]:
            row.refresh_from_db(); self.assertIsNone(getattr(row, field))
        self.assertContains(self.client.get(response.url), 'Группа техники сохранена')

    def test_invalid_or_foreign_selection_is_atomic(self):
        foreign = Company.objects.create(name='Чужая техника')
        foreign_group = EquipmentCategory.objects.create(company=foreign, name='Чужая группа')
        foreign_type = EquipmentType.objects.create(company=foreign, name='Чужой автомобиль', category=foreign_group)
        for selected, category, status in [
            ([self.model.pk], foreign_group.pk, 400),
            ([self.model.pk, foreign_type.pk], self.new.pk, 404),
            (['bad'], self.new.pk, 404),
        ]:
            response = self.post(selected=selected, category=category)
            self.assertEqual(response.status_code, status)
        self.root.refresh_from_db(); self.model.refresh_from_db(); self.machine.refresh_from_db()
        self.assertEqual(self.root.category_id, self.old.pk)
        self.assertEqual(self.model.category_id, self.old.pk)
        self.assertEqual(self.machine.catalogue_group_id, self.old.pk)
        self.assertFalse(AuditLog.objects.exists())

    def test_form_errors_keep_selection_and_empty_selection_is_rejected(self):
        response = self.post(category='')
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, f'name="selected" value="{self.model.pk}"', status_code=400)
        response = self.client.post(self.url, {'assignment-category': self.new.pk})
        self.assertEqual(response.status_code, 302)
        self.root.refresh_from_db(); self.assertEqual(self.root.category_id, self.old.pk)

    def test_catalogue_page_exposes_bulk_group_for_models_and_authorized_roles(self):
        page = self.client.get(reverse('resources:equipment_type_list'), {'view':'table'})
        self.assertContains(page, 'data-equipment-bulk-group-open')
        self.assertContains(page, f'data-equipment-root="{self.root.pk}"')
        self.assertContains(page, 'data-equipment-bulk-group-dialog')
        manager = User.objects.create_user(username='equipment-catalogue-manager', company=self.company,
            role=Role.objects.get(code=EQUIPMENT_CATALOG_MANAGER))
        self.client.force_login(manager)
        self.assertEqual(self.post(selected=[self.model.pk]).status_code, 302)
        self.assertContains(self.client.get(reverse('resources:equipment_type_list')), 'data-equipment-bulk-group-open')
        for code in ['MANAGER', 'OBSERVER']:
            manager.role = Role.objects.get(code=code); manager.save(update_fields=['role'])
            self.assertEqual(self.post(selected=[self.model.pk], category=self.old.pk).status_code, 403)


@skipUnless(os.environ.get('EQUIPMENT_BULK_GROUP_BROWSER_TESTS') == '1',
    'Optional equipment bulk-group browser scenario')
class EquipmentBulkGroupBrowserTests(StaticLiveServerTestCase):
    serialized_rollback = True

    def test_selected_models_change_group_with_one_dialog_action(self):
        company = Company.objects.create(name='Массовые группы техники · браузер')
        user = User.objects.create_user(username='equipment-bulk-browser', company=company,
            role=Role.objects.get(code='ADMIN'))
        old = EquipmentCategory.objects.create(company=company, name='Спец. автомобили')
        new = EquipmentCategory.objects.create(company=company, name='Транспортная техника')
        root = EquipmentType.objects.create(company=company, name='Спецавтомобили', category=old)
        first = EquipmentType.objects.create(company=company, name='ПРМ 7721Р4', parent=root)
        second = EquipmentType.objects.create(company=company, name='ПРМ 7721Р4-10', parent=root)
        client = Client(); client.force_login(user)
        config = {'base': self.live_server_url, 'list': reverse('resources:equipment_type_list'),
            'cookie': client.cookies['sessionid'].value, 'group': new.name,
            'root': root.pk, 'first': first.pk, 'second': second.pk,
            'chromium': shutil.which('chromium')}
        script = Path(__file__).resolve().parents[2] / 'tests/browser/equipment_bulk_group.js'
        result = subprocess.run(['node', str(script)], cwd=script.parents[2], text=True,
            capture_output=True, env=dict(os.environ, EQUIPMENT_BULK_GROUP_CONFIG=json.dumps(config)), timeout=100)
        self.assertEqual(result.returncode, 0, result.stdout + '\n' + result.stderr)
        root.refresh_from_db(); first.refresh_from_db(); second.refresh_from_db()
        self.assertEqual(root.category, new)
        self.assertEqual(first.category, new); self.assertEqual(second.category, new)
        print(result.stdout.strip())
