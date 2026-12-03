from io import BytesIO

from django.contrib import admin
from django.test import RequestFactory, TestCase
from django.urls import NoReverseMatch, reverse

from apps.accounts.models import Company, Role, User
from apps.planning.models import LoadProfile
from apps.projects.models import ConstructionObject, Project, Section
from .admin import ProjectWorkAdmin, ProjectWorkItemAdmin
from .forms import ProjectWorkForm, ProjectWorkItemForm
from .models import MeasurementUnit, ProjectWork, ProjectWorkItem


class InternalWorkRevisionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company=Company.objects.create(name='Internal work revisions')
        cls.project=Project.objects.create(company=cls.company,name='Проект')
        cls.obj=ConstructionObject.objects.create(company=cls.company,project=cls.project,name='КТП')
        cls.section=Section.objects.create(company=cls.company,construction_object=cls.obj,name='Раздел')
        cls.profile=LoadProfile.objects.create(company=cls.company,name='Равномерный')
        MeasurementUnit.objects.get_or_create(company=cls.company,symbol='м',defaults={'name':'метр'})
        cls.simple=ProjectWork.objects.create(company=cls.company,section=cls.section,
            name='Самостоятельная работа',unit='м',unit_price=10,load_profile=cls.profile)
        cls.package=ProjectWork.objects.create(company=cls.company,section=cls.section,
            name='Комплекс',kind='COMPOSITE',unit='м',unit_price=50)
        cls.item=ProjectWorkItem.objects.create(company=cls.company,project_work=cls.package,
            name='Работа в комплексе',unit='м',load_profile=cls.profile,quantity_per_unit=1,weight=100)
        cls.admin=User.objects.create_user(username='revision-admin',company=cls.company,
            role=Role.objects.get(code='ADMIN'))
        cls.planner=User.objects.create_user(username='revision-planner',company=cls.company,
            role=Role.objects.get(code='PLANNER'))
        cls.planner.assigned_objects.add(cls.obj)

    def data(self,**extra):
        return {'name':self.simple.name,'project':self.project.pk,'construction_object':self.obj.pk,
            'section':self.section.pk,'kind':'SIMPLE','unit':'м','unit_price':'10','status':'PLANNED',
            'load_profile':self.profile.pk,'allow_fractional':'on',**extra}

    def item_data(self,**extra):
        return {'name':self.item.name,'unit':'м','load_profile':self.profile.pk,
            'quantity_per_unit':'1','weight':'100',**extra}

    def mark_internal(self):
        ProjectWork.objects.filter(pk=self.simple.pk).update(is_legacy_structure=True)
        ProjectWorkItem.objects.filter(pk=self.item.pk).update(is_legacy_structure=True)

    def test_work_forms_do_not_expose_or_accept_manual_revision_flag(self):
        for user in (self.admin,self.planner):
            self.assertNotIn('is_legacy_structure',ProjectWorkForm(instance=self.simple,user=user).fields)
            self.assertNotIn('is_legacy_structure',ProjectWorkItemForm(instance=self.item,user=user).fields)
        self.client.force_login(self.admin)
        response=self.client.post(reverse('works:work_create'),self.data(
            name='Новая работа',is_legacy_structure='on'))
        self.assertEqual(response.status_code,302)
        self.assertFalse(ProjectWork.objects.get(name='Новая работа').is_legacy_structure)

    def test_normal_edit_preserves_internal_revision_state(self):
        work_form=ProjectWorkForm(self.data(name='Уточнено'),instance=ProjectWork.objects.get(pk=self.simple.pk),
            user=self.admin)
        item_form=ProjectWorkItemForm(self.item_data(name='Уточнено в комплексе'),
            instance=ProjectWorkItem.objects.get(pk=self.item.pk),user=self.admin)
        self.assertTrue(work_form.is_valid(),work_form.errors)
        self.assertTrue(item_form.is_valid(),item_form.errors)
        self.mark_internal()
        work_form.save();item_form.save()
        self.assertTrue(ProjectWork.objects.get(pk=self.simple.pk).is_legacy_structure)
        self.assertTrue(ProjectWorkItem.objects.get(pk=self.item.pk).is_legacy_structure)

    def test_catalogue_has_no_marker_filter_or_bulk_action(self):
        self.mark_internal();self.client.force_login(self.admin)
        response=self.client.get(reverse('works:work_list'),{'legacy_only':'on'})
        self.assertEqual(response.status_code,200)
        self.assertContains(response,self.simple.name)
        self.assertContains(response,self.item.name)
        self.assertNotIn('legacy_only',response.context['filter_form'].fields)
        self.assertNotContains(response,'data-legacy-structure')
        self.assertNotContains(response,'data-bulk-legacy')
        self.assertNotContains(response,'Старая структура')
        with self.assertRaises(NoReverseMatch):reverse('works:legacy_structure_bulk')

    def test_excel_and_django_admin_do_not_expose_internal_revision_state(self):
        import openpyxl
        self.client.force_login(self.admin)
        response=self.client.get(reverse('works:work_list'),{'export':'xlsx'})
        workbook=openpyxl.load_workbook(BytesIO(response.content))
        for sheet in workbook:
            self.assertNotIn('Старая структура',[cell.value for cell in sheet[1]])
        request=RequestFactory().get('/admin/');request.user=self.admin
        for model,admin_class,obj in ((ProjectWork,ProjectWorkAdmin,self.simple),
                (ProjectWorkItem,ProjectWorkItemAdmin,self.item)):
            model_admin=admin_class(model,admin.site)
            self.assertIn('is_legacy_structure',model_admin.get_exclude(request,obj))
            self.assertNotIn('is_legacy_structure',model_admin.get_list_display(request))
