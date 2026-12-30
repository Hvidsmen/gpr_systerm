from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.accounts.models import Company, Role, User
from apps.projects.models import ConstructionObject, Project
from .models import BaseCity, Camp, CampObjectLink, MovementReviewRequest, Person


class MovementExcelReviewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Проверка участков Excel')
        cls.admin = User.objects.create_user(username='excel-review', company=cls.company, role=Role.objects.get(code='ADMIN'))
        cls.person = Person.objects.create(company=cls.company, full_name='Учебный Сотрудник')
        cls.city = BaseCity.objects.create(company=cls.company, name='Красноярск')
        cls.camp = Camp.objects.create(company=cls.company, name='ВЖГ КТП-1')
        project = Project.objects.create(company=cls.company, name='СМР')
        cls.parent = ConstructionObject.objects.create(company=cls.company, project=project, name='КТП')
        cls.site = ConstructionObject.objects.create(company=cls.company, project=project, parent=cls.parent, name='КТП-1 Нефтепровод')
        CampObjectLink.objects.create(company=cls.company, camp=cls.camp, construction_object=cls.site)

    def setUp(self):
        self.client.force_login(self.admin)
        self.day = timezone.localdate()

    def make_row(self, site, kind='ARRIVAL', status='OPEN'):
        return MovementReviewRequest.objects.create(company=self.company, person=self.person, source='EXCEL',
            movement_date=self.day, requested_by=self.admin, kind=kind, status=status, site=site, request_number=site)

    def test_mapped_site_survives_draft_confirmation_and_export(self):
        row = self.make_row('Исходное название из Excel')
        url = reverse('personnel:movement_review_accept', args=[row.pk])
        self.client.post(reverse('personnel:movement_excel_sites'), {
            'source_site':row.site, 'construction_object':self.site.pk, 'camp':self.camp.pk,
        })
        data = {
            'planning_position_name':'Инженер', 'position_name':'Инженер', 'employment_kind':'STAFF',
            'phone':'123', 'base_city_choice':self.city.pk, 'movement_date':self.day.isoformat(),
            'planned_hub_departure_date':self.day.isoformat(), 'hub_transport':'SHIFT_BUS',
        }
        for action in ('save', 'confirm'):
            form = self.client.get(url).context['form']
            self.assertEqual(form['construction_object'].value(), self.site.pk)
            self.assertEqual(form['camp'].value(), self.camp.pk)
            response = self.client.post(url, {
                **data, 'review_action':action, 'construction_object':form['construction_object'].value(),
                'camp':form['camp'].value(),
            })
            self.assertEqual(response.status_code, 302)
            row.refresh_from_db()
            self.assertEqual((row.construction_object, row.site_object), (self.parent, self.site))
            self.assertEqual(row.site, 'Исходное название из Excel')
        self.assertEqual(row.status, 'PEREVAKHTA')
        label = 'КТП → КТП-1 Нефтепровод'
        self.assertContains(self.client.get(url), label)
        inbox = reverse('personnel:movement_reviews')
        self.assertContains(self.client.get(inbox), label)
        export = self.client.get(inbox, {'export':'xlsx'})
        sheet = load_workbook(BytesIO(export.content)).active
        headers, values = list(sheet.values)
        self.assertEqual(values[headers.index('Участок')], row.site)
        self.assertEqual(values[headers.index('Проект')], label)

    def test_bulk_mapping_and_manual_correction_keep_exact_object_on_invalid_post(self):
        arrival = self.make_row('КТП-06')
        departure = self.make_row('КТП-07', 'DEPARTURE')
        historic = self.make_row('КТП-06', status='COMPLETED')
        self.client.post(reverse('personnel:movement_excel_sites'), {
            'action':'bulk_assign', 'selected_sites':[arrival.site, departure.site],
            'construction_object':self.site.pk, 'camp':self.camp.pk,
        })
        historic.refresh_from_db()
        self.assertIsNone(historic.site_object_id)
        for row in (arrival, departure):
            url = reverse('personnel:movement_review_accept', args=[row.pk])
            form = self.client.get(url).context['form']
            self.assertEqual(form['construction_object'].value(), self.site.pk)
            self.assertEqual(form['camp'].value(), self.camp.pk)
        other = ConstructionObject.objects.create(company=self.company, project=self.parent.project, name='Другой объект')
        other_camp = Camp.objects.create(company=self.company, name='Другой ВЖГ')
        CampObjectLink.objects.create(company=self.company, camp=other_camp, construction_object=other)
        url = reverse('personnel:movement_review_accept', args=[departure.pk])
        data = {'review_action':'save', 'construction_object':other.pk, 'movement_date':self.day.isoformat()}
        invalid = self.client.post(url, {**data, 'camp':self.camp.pk})
        self.assertContains(invalid, 'Выберите местонахождение выбранного проекта.')
        self.assertEqual(invalid.context['form']['construction_object'].value(), str(other.pk))
        departure.refresh_from_db()
        self.assertEqual(departure.site_object, self.site)
        self.assertEqual(self.client.post(url, {**data, 'camp':other_camp.pk}).status_code, 302)
        departure.refresh_from_db()
        self.assertEqual((departure.construction_object, departure.site_object), (other, other))
        self.assertEqual(departure.from_camp, other_camp)
        self.assertEqual(departure.site, 'КТП-07')

    def test_sibling_sites_validate_camp_before_normalizing_parent(self):
        row = self.make_row('КТП-02')
        sibling = ConstructionObject.objects.create(
            company=self.company, project=self.parent.project, parent=self.parent, name='КТП-2')
        other_camp = Camp.objects.create(company=self.company, name='ВЖГ КТП-2')
        CampObjectLink.objects.create(company=self.company, camp=other_camp, construction_object=sibling)
        url = reverse('personnel:movement_review_accept', args=[row.pk])
        data = {'review_action':'save', 'construction_object':sibling.pk, 'movement_date':self.day.isoformat()}
        invalid = self.client.post(url, {**data, 'camp':self.camp.pk})
        self.assertIn('camp', invalid.context['form'].errors)
        self.assertEqual(self.client.post(url, {**data, 'camp':other_camp.pk}).status_code, 302)
        row.refresh_from_db()
        self.assertEqual((row.construction_object, row.site_object, row.to_camp), (self.parent, sibling, other_camp))

    def test_dispatcher_keeps_site_on_edit_and_can_change_project(self):
        row = MovementReviewRequest.objects.create(
            company=self.company, person=self.person, source='DISPATCHER', kind='ARRIVAL',
            requested_by=self.admin, movement_date=self.day, construction_object=self.parent,
            site_object=self.site, site=self.site.name, to_camp=self.camp)
        url = reverse('personnel:movement_review_accept', args=[row.pk])
        data = {'review_action':'save', 'camp':self.camp.pk, 'movement_date':self.day.isoformat()}
        response = self.client.post(url, {**data, 'construction_object':self.parent.pk, 'note':'Уточнение'})
        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual((row.construction_object, row.site_object, row.site), (self.parent, self.site, self.site.name))
        other = ConstructionObject.objects.create(
            company=self.company, project=self.parent.project, parent=self.parent, name='КТП-2')
        CampObjectLink.objects.create(company=self.company, camp=self.camp, construction_object=other)
        response = self.client.post(url, {**data, 'construction_object':other.pk})
        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual((row.construction_object, row.site_object, row.site), (other, other, other.name))
        response = self.client.post(url, {**data, 'construction_object':'', 'camp':''})
        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual((row.construction_object, row.site_object, row.site), (None, None, ''))
