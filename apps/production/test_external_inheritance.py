from django.test import TestCase
from django.urls import reverse

from apps.planning.models import SubobjectWorkOrigin
from apps.projects.models import Section
from apps.works.models import ProjectWork
from . import test_batch_save as batch, test_dispatch as fixtures
from .models import DailyFact
from .production_entry import inherit_parent_works


class ExternalInheritanceTests(TestCase):
    setUpTestData = classmethod(fixtures.DispatcherTests.setUpTestData.__func__)

    def setUp(self):
        self.user = self.users['DISPATCHER']
        self.client.force_login(self.user)
        self.obj.parent = self.other
        self.obj.is_external = True
        self.obj.save(update_fields=['parent', 'is_external'])
        parent_section = Section.objects.create(company=self.company, construction_object=self.other, name='УЗА')
        self.source = ProjectWork.objects.create(
            company=self.company, section=parent_section, name='Работа макрообъекта', unit='м',
        )

    def page(self):
        return self.client.get(self.url, {'construction_object': self.obj.pk, 'date': self.day, 'section': 'works'})

    def assert_no_parent_copy(self):
        self.assertFalse(self.obj.sections.filter(name=self.source.section.name).exists())
        self.assertFalse(SubobjectWorkOrigin.objects.filter(source_work=self.source).exists())

    def test_external_day_preserves_planned_copy_and_own_catalogue(self):
        # A previous explicit choice from the parent is already in the applied schedule.
        original = ProjectWork.objects.create(
            company=self.company, section=self.source.section, name=self.work.name, unit=self.work.unit,
        )
        link = SubobjectWorkOrigin.objects.create(company=self.company, source_work=original, local_work=self.work)
        own = ProjectWork.objects.create(company=self.company, section=self.work.section, name='Бурение', unit='м')
        response = self.page()
        self.assertEqual(response.status_code, 200)
        self.assert_no_parent_copy()
        choices = response.context['production_work_choices']
        self.assertEqual({row['work'] for row in choices}, {self.work.pk, own.pk})
        self.assertEqual(self.schedule.entries.get(kind='work').metadata['id'], self.work.pk)
        self.assertTrue(SubobjectWorkOrigin.objects.filter(pk=link.pk, local_work=self.work).exists())

    def test_external_direct_call_and_batch_save_do_not_copy(self):
        inherit_parent_works(self.obj, self.user)
        self.assert_no_parent_copy()
        self.batch_url = reverse('production:production_batch_save')
        row = batch.ProductionBatchSaveTests.work_row(self)
        response = batch.ProductionBatchSaveTests.request(self, [row])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(DailyFact.objects.get().project_work, self.work)
        self.assert_no_parent_copy()

    def test_internal_day_still_inherits_once(self):
        self.obj.is_external = False
        self.obj.save(update_fields=['is_external'])
        response = self.page()
        self.assertEqual(response.status_code, 200)
        inherit_parent_works(self.obj, self.user)
        link = SubobjectWorkOrigin.objects.get(source_work=self.source)
        self.assertEqual(link.local_work.section.construction_object, self.obj)
        self.assertIn(link.local_work_id, {row['work'] for row in response.context['production_work_choices']})
