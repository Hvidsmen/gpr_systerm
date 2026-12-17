from decimal import Decimal
from django.test import TestCase
from django.urls import reverse
from apps.accounts.models import User, Role
from apps.production.models import DailyFact, LaborFact, EquipmentFact
from . import test_workspace as fixtures
from .independent_smg import create
from .test_meeting_import import upload


class SheetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(username='sheet-admin', company=cls.company,
                                             role=Role.objects.get(code='ADMIN'))
        cls.brigade.name = 'Imported brigade'
        cls.brigade.save()
        cls.equipment.name = 'Imported equipment'
        cls.equipment.save()
        cls.schedule = create(cls.planner, cls.obj, fixtures.JAN)
        cls.plan = reverse('planning:smg_meeting_import', args=[cls.schedule.pk])
        cls.day = reverse('production:day_meeting_import') + f'?construction_object={cls.obj.pk}&date=2026-01-02'

    def preview(self, url, title='o', work='Simple'):
        response = self.client.post(url, dict(action='preview', file=upload(title, [(work,'m',2)], variable=True),
                                              sheet=title, kinds=['work','labor','equipment']))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context.get('errors'))
        data = dict(action='apply', preview_token=response.context['token'])
        for line in response.context['lines']:
            data[f"map_{line['row']}"] = line['selected']
        return data

    def test_select_sheet_and_plan_cells(self):
        self.client.force_login(self.planner)
        sheets = self.client.post(self.plan, dict(action='sheets',file=upload(' КТП-1')))
        self.assertEqual(sheets.json()['sheets'], [dict(name=' КТП-1',hidden=False)])
        data = self.preview(self.plan,' КТП-1')
        self.assertFalse(self.schedule.entries.exists())
        response = self.client.post(self.plan, data)
        self.assertEqual(response.status_code,302)
        for kind, field, expected in [('work','quantity',[2,3,0]),('labor','planned_count',[2,3,0]),
                                      ('equipment','planned_count',[1,1,0])]:
            self.assertEqual([Decimal(r[field]) for r in self.schedule.entries.get(kind=kind).rows[:3]],expected)
        self.assertContains(self.client.post(self.plan,data),'Данные изменились')
        self.assertFalse(DailyFact.objects.exists())

    def test_fact_one_day_only(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.day).status_code,403)
        self.obj.is_external = True
        self.obj.save()
        data = self.preview(self.day)
        self.assertEqual(self.client.post(self.day,data).status_code,302)
        fact = DailyFact.objects.get()
        self.assertEqual(fact.date,fixtures.JAN.replace(day=2))
        self.assertEqual(fact.actual_quantity,999)
        self.assertEqual(LaborFact.objects.get().actual_workers,99)
        self.assertEqual(EquipmentFact.objects.get().actual_count,99)
        self.assertFalse(self.schedule.entries.exists())

    def test_manual_match_and_zero(self):
        self.client.force_login(self.planner)
        data = self.preview(self.plan,work='Unknown')
        response = self.client.post(self.plan,data)
        self.assertTrue(response.context['issues'])
        self.assertFalse(self.schedule.entries.exists())
        data['map_4'] = next(o['label'] for o in response.context['directory'] if 'Simple' in o['label'])
        data['amount_4_2'] = '0'
        self.assertEqual(self.client.post(self.plan,data).status_code,302)
        self.assertEqual(Decimal(self.schedule.entries.get(kind='work').rows[1]['quantity']),0)

    def test_internal_object_both_fact_endpoints(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.day, dict(action='sheets',file=upload())).status_code,403)
        from apps.production.meeting_import import objects_for
        self.assertFalse(objects_for(self.admin).filter(pk=self.obj.pk).exists())
        self.obj.is_external = True
        self.obj.save()
        self.assertTrue(objects_for(self.admin).filter(pk=self.obj.pk).exists())
        data = self.preview(self.day)
        self.obj.is_external = False
        self.obj.save()
        self.assertEqual(self.client.post(self.day,data).status_code,403)
        self.assertFalse(DailyFact.objects.exists())

    def test_keep_or_explicitly_replace(self):
        self.client.force_login(self.admin)
        self.obj.is_external = True
        self.obj.save()
        data = self.preview(self.day)
        self.assertEqual(self.client.post(self.day,data).status_code,302)
        data = self.preview(self.day)
        data['amount_5_2'] = '12,5'
        self.assertEqual(self.client.post(self.day,data).status_code,302)
        self.assertEqual(DailyFact.objects.get().actual_quantity,999)
        data['replace'] = 'on'
        self.assertEqual(self.client.post(self.day,data).status_code,302)
        self.assertEqual(DailyFact.objects.get().actual_quantity,Decimal('12.5'))

    def test_buttons_follow_external_flag(self):
        self.client.force_login(self.admin)
        url = reverse('production:fact_day_workspace')
        params = dict(date='2026-01-02', construction_object=self.obj.pk, section='labor')
        self.assertNotContains(self.client.get(url, params), 'Загрузить факт из Excel')
        self.obj.is_external = True
        self.obj.save()
        for section in ['labor','mechanization','works']:
            params['section'] = section
            self.assertContains(self.client.get(url, params), 'Загрузить факт из Excel')
        detail = self.client.get(reverse('planning:daily_schedule_detail', args=[self.schedule.pk]))
        self.assertContains(detail, 'Загрузить план из Excel', count=1)
        menu = detail.content.decode().split('id="smg-more-actions"', 1)[1].split('</div>', 1)[0]
        self.assertIn(f'href="{self.plan}">Загрузить план из Excel</a>', menu)
        self.assertContains(self.client.get(self.plan), 'План СМГ из Excel')
