from datetime import date

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User, Role
from apps.works.models import ComplexObject, MeasurementUnit, ProjectWork
from . import test_workspace as fixtures
from .models import DailySchedule, LoadProfile, LoadProfileItem, WorkMonthAllocation
from .workspace_services import WorkspaceService


class QuickPlanningWorkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.section=cls.simple.section
        cls.unit=MeasurementUnit.objects.create(company=cls.company,symbol='м2',name='Квадратный метр')
        cls.profile=LoadProfile.objects.create(company=cls.company,name='Равномерный')
        LoadProfileItem.objects.create(company=cls.company,profile=cls.profile,workday_number=1,percentage=100)
        cls.complex_object=ComplexObject.objects.create(company=cls.company,construction_object=cls.obj,section=cls.section,name='Корпус 1')

    def setUp(self):
        self.admin=User.objects.create_user(
            username='quick-work-admin',company=self.company,role=Role.objects.get(code='ADMIN'),
        )
        self.client.force_login(self.admin)
        self.workspace=WorkspaceService.create(self.planner,self.obj,'Быстрое создание',fixtures.JAN,date(2026,3,31))
        self.version=self.workspace.baseline_version
        self.url=reverse('planning:quick_work_create')

    def payload(self,**changes):
        return {'construction_object':self.obj.pk,'kind':'simple','name':'Новая работа','section':self.section.pk,
            'complex_object':'','unit':self.unit.pk,'load_profile':self.profile.pk}|changes

    def test_planner_cannot_create_catalogue_work(self):
        self.client.force_login(self.planner)
        response=self.client.post(self.url,self.payload())
        self.assertEqual(response.status_code,403)
        self.assertFalse(ProjectWork.objects.filter(name='Новая работа').exists())

    def test_simple_work_is_created_and_can_be_added_to_gpr(self):
        response=self.client.post(self.url,self.payload())
        self.assertEqual(response.status_code,200,response.content)
        data=response.json();self.assertTrue(data['created']);self.assertEqual(data['option']['level'],'work')
        work=ProjectWork.objects.get(name='Новая работа')
        self.assertEqual((work.kind,work.section_id,work.unit,work.load_profile_id),('SIMPLE',self.section.pk,'м2',self.profile.pk))
        add=self.client.post(reverse('planning:workspace_add_branch',args=[self.version.pk]),{'selection':data['token'],'months':[str(fixtures.JAN)]})
        self.assertEqual(add.status_code,302)
        self.assertTrue(WorkMonthAllocation.objects.filter(version=self.version,work=work,month=fixtures.JAN).exists())

    def test_composite_work_uses_selected_complex_object_and_duplicate_is_reused(self):
        payload=self.payload(kind='composite',name='Новый комплекс',complex_object=self.complex_object.pk,load_profile='')
        first=self.client.post(self.url,payload)
        self.assertEqual(first.status_code,200,first.content)
        data=first.json();self.assertEqual(data['option']['level'],'package')
        work=ProjectWork.objects.get(name='Новый комплекс')
        self.assertEqual((work.kind,work.complex_object_id,work.section_id),('COMPOSITE',self.complex_object.pk,self.section.pk))
        second=self.client.post(self.url,payload).json()
        self.assertFalse(second['created']);self.assertEqual(second['token'],data['token'])
        self.assertEqual(ProjectWork.objects.filter(name='Новый комплекс').count(),1)

    def test_complex_object_is_created_then_used_by_composite_work(self):
        response=self.client.post(self.url,self.payload(kind='object',name='Новый корпус',unit='',load_profile=''))
        self.assertEqual(response.status_code,200,response.content)
        data=response.json();self.assertTrue(data['created']);self.assertEqual(data['kind'],'object')
        complex_object=ComplexObject.objects.get(name='Новый корпус')
        self.assertEqual((complex_object.construction_object_id,complex_object.section_id),(self.obj.pk,self.section.pk))
        work_response=self.client.post(self.url,self.payload(kind='composite',name='Монтаж корпуса',
            complex_object=complex_object.pk,load_profile=''))
        self.assertEqual(work_response.status_code,200,work_response.content)
        work=ProjectWork.objects.get(name='Монтаж корпуса')
        self.assertEqual((work.kind,work.complex_object_id),('COMPOSITE',complex_object.pk))
        duplicate=self.client.post(self.url,self.payload(kind='object',name='Новый корпус',unit='',load_profile='')).json()
        self.assertFalse(duplicate['created']);self.assertEqual(duplicate['object']['id'],complex_object.pk)

    def test_required_quick_fields_are_validated_without_creating_partial_work(self):
        response=self.client.post(self.url,self.payload(name='',load_profile=''))
        self.assertEqual(response.status_code,400)
        self.assertEqual(set(response.json()['errors']),{'name','load_profile'})
        self.assertFalse(ProjectWork.objects.filter(name='Новая работа').exists())

    def test_quick_work_can_be_added_to_smg(self):
        schedule=DailySchedule.objects.create(company=self.company,construction_object=self.obj,source=self.version,
            month=fixtures.JAN,revision=1,created_by=self.planner)
        created=self.client.post(self.url,self.payload(name='Работа СМГ')).json()
        response=self.client.post(reverse('planning:daily_schedule_detail',args=[schedule.pk]),{'kind':'work','selection':created['token']})
        self.assertEqual(response.status_code,302,response.context['add_form'].errors if response.context else response.content)
        self.assertTrue(schedule.entries.filter(kind='work',label='Работа СМГ').exists())
