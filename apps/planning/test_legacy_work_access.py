from datetime import date
from django.test import TestCase
from django.urls import reverse
from django.core.exceptions import ValidationError
from apps.accounts.models import User,Role
from apps.works.models import ProjectWork,ProjectWorkItem,ComplexObject
from . import test_workspace as fixtures
from .workspace_services import WorkspaceService
from .work_selection import choices,resolve
from .models import DailySchedule
from .daily_schedule_table import add_work_branch
from .work_selection_views import BranchForm,ScheduleBranchForm
from .daily_schedule_table_forms import AddEntryForm
from .workspace_forms import AddWorkForm
from .bulk_add import BulkAddForm

JAN=fixtures.JAN


class LegacyPlanningAccessTests(TestCase):
    setUpTestData=classmethod(fixtures.WorkspaceTests.setUpTestData.__func__)

    def setUp(self):
        self.admin=User.objects.create_user(username='legacy-plan-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        self.workspace=WorkspaceService.create(self.planner,self.obj,'Legacy choices',JAN,date(2026,3,31))
        self.version=self.workspace.baseline_version
        self.schedule=DailySchedule.objects.create(company=self.company,construction_object=self.obj,month=JAN,revision=1,created_by=self.planner)
        self.facility=ComplexObject.objects.create(company=self.company,construction_object=self.obj,name='Facility')
        ProjectWork.objects.filter(pk__in=[self.simple.pk,self.composite.pk]).update(complex_object=self.facility)
        ProjectWork.objects.filter(pk=self.simple.pk).update(is_legacy_structure=True)
        ProjectWorkItem.objects.filter(pk=self.a.pk).update(is_legacy_structure=True)
        self.simple.refresh_from_db();self.a.refresh_from_db()
        self.works=ProjectWork.objects.filter(company=self.company)

    def tokens(self,options):
        return {token for _,group in options if isinstance(group,list) for token,_ in group}

    def test_internal_revision_marker_does_not_hide_work_from_any_picker(self):
        for user in [self.planner,self.admin]:
            for form in [BranchForm(version=self.version,user=user),ScheduleBranchForm(schedule=self.schedule,user=user),AddEntryForm(schedule=self.schedule,user=user)]:
                tokens=self.tokens(form.fields['selection'].choices)
                self.assertIn(f'package:{self.simple.pk}',tokens)
                self.assertIn(f'item:{self.a.pk}',tokens)
                self.assertIn(f'item:{self.b.pk}',tokens)
            for form in [AddWorkForm(workspace=self.workspace,user=user),BulkAddForm(version=self.version,kind='works',user=user)]:
                field=form.fields['work' if 'work' in form.fields else 'items']
                self.assertTrue(field.queryset.filter(pk=self.simple.pk).exists())
                self.assertTrue(field.queryset.filter(pk=self.composite.pk).exists())

    def test_resolver_and_whole_object_include_marked_work(self):
        self.assertEqual(resolve(self.works,f'package:{self.simple.pk}',user=self.planner)[0][0],self.simple)
        self.assertEqual(resolve(self.works,f'item:{self.a.pk}',user=self.admin)[0][1],[self.a.pk])
        rows=resolve(self.works,f'object:{self.facility.pk}',user=self.planner)
        self.assertEqual({work.pk for work,ids in rows},{self.simple.pk,self.composite.pk})
        self.assertEqual(resolve(self.works,f'package:{self.composite.pk}',user=self.admin)[0][1],[])

    def test_gpr_and_smg_accept_work_with_internal_marker(self):
        self.client.force_login(self.planner)
        url=reverse('planning:workspace_add_branch',args=[self.version.pk])
        self.client.post(url,{'selection':f'package:{self.simple.pk}','months':[JAN.isoformat()]})
        self.assertTrue(self.version.work_allocations.filter(work=self.simple).exists())
        entry=add_work_branch(self.planner,self.schedule,f'item:{self.a.pk}')[0]
        self.assertEqual([item['id'] for item in entry.metadata['items']],[self.a.pk])

    def test_editor_component_choices_include_marked_work_and_items(self):
        from apps.works.planning_access import component_options
        options=component_options(self.works,[],self.planner)
        self.assertIn(str(self.simple.pk),options)
        self.assertEqual({item['id'] for item in options[str(self.composite.pk)]},{self.a.pk,self.b.pk})

    def test_archive_remains_the_only_visibility_restriction(self):
        ProjectWork.objects.filter(pk=self.simple.pk).update(is_archived=True)
        ProjectWorkItem.objects.filter(pk=self.a.pk).update(is_archived=True)
        self.simple.refresh_from_db();self.a.refresh_from_db()
        tokens=self.tokens(choices(self.works,user=self.planner))
        self.assertNotIn(f'package:{self.simple.pk}',tokens)
        self.assertNotIn(f'item:{self.a.pk}',tokens)
        self.assertIn(f'item:{self.b.pk}',tokens)
        with self.assertRaises(ValidationError):resolve(self.works,f'package:{self.simple.pk}',user=self.planner)
