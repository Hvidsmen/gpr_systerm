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

    def test_external_equipment_deduplication_and_edits(self):
        from django.core import signing
        from .smg_meeting import SALT
        from apps.resources.models import EquipmentType
        self.client.force_login(self.planner)
        self.obj.is_external = True
        self.obj.save()
        data = self.preview(self.plan)
        payload = signing.loads(data['preview_token'], salt=SALT)
        source = next(r for r in payload['entries'] if r['row']==10 and r['column']==1)
        payload['entries'] = [dict(source, row=i, name='КТМ-10В',quantity=str(q))
                              for i,q in [(30,3),(32,1),(34,1),(36,1),(38,1)]]
        data.update(action='external_30',preview_token=signing.dumps(payload,salt=SALT),
                    external_name_30=' КТМ-10В ',skip_36='on',map_38=data['map_10'],amount_30_1='4')
        response = self.client.post(self.plan,data)
        self.assertContains(response,'Внешняя техника')
        self.assertFalse(self.schedule.entries.exists())
        self.assertEqual(response.context['issues'],0)
        lines = list(response.context['lines'])
        self.assertTrue(all(line['selected']==lines[0]['selected'] for line in lines[:3]))
        self.assertTrue(lines[3]['skip'])
        self.assertEqual(lines[4]['selected'],data['map_10'])
        self.assertEqual(Decimal(response.context['resolved'][0]['quantity']),6)
        self.client.post(self.plan,data)
        self.assertIsNone(EquipmentType.objects.get(company=self.company,name='КТМ-10В',is_external=True).parent)
        data.update(action='apply',amount_30_1='3',skip_38='on')
        for line in lines[:3]:
            data[f"map_{line['row']}"]=line['selected']
        self.assertEqual(self.client.post(self.plan,data).status_code,302)
        self.assertEqual(Decimal(self.schedule.entries.get().rows[0]['planned_count']),5)

    def test_external_labor_and_internal_guard(self):
        from apps.resources.models import Brigade
        self.client.force_login(self.admin)
        data = self.preview(self.plan)
        data.update(action='external_7',external_name_7='Мастер подрядчика')
        self.assertEqual(self.client.post(self.plan,data).status_code,403)
        self.obj.is_external = True
        self.obj.save()
        data = self.preview(self.day)
        data.update(action='external_5')
        self.assertEqual(self.client.post(self.day,data).status_code,403)
        data.update(action='external_8',external_name_8='Мастер подрядчика')
        result = self.client.post(self.day,data)
        self.assertContains(result,'Внешняя должность')
        self.assertFalse(LaborFact.objects.exists())
        data.update(action='apply',map_8=next(r['selected'] for r in result.context['lines'] if r['row']==8))
        self.assertEqual(self.client.post(self.day,data).status_code,302)
        self.assertEqual(LaborFact.objects.get().brigade,Brigade.objects.get(name='Мастер подрядчика',is_external=True))
