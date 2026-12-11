from datetime import date,datetime,timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from apps.accounts.models import Company, Role, User
from apps.projects.models import Project, ConstructionObject
from apps.resources.models import Employee,Position
from .models import (Camp, CampObjectLink, CampStay, Person, RecruitmentRequest,
                     RecruitmentCandidate, ArrivalPreparation, CandidateDocument, HousingEvent,BaseCity,
                     MovementReviewRequest,TalentPoolCandidate,TalentPoolStageEvent)
from . import recruitment as service


class RecruitmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company=Company.objects.create(name='Подбор test')
        cls.other=Company.objects.create(name='Другая компания')
        cls.project=Project.objects.create(company=cls.company,name='Проект')
        cls.obj=ConstructionObject.objects.create(company=cls.company,project=cls.project,name='КТП')
        cls.position=Position.objects.create(company=cls.company,name='Монтажник',code='montazhnik')
        cls.base_city=BaseCity.objects.create(company=cls.company,name='Уфа')
        cls.camp=Camp.objects.create(company=cls.company,name='Местонахождение')
        CampObjectLink.objects.create(company=cls.company,camp=cls.camp,construction_object=cls.obj)
        cls.unlinked=Camp.objects.create(company=cls.company,name='Другое местонахождение')
        cls.foreign_camp=Camp.objects.create(company=cls.other,name='Чужое местонахождение')
        cls.day=timezone.localdate()-timedelta(days=1)
        cls.dispatch=User.objects.create_user(username='dispatch-recruit',company=cls.company,role=Role.objects.get(code='PERSONNEL_DISPATCHER'))
        cls.hr_head=User.objects.create_user(username='hr-head-recruit',first_name='Ирина',last_name='Руководитель',company=cls.company,role=Role.objects.get(code='HR_HEAD'))
        cls.recruiter=User.objects.create_user(username='recruiter',company=cls.company,role=Role.objects.get(code='RECRUITER'))
        cls.recruiter2=User.objects.create_user(username='recruiter2',company=cls.company,role=Role.objects.get(code='RECRUITER'))
        cls.recruitment_head=User.objects.create_user(username='recruitment-head',company=cls.company,role=Role.objects.get(code='RECRUITMENT_HEAD'))
        cls.recruitment_requester=User.objects.create_user(username='recruitment-requester',company=cls.company,role=Role.objects.get(code='RECRUITMENT_REQUESTER'))
        cls.perevakhta=User.objects.create_user(username='recruitment-perevakhta',company=cls.company,role=Role.objects.get(code='PEREVAKHTA_SPECIALIST'))
        cls.manager=User.objects.create_user(username='recruitment-manager',company=cls.company,role=Role.objects.get(code='MANAGER'))
        cls.labor_economist=User.objects.create_user(username='recruitment-labor',company=cls.company,role=Role.objects.get(code='LABOR_ECONOMIST'))
        cls.admin=User.objects.create_user(username='recruitment-admin',company=cls.company,role=Role.objects.get(code='ADMIN'))
        cls.foreign=User.objects.create_user(username='recruit-foreign',company=cls.other,role=Role.objects.get(code='RECRUITER'))
        cls.foreign_hr_head=User.objects.create_user(username='hr-head-foreign',company=cls.other,role=Role.objects.get(code='HR_HEAD'))
        cls.employee=Employee.objects.create(company=cls.company,last_name='Оформленный',first_name='Сотрудник',employee_number='R-001')
        cls.foreign_employee=Employee.objects.create(company=cls.other,last_name='Чужой',first_name='Сотрудник')
    def values(self,**extra):
        return {'construction_object':self.obj,'camp':self.camp,'position_ref':self.position,'position':'Монтажник','quantity':2,'required_on':self.day,'requirements':'Удостоверение',**extra}
    def setUp(self):
        self._candidate_sequence=0
    def approve_request(self,row):
        from .recruitment_request_workflow import decide
        decide(self.manager,row,True);row.refresh_from_db()
        decide(self.labor_economist,row,True);row.refresh_from_db()
        return row
    def approved_request(self,**extra):
        return self.approve_request(service.save_request(self.dispatch,self.values(**extra)))
    def row(self):
        return self.approved_request()
    def candidate(self,row=None,**extra):
        row=row or self.row()
        service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        self._candidate_sequence+=1
        return service.save_candidate(self.recruiter,row.pk,{
            'full_name':f'Кандидат Новый {self._candidate_sequence}',
            'phone':f'123{self._candidate_sequence}',
            'status':'READY','ready_on':self.day,'notes':'Согласован',**extra})
    def preparation(self):
        c=self.candidate();return service.handoff(self.recruiter,c.pk,c.revision)
    def arrival_values(self,**extra):
        return {'expected_on':self.day,'camp':self.camp,'employee':self.employee,'notes':'Заезд','actual_on':self.day,**extra}
    def assertValidation(self,fn,*args,**kwargs):
        with self.assertRaises(ValidationError):fn(*args,**kwargs)

    def test_complete_flow_counts_and_no_automatic_employee_or_fact(self):
        row=self.row();self.assertEqual(service.progress(row),{'required':2,'shortlisted':0,'ready':0,'arrived':0,'label':'Новая'})
        before=Employee.objects.count();c=self.candidate(row)
        self.assertIsNotNone(c.pool_candidate_id);self.assertEqual(c.pool_candidate.stage,'READY')
        self.assertEqual(Employee.objects.count(),before);self.assertFalse(Person.objects.exists());self.assertFalse(CampStay.objects.exists())
        prep=service.handoff(self.recruiter,c.pk,c.revision)
        c.pool_candidate.refresh_from_db();self.assertEqual(c.pool_candidate.stage,'TRANSFERRED')
        self.assertEqual(service.progress(RecruitmentRequest.objects.get(pk=row.pk))['ready'],1)
        self.assertFalse(CampStay.objects.exists())
        prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values())
        self.assertFalse(CampStay.objects.exists());self.assertFalse(Person.objects.exists())
        prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        c.pool_candidate.refresh_from_db();self.assertEqual(c.pool_candidate.stage,'ARRIVED');self.assertFalse(c.pool_candidate.is_active)
        self.assertTrue(prep.actually_arrived);self.assertEqual(prep.actual_stay.person.employee_id,self.employee.pk)
        self.assertEqual(HousingEvent.objects.get().kind,'ARRIVAL');self.assertEqual(service.progress(RecruitmentRequest.objects.get(pk=row.pk))['arrived'],1)
        self.assertEqual(Employee.objects.count(),before)

    def test_zup_employee_moves_unique_candidate_from_store_to_employed(self):
        from .recruitment_employment import reconcile_company
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Иванов Иван Иванович',phone='8 999 123-45-67',
            stage='SELECTED',position=self.position,construction_object=self.obj,created_by=self.recruiter)
        employee=Employee.objects.create(company=self.company,zup_full_name='Иванов Иван Иванович',phone='+7 999 123-45-67',
            employee_number='Z-100',zup_ref='a'*32,zup_server='mssql',zup_database='zup',zup_synced_at=timezone.now(),
            zup_card={'hire_date':self.day.isoformat()})
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':1,'ambiguous':0})
        candidate.refresh_from_db()
        self.assertEqual(candidate.stage,'EMPLOYED');self.assertEqual(candidate.employed_employee,employee);self.assertFalse(candidate.is_active)
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=candidate,from_stage='SELECTED',to_stage='EMPLOYED').exists())
        self.client.force_login(self.recruiter);page=self.client.get(reverse('personnel:recruitment_list'))
        groups={row['label']:row['count'] for row in page.context['funnel_groups']}
        self.assertEqual(groups['Магазин'],0);self.assertEqual(groups['Трудоустроены'],1)
        response=self.client.post(reverse('personnel:recruitment_candidate_stage',args=[candidate.pk]),{'stage':'SCREENING'})
        self.assertEqual(response.status_code,200);candidate.refresh_from_db();self.assertEqual(candidate.stage,'SCREENING')
        employee.is_active=False;employee.zup_card={'hire_date':self.day.isoformat(),'dismissal_date':'2026-11-25'}
        employee.save(update_fields=['is_active','zup_card'])
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':0,'ambiguous':0})
        candidate.refresh_from_db();self.assertEqual(candidate.stage,'DISMISSED');self.assertFalse(candidate.is_active)
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=candidate,from_stage='SCREENING',to_stage='DISMISSED',
            note__contains='уволен 2026-11-25').exists())
        dismissed_page=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':'dismissed'})
        dismissed_groups={row['label']:row['count'] for row in dismissed_page.context['funnel_groups']}
        self.assertEqual(dismissed_groups['Уволены'],1);self.assertContains(dismissed_page,candidate.full_name)
        employee.is_active=True;employee.save(update_fields=['is_active'])
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':0,'ambiguous':0})
        candidate.refresh_from_db();self.assertEqual(candidate.stage,'EMPLOYED')

    def test_employed_candidate_automatically_uses_current_zup_position(self):
        from .recruitment_employment import reconcile_company
        application=self.candidate();candidate=application.pool_candidate
        hired_position=Position.objects.create(company=self.company,name='Автоэлектрик-диагност',code='auto-electrician')
        employee=Employee.objects.create(company=self.company,zup_full_name=candidate.full_name,phone=candidate.phone,
            employee_number='Z-POS-1',zup_ref='9'*32,zup_server='mssql',zup_database='zup',
            zup_position_name=hired_position.name,position=hired_position,zup_synced_at=timezone.now(),
            zup_card={'hire_date':self.day.isoformat()})
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':1,'ambiguous':0})
        candidate.refresh_from_db()
        self.assertEqual((candidate.stage,candidate.position_id),('EMPLOYED',hired_position.pk))
        self.assertEqual(candidate.source_data['position'],hired_position.name)
        replacement=Position.objects.create(company=self.company,name='Ведущий автоэлектрик',code='lead-auto-electrician')
        employee.position=replacement;employee.zup_position_name=replacement.name
        employee.save(update_fields=['position','zup_position_name','updated_at'])
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':0,'ambiguous':0})
        candidate.refresh_from_db();self.assertEqual(candidate.position_id,replacement.pk)
        self.assertEqual(candidate.source_data['position'],replacement.name)
        self.assertTrue(candidate.stage_events.filter(from_stage='EMPLOYED',to_stage='EMPLOYED',
            note__contains='Должность обновлена по ЗУП').exists())
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':'employed'})
        positions=[row['position'] for row in page.context['position_summary']]
        self.assertIn(replacement.name,positions);self.assertNotIn(self.position.name,positions)

    def test_zup_employment_does_not_guess_between_duplicate_candidate_cards(self):
        from .recruitment_employment import REVIEW_KEY,reconcile_company
        candidates=[]
        for suffix in ('А','Б'):
            candidates.append(TalentPoolCandidate.objects.create(company=self.company,full_name='Петров Пётр Петрович',phone='',stage='SELECTED',
                position=self.position,construction_object=self.obj,created_by=self.recruiter,notes=suffix))
        employee=Employee.objects.create(company=self.company,zup_full_name='Петров Пётр Петрович',employee_number='Z-200',
            zup_ref='b'*32,zup_server='mssql',zup_database='zup',zup_synced_at=timezone.now(),
            zup_card={'hire_date':self.day.isoformat()})
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':0,'ambiguous':1})
        self.assertFalse(TalentPoolCandidate.objects.filter(employed_employee__isnull=False).exists())
        for candidate in candidates:
            candidate.refresh_from_db();self.assertEqual(candidate.stage,'SELECTED')
            self.assertEqual(candidate.source_data[REVIEW_KEY]['employee_ids'],[employee.pk])
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':'employed'})
        groups={row['label']:row['count'] for row in page.context['funnel_groups']}
        self.assertEqual(groups['Магазин'],2);self.assertEqual(groups['Трудоустроены'],2)
        review=self.client.get(reverse('personnel:recruitment_candidate_inline',args=[candidates[0].pk]))
        self.assertContains(review,'Проверить соответствие и связать');self.assertContains(review,'Z-200')
        self.client.force_login(self.dispatch)
        forbidden=self.client.post(reverse('personnel:recruitment_candidate_employment',args=[candidates[0].pk]),{'employee':employee.pk})
        self.assertEqual(forbidden.status_code,403)
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_candidate_employment',args=[candidates[0].pk]),
            {'employee':employee.pk},follow=True)
        self.assertContains(response,'связан с сотрудником ЗУП')
        candidates[0].refresh_from_db();candidates[1].refresh_from_db()
        self.assertEqual(candidates[0].stage,'EMPLOYED');self.assertEqual(candidates[0].employed_employee,employee)
        self.assertNotIn(REVIEW_KEY,candidates[1].source_data);self.assertEqual(candidates[1].stage,'SELECTED')

    def test_zup_employment_review_offers_same_name_employees_for_manual_choice(self):
        from .recruitment_employment import REVIEW_KEY,reconcile_company
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Сидоров Семён Сергеевич',stage='SELECTED',
            position=self.position,construction_object=self.obj,created_by=self.recruiter)
        employees=[Employee.objects.create(company=self.company,zup_full_name='Сидоров Семён Сергеевич',employee_number=f'Z-30{index}',
            zup_ref=str(index)*32,zup_server='mssql',zup_database='zup',zup_synced_at=timezone.now(),
            zup_card={'hire_date':self.day.isoformat()}) for index in (1,2)]
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':0,'ambiguous':1})
        candidate.refresh_from_db();self.assertEqual(candidate.stage,'SELECTED')
        self.assertEqual(candidate.source_data[REVIEW_KEY]['employee_ids'],[row.pk for row in employees])
        self.client.force_login(self.recruiter)
        self.client.post(reverse('personnel:recruitment_candidate_employment',args=[candidate.pk]),{'employee':employees[1].pk})
        candidate.refresh_from_db();self.assertEqual(candidate.stage,'EMPLOYED');self.assertEqual(candidate.employed_employee,employees[1])
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=candidate,to_stage='EMPLOYED',note__contains='ручной проверки').exists())

    def test_preliminary_zup_card_does_not_mean_employment_until_hire_date(self):
        from .recruitment_employment import reconcile_company
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Исламов Марат Рафаилович',
            phone='89990001122',stage='SELECTED',position=self.position,construction_object=self.obj,created_by=self.recruiter)
        employee=Employee.objects.create(company=self.company,zup_full_name=candidate.full_name,phone='+7 999 000-11-22',
            employee_number='PRE-001',zup_ref='e'*32,zup_server='mssql',zup_database='zup',zup_synced_at=timezone.now(),
            zup_card={})
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':1,'ambiguous':0})
        candidate.refresh_from_db()
        self.assertEqual(candidate.stage,'SELECTED');self.assertTrue(candidate.is_active)
        self.assertEqual(candidate.employed_employee,employee);self.assertIsNone(candidate.employed_at)
        self.assertFalse(candidate.source_data['employment_match']['employment_confirmed'])
        self.assertTrue(candidate.stage_events.filter(from_stage='SELECTED',to_stage='SELECTED',
            note__contains='предварительная карточка ЗУП').exists())
        self.client.force_login(self.recruiter)
        card=self.client.get(reverse('personnel:recruitment_candidate_card',args=[candidate.pk]))
        self.assertContains(card,'Предварительная карточка ЗУП');self.assertContains(card,'Факт приёма ещё не подтверждён')
        self.assertNotContains(card,'Трудоустройство подтверждено ЗУП')
        employee.zup_card={'hire_date':self.day.isoformat()};employee.save(update_fields=['zup_card'])
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':0,'ambiguous':0})
        candidate.refresh_from_db();self.assertEqual(candidate.stage,'EMPLOYED');self.assertFalse(candidate.is_active)
        self.assertIsNotNone(candidate.employed_at);self.assertTrue(candidate.source_data['employment_match']['employment_confirmed'])

    def test_reconciliation_corrects_old_false_employed_stage_without_hire_date(self):
        from .recruitment_employment import reconcile_company
        employee=Employee.objects.create(company=self.company,zup_full_name='Ошибочно Трудоустроенный',employee_number='PRE-002',
            zup_ref='f'*32,zup_server='mssql',zup_database='zup',zup_synced_at=timezone.now(),zup_card={})
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name=employee.display_name,stage='EMPLOYED',is_active=False,
            employed_employee=employee,employed_at=timezone.now(),position=self.position,construction_object=self.obj,created_by=self.recruiter)
        TalentPoolStageEvent.objects.create(company=self.company,candidate=candidate,from_stage='READY',to_stage='EMPLOYED',
            actor=None,note='Старое ошибочное правило')
        self.assertEqual(reconcile_company(self.company,self.recruiter),{'linked':0,'ambiguous':0})
        candidate.refresh_from_db();self.assertEqual(candidate.stage,'READY');self.assertTrue(candidate.is_active)
        self.assertIsNone(candidate.employed_at)
        self.assertTrue(candidate.stage_events.filter(from_stage='EMPLOYED',to_stage='READY',
            note__contains='факт приёма не подтверждён').exists())
    def test_candidate_can_be_sent_from_vacancy_into_arrival_workflow(self):
        from apps.planning.models import WorkTask
        prep=self.preparation()
        prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),workflow=True)
        self.assertIsNotNone(prep.movement_request_id)
        self.assertEqual(prep.movement_request.status,'PENDING_APPROVAL')
        self.assertEqual(prep.movement_request.employment_kind,'NEW')
        task=WorkTask.objects.get(key=f'personnel-movement-approval:{prep.movement_request_id}',target_role='MOVEMENT_PARALLEL')
        self.client.force_login(self.manager)
        task_page=self.client.get(reverse('planning:task_detail',args=[task.pk]))
        self.assertEqual(task_page.status_code,200)
        self.assertContains(task_page,'Сотрудники в заявке')
        self.assertContains(task_page,prep.movement_request.person.display_name)
        self.assertContains(task_page,'Согласовать выбранных')
        self.client.post(reverse('planning:task_detail',args=[task.pk]),{
            'action':'movement_approve_selected','selected':[prep.movement_request_id]})
        prep.movement_request.refresh_from_db()
        self.assertEqual(prep.movement_request.approval_route['MANAGER']['status'],'APPROVED')
        self.assertFalse(CampStay.objects.exists())
    def test_rejected_arrival_returns_candidate_to_recommendations(self):
        from .departure_workflow import decide
        prep=self.preparation();prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),workflow=True)
        manager=User.objects.create_user(username='reject-recruitment-manager',company=self.company,role=Role.objects.get(code='MANAGER'))
        decide(manager,prep.movement_request,False,'Перенести заезд')
        prep.refresh_from_db();self.assertIsNotNone(prep.movement_request_id)
        site_chief=User.objects.create_user(username='reject-recruitment-site-chief',company=self.company,role=Role.objects.get(code='SITE_CHIEF'))
        decide(site_chief,prep.movement_request,False,'Начальник участка тоже не согласовал')
        prep.refresh_from_db();prep.candidate.refresh_from_db()
        self.assertIsNone(prep.movement_request_id);self.assertEqual(prep.candidate.status,'READY')
        self.client.force_login(self.dispatch)
        self.assertContains(self.client.get(reverse('personnel:new_employee_arrivals')),prep.candidate.full_name)
    def test_manual_duplicate_is_blocked_across_active_requests(self):
        first=self.candidate();second_request=self.row();service.assign_request(self.hr_head,second_request.pk,self.recruiter,second_request.revision)
        with self.assertRaisesMessage(ValidationError,'уже участвует'):
            service.save_candidate(self.recruiter,second_request.pk,{'pool_candidate':None,'full_name':first.full_name,
                'phone':first.phone,'status':'READY','ready_on':self.day,'notes':'','documents':[]},revision=0,files=[])
    def test_whole_bulk_draft_can_be_cancelled_and_releases_candidates(self):
        row=self.approved_request(quantity=1);candidate=self.candidate(row)
        batch,preparations=service.bulk_prepare_arrivals(self.dispatch,[candidate.pk])
        self.assertTrue(preparations[0].movement_request_id)
        service.cancel_bulk_arrival_draft(self.dispatch,batch,'Изменился план')
        preparations[0].refresh_from_db();candidate.refresh_from_db()
        self.assertIsNone(preparations[0].movement_request_id);self.assertEqual(candidate.status,'READY')
    def test_dispatcher_can_create_one_arrival_batch_from_selected_candidates(self):
        from apps.planning.models import WorkTask
        row=self.row();service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        candidates=[]
        for number in (1,2):
            candidates.append(service.save_candidate(self.recruiter,row.pk,{
                'pool_candidate':None,'full_name':f'Новый кандидат {number}','phone':f'8999000000{number}',
                'status':'READY','ready_on':self.day,'notes':'','documents':[]},revision=0,files=[]))
        self.client.force_login(self.dispatch)
        page=self.client.get(reverse('personnel:new_employee_arrivals'))
        self.assertContains(page,'Оформить выбранных одной заявкой')
        self.assertContains(page,'movement-floating-actions',count=1)
        response=self.client.post(reverse('personnel:recruitment_arrival_bulk'),{
            'selected':[candidate.pk for candidate in candidates]})
        preparations=list(ArrivalPreparation.objects.filter(candidate__in=candidates).select_related('movement_request'))
        self.assertEqual(len(preparations),2)
        batches={prep.movement_request.approval_batch for prep in preparations}
        self.assertEqual(len(batches),1);self.assertNotIn(None,batches)
        batch=batches.pop()
        self.assertRedirects(response,reverse('personnel:recruitment_arrival_bulk_edit',args=[batch]),fetch_redirect_response=False)
        self.assertEqual(WorkTask.objects.filter(key=f'personnel-movement-batch:{batch}').count(),0)
        draft=self.client.get(reverse('personnel:recruitment_arrival_bulk_edit',args=[batch]))
        self.assertContains(draft,'Общие данные для всех сотрудников');self.assertContains(draft,'Сохранить черновик')
        mine=self.client.get(reverse('personnel:my_movement_requests'))
        self.assertContains(mine,'Черновик');self.assertContains(mine,'Продолжить заполнение')
        payload={'action':'submit','construction_object':self.obj.pk,'camp':self.camp.pk}
        for prep in preparations:
            request_id=prep.movement_request_id
            payload.update({f'row-{request_id}-planning_position_name':'Монтажник',f'row-{request_id}-position_name':'Монтажник',
                f'row-{request_id}-base_city':'Уфа',f'row-{request_id}-phone':prep.candidate.phone,
                f'row-{request_id}-movement_date':self.day.isoformat(),f'row-{request_id}-planned_hub_departure_date':self.day.isoformat(),
                f'row-{request_id}-note':''})
        submitted=self.client.post(reverse('personnel:recruitment_arrival_bulk_edit',args=[batch]),payload)
        self.assertRedirects(submitted,reverse('personnel:my_movement_requests'),fetch_redirect_response=False)
        self.assertEqual(WorkTask.objects.filter(key=f'personnel-movement-batch:{batch}').count(),1)
        for prep in preparations:
            prep.movement_request.refresh_from_db();self.assertEqual(prep.movement_request.status,'PENDING_APPROVAL')
            self.assertEqual(prep.movement_request.to_camp,self.camp);self.assertEqual(prep.movement_request.construction_object,self.obj)
        self.assertFalse(RecruitmentCandidate.objects.filter(pk__in=[candidate.pk for candidate in candidates],arrival__movement_request__isnull=True).exists())

    def test_new_employee_arrivals_filter_by_project_camp_employee_and_position(self):
        first=self.candidate();first.pool_candidate.camp=self.camp;first.pool_candidate.save(update_fields=['camp','updated_at'])
        other_project=Project.objects.create(company=self.company,name='Другой проект')
        other_object=ConstructionObject.objects.create(company=self.company,project=other_project,name='Другой объект')
        other_position=Position.objects.create(company=self.company,name='Сварщик',code='welder')
        other_camp=Camp.objects.create(company=self.company,name='Местонахождение другого проекта')
        CampObjectLink.objects.create(company=self.company,camp=other_camp,construction_object=other_object)
        other_request=self.approved_request(construction_object=other_object,camp=other_camp,
            position_ref=other_position,position=other_position.name)
        second=self.candidate(other_request);second.pool_candidate.camp=other_camp;second.pool_candidate.save(update_fields=['camp','updated_at'])
        self.client.force_login(self.dispatch)
        response=self.client.get(reverse('personnel:new_employee_arrivals'),{
            'project':self.obj.pk,'camp':[self.camp.pk],'q':first.full_name.split()[0],'position':self.position.pk})
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'Фильтры новых сотрудников')
        self.assertContains(response,first.full_name)
        self.assertNotContains(response,second.full_name)
        self.assertEqual(response.context['new_employee_recommendation_count'],1)
        self.assertEqual(response.context['dispatcher_filter_camp_ids'],[self.camp.pk])

    @patch('apps.personnel.movement_recommendations.build')
    def test_new_employee_tab_keeps_arrival_and_departure_navigation_counts(self,build):
        build.return_value={'ARRIVAL':[object(),object()],'DEPARTURE':[object()]}
        self.client.force_login(self.dispatch)
        response=self.client.get(reverse('personnel:new_employee_arrivals'))
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.context['arrival_recommendation_count'],2)
        self.assertEqual(response.context['departure_recommendation_count'],1)
        self.assertNotContains(response,'recruitment-section-tabs',html=False)
        self.assertContains(response,'Состав, привязки и графики')
        self.assertContains(response,'Мои заявки')
    def test_new_candidate_with_ready_date_can_be_opened_for_arrival_by_dispatcher(self):
        row=self.row();service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        candidate=service.save_candidate(self.recruiter,row.pk,{
            'pool_candidate':None,'full_name':'Новый кандидат','phone':'89990000000','status':'NEW',
            'ready_on':self.day,'notes':'','documents':[]},revision=0,files=[])
        self.client.force_login(self.dispatch)
        # Admin/dispatcher with recruitment access gets a direct, visible route into preparation.
        self.dispatch.role=Role.objects.get(code='ADMIN');self.dispatch.save(update_fields=['role'])
        page=self.client.get(reverse('personnel:recruitment_detail',args=[row.pk]))
        self.assertContains(page,'Как оформить заезд');self.assertContains(page,'Оформить заезд')
        dispatcher=self.client.get(reverse('personnel:housing'))
        self.assertContains(dispatcher,'Монтажник');self.assertContains(dispatcher,'Подбор по должности')
        self.assertContains(dispatcher,'Новый кандидат');self.assertContains(dispatcher,'Оформить заезд')
        self.assertContains(dispatcher,'Новые сотрудники');self.assertNotContains(dispatcher,'Рекомендации: заезд новых сотрудников')
        recommendations=self.client.get(reverse('personnel:new_employee_arrivals'))
        self.assertContains(recommendations,'Заезд новых сотрудников');self.assertContains(recommendations,'Новый кандидат')
        self.assertContains(recommendations,'Можно оформлять');self.assertContains(recommendations,'Оформить отдельно')
        response=self.client.post(reverse('personnel:recruitment_handoff',args=[candidate.pk]),{'revision':candidate.revision})
        prep=ArrivalPreparation.objects.get(candidate=candidate)
        self.assertRedirects(response,reverse('personnel:recruitment_arrival',args=[prep.pk]),fetch_redirect_response=False)
        arrival=self.client.get(reverse('personnel:recruitment_arrival',args=[prep.pk]))
        self.assertContains(arrival,'ФИО кандидата');self.assertContains(arrival,'value="Новый кандидат"')
        self.assertContains(arrival,'Проект');self.assertContains(arrival,f'value="{self.obj.name}"')
        self.assertNotContains(arrival,f'value="{self.project.name}"')
        self.assertContains(arrival,f'<option value="{self.camp.pk}" selected>')
        candidate.refresh_from_db();self.assertEqual(candidate.status,'TRANSFERRED')
    def test_arrival_preparations_cannot_exceed_requested_quantity(self):
        row=self.approved_request(quantity=1);first=self.candidate(row);service.handoff(self.recruiter,first.pk,first.revision)
        second=RecruitmentCandidate.objects.create(company=self.company,request=row,full_name='Резервный кандидат',
            status='READY',ready_on=self.day,created_by=self.recruiter)
        with self.assertRaisesMessage(ValidationError,'уже оформлено требуемое количество'):
            service.handoff(self.dispatch,second.pk,second.revision)
    def test_request_closes_when_required_employee_arrives(self):
        from .departure_workflow import arrive_camp
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        from .recruitment_forms import CandidateForm
        row=self.approved_request(quantity=1);candidate=self.candidate(row)
        pool=candidate.pool_candidate
        prep=service.handoff(self.recruiter,candidate.pk,candidate.revision)
        prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),workflow=True)
        movement=prep.movement_request;movement.status='EN_ROUTE';movement.hub_departed_on=self.day
        movement.save(update_fields=['status','hub_departed_on','updated_at'])
        admin=User.objects.create_user(username='arrival-completion-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        arrive_camp(admin,movement,self.day+timedelta(days=1));row.refresh_from_db()
        self.assertIsNotNone(row.completed_at)
        pool.refresh_from_db();self.assertFalse(pool.is_active)
        other_position=Position.objects.create(company=self.company,name='Другая должность',code='drugaya')
        another=self.approved_request(position_ref=other_position)
        self.assertNotIn(pool,CandidateForm(company=self.company,request_row=another).fields['pool_candidate'].queryset)
        self.client.force_login(self.dispatch)
        active=self.client.get(reverse('personnel:recruitment_requests'))
        self.assertNotContains(active,f'№{row.pk} · {row.construction_object}')
        completed=self.client.get(reverse('personnel:recruitment_requests'),{'state':'completed'})
        self.assertContains(completed,f'№{row.pk} ·');self.assertContains(completed,'Закрыта автоматически')
        with self.assertRaisesMessage(ValidationError,'Заявка выполнена'):
            service.handoff(self.dispatch,RecruitmentCandidate.objects.create(company=self.company,request=row,
                full_name='Резерв',status='READY',ready_on=self.day,created_by=self.recruiter).pk,0)
    def test_new_candidate_can_start_arrival_without_existing_employee_card(self):
        prep=self.preparation();values=self.arrival_values(employee=None)
        prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,values,workflow=True)
        self.assertIsNone(prep.employee_id);self.assertIsNone(prep.movement_request.person.employee_id)
        self.assertEqual(prep.movement_request.employment_kind,'NEW');self.assertEqual(prep.movement_request.phone,prep.candidate.phone)
    def test_common_pool_candidate_can_be_selected_for_vacancy(self):
        from .models import TalentPoolCandidate
        from .recruitment_forms import CandidateForm
        row=self.row();service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        pool=TalentPoolCandidate.objects.create(company=self.company,full_name='Человек из пула',phone='555',created_by=self.recruiter,
            source_data={'position':'Монтажник','construction_site':'КТП'})
        form=CandidateForm({'pool_candidate':pool.pk,'full_name':'','phone':'','status':'READY','ready_on':self.day,'notes':'','revision':0},company=self.company,request_row=row)
        self.assertEqual(form.initial['request_position'],row.position)
        self.assertEqual(form.fields['pool_candidate'].label_from_instance(pool),'Человек из пула — Монтажник · Новый · КТП')
        self.assertEqual(form.pool_candidate_data[str(pool.pk)],{'full_name':'Человек из пула','phone':'555','notes':''})
        self.assertTrue(form.is_valid(),form.errors)
        candidate=service.save_candidate(self.recruiter,row.pk,form.cleaned_data)
        self.assertEqual(candidate.pool_candidate,pool);self.assertEqual(candidate.full_name,pool.full_name)
        self.assertTrue(pool.vacancy_candidates.filter(request=row).exists())
        another=self.row();service.assign_request(self.hr_head,another.pk,self.recruiter,another.revision)
        second_form=CandidateForm(company=self.company,request_row=another)
        self.assertNotIn(pool,second_form.fields['pool_candidate'].queryset)
        with self.assertRaisesMessage(ValidationError,'уже участвует в другой действующей заявке'):
            service.save_candidate(self.recruiter,another.pk,{'pool_candidate':pool,'full_name':pool.full_name,
                'phone':pool.phone,'status':'READY','ready_on':self.day,'notes':''})
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_candidate_create',args=[row.pk]))
        self.assertNotContains(page,f'<option value="{pool.pk}">')

    def test_security_approved_candidate_is_in_store_and_available_for_vacancy(self):
        from .models import TalentPoolCandidate
        from .recruitment_forms import CandidateForm
        pool=TalentPoolCandidate.objects.create(company=self.company,full_name='Согласованный СЭБ кандидат',
            stage='MEDICAL_DOCUMENTS',manager_approved=True,manager_approved_on=date(2026,11,20),
            security_approved=True,security_approved_on=date(2026,11,21),position=self.position,
            construction_object=self.obj,created_by=self.recruiter)
        vacancy=self.row();service.assign_request(self.hr_head,vacancy.pk,self.recruiter,vacancy.revision)
        self.assertIn(pool,CandidateForm(company=self.company,request_row=vacancy).fields['pool_candidate'].queryset)
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_list'))
        groups={row['label']:row['count'] for row in page.context['funnel_groups']}
        self.assertEqual(groups['На рассмотрении'],0);self.assertEqual(groups['Магазин'],1)
        store=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':'selected'})
        self.assertContains(store,pool.full_name)
        review=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':'review'})
        self.assertNotContains(review,pool.full_name)
    def test_handoff_and_confirmation_are_idempotent(self):
        prep=self.preparation();c=prep.candidate
        self.assertEqual(service.handoff(self.recruiter,c.pk,0).pk,prep.pk)
        saved=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        again=service.prepare_arrival(self.dispatch,prep.pk,0,self.arrival_values(),confirm=True)
        self.assertEqual(saved.actual_stay_id,again.actual_stay_id);self.assertEqual(CampStay.objects.count(),1);self.assertEqual(HousingEvent.objects.count(),1)
    def test_cancelled_actual_stay_is_removed_from_arrived_and_can_be_corrected(self):
        prep=self.preparation();prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        CampStay.objects.filter(pk=prep.actual_stay_id).update(cancelled_at=timezone.now())
        self.assertEqual(service.progress(RecruitmentRequest.objects.get(pk=prep.candidate.request_id))['arrived'],0)
        prep.refresh_from_db();prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        self.assertTrue(prep.actually_arrived);self.assertEqual(CampStay.objects.filter(cancelled_at__isnull=True).count(),1)
    def test_cannot_arrive_without_explicit_employment_and_camp(self):
        prep=self.preparation()
        for fields in ({'employee':None},{'camp':None},{'actual_on':None}):
            self.assertValidation(service.prepare_arrival,self.dispatch,prep.pk,prep.revision,self.arrival_values(**fields),confirm=True)
        self.assertFalse(CampStay.objects.exists());self.assertFalse(Person.objects.exists())
    def test_inactive_employee_and_foreign_or_unlinked_camps_rejected(self):
        prep=self.preparation()
        for fields in ({'employee':self.foreign_employee},{'camp':self.foreign_camp},{'camp':self.unlinked}):
            self.assertValidation(service.prepare_arrival,self.dispatch,prep.pk,prep.revision,self.arrival_values(**fields),confirm=True)
        self.employee.is_active=False;self.employee.save()
        self.assertValidation(service.prepare_arrival,self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        self.assertFalse(CampStay.objects.exists())
    def test_edit_window_enforced_without_partial_changes(self):
        prep=self.preparation()
        with patch('apps.personnel.housing.require_fact_day',side_effect=ValidationError('День закрыт')):
            self.assertValidation(service.prepare_arrival,self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        self.assertFalse(Person.objects.exists());self.assertFalse(CampStay.objects.exists());prep.refresh_from_db();self.assertEqual(prep.status,'EXPECTED')
    def test_optimistic_revisions_reject_stale_request_candidate_and_arrival(self):
        row=self.row();service.save_request(self.dispatch,self.values(quantity=3),row.pk,row.revision)
        self.assertValidation(service.save_request,self.dispatch,self.values(quantity=4),row.pk,row.revision)
        c=self.candidate();values={'full_name':c.full_name,'phone':'','status':'READY','ready_on':self.day,'notes':''}
        service.save_candidate(self.recruiter,c.request_id,values,c.pk,c.revision)
        self.assertValidation(service.save_candidate,self.recruiter,c.request_id,values,c.pk,c.revision)
        c.refresh_from_db();prep=service.handoff(self.recruiter,c.pk,c.revision)
        service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values())
        self.assertValidation(service.prepare_arrival,self.dispatch,prep.pk,prep.revision,self.arrival_values())
    def test_duplicate_candidate_cannot_be_added_to_same_request(self):
        row=self.row();first=self.candidate(row)
        with self.assertRaisesMessage(ValidationError,'уже добавлен в эту заявку'):
            service.save_candidate(self.recruiter,row.pk,{'pool_candidate':None,'full_name':f'  {first.full_name.lower()}  ',
                'phone':first.phone,'status':'READY','ready_on':self.day,'notes':''})
        self.assertEqual(row.candidates.count(),1);self.assertEqual(row.candidates.get(),first)
    def test_only_assigned_recruiter_can_work_request(self):
        row=self.row();service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        row.refresh_from_db()
        self.assertValidation(service.save_candidate,self.recruiter2,row.pk,{'full_name':'Чужой','phone':'','status':'NEW','ready_on':None,'notes':''})
        self.assertFalse(RecruitmentCandidate.objects.exists())
    def test_hr_head_assigns_and_reassigns_responsible_recruiter(self):
        from .models import RecruitmentEvent
        row=self.row();url=reverse('personnel:recruitment_detail',args=[row.pk])
        self.client.force_login(self.recruiter)
        page=self.client.get(url)
        self.assertNotContains(page,'Взять в работу');self.assertNotContains(page,'name="recruiter"',html=False)
        self.assertEqual(self.client.post(url,{'action':'assign','revision':row.revision,'recruiter':self.recruiter.pk}).status_code,403)
        self.client.force_login(self.hr_head)
        page=self.client.get(url)
        self.assertContains(page,'Ответственный рекрутер');self.assertContains(page,'name="recruiter"',html=False)
        response=self.client.post(url,{'action':'assign','revision':row.revision,'recruiter':self.recruiter.pk})
        self.assertRedirects(response,url);row.refresh_from_db();self.assertEqual(row.assigned_to,self.recruiter)
        self.assertTrue(RecruitmentEvent.objects.filter(request=row,description__contains='Назначен ответственный рекрутер').exists())
        candidate_create_url=reverse('personnel:recruitment_candidate_create',args=[row.pk])
        self.client.force_login(self.recruiter);self.assertContains(self.client.get(url),candidate_create_url)
        self.client.force_login(self.hr_head)
        self.client.post(url,{'action':'assign','revision':row.revision,'recruiter':self.recruiter2.pk})
        row.refresh_from_db();self.assertEqual(row.assigned_to,self.recruiter2)
        self.assertTrue(RecruitmentEvent.objects.filter(request=row,description__contains='Ответственный рекрутер изменён').exists())
        self.client.force_login(self.recruiter);self.assertNotContains(self.client.get(url),candidate_create_url)
    def test_role_separation_in_services(self):
        with self.assertRaises(PermissionDenied):service.save_request(self.recruiter,self.values())
        row=self.row()
        with self.assertRaises(PermissionDenied):service.assign_request(self.dispatch,row.pk,self.recruiter,row.revision)
        prep=self.preparation()
        with self.assertRaises(PermissionDenied):service.prepare_arrival(self.recruiter,prep.pk,prep.revision,self.arrival_values(),confirm=True)
    def test_readiness_required_and_handed_candidate_immutable(self):
        c=self.candidate(status='SCREENING',ready_on=None)
        self.assertValidation(service.handoff,self.recruiter,c.pk,c.revision)
        c2=self.candidate();service.handoff(self.recruiter,c2.pk,c2.revision)
        self.assertValidation(service.save_candidate,self.recruiter,c2.request_id,{'full_name':'Подмена','phone':'','status':'READY','ready_on':self.day,'notes':''},c2.pk,c2.revision)
    def test_request_cancel_keeps_actual_arrivals_and_cancels_expected(self):
        prep=self.preparation();row=prep.candidate.request
        service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        c=service.save_candidate(self.recruiter,row.pk,{'full_name':'Второй','phone':'','status':'READY','ready_on':self.day,'notes':''})
        waiting=service.handoff(self.recruiter,c.pk,c.revision);row.refresh_from_db()
        service.cancel_request(self.dispatch,row.pk,row.revision,'Потребность закрыта')
        waiting.refresh_from_db();self.assertEqual(waiting.status,'CANCELLED');self.assertEqual(CampStay.objects.filter(cancelled_at__isnull=True).count(),1)
        row.refresh_from_db();self.assertEqual(service.progress(row)['arrived'],1)
        self.assertValidation(service.save_candidate,self.recruiter,row.pk,{'full_name':'Лишний','phone':'','status':'NEW','ready_on':None,'notes':''})

    def test_request_closes_when_required_candidates_are_found_and_reopens_after_rejection(self):
        row=self.row();service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        first=service.save_candidate(self.recruiter,row.pk,{'full_name':'Первый найденный','phone':'1',
            'status':'SCREENING','ready_on':None,'notes':''})
        row.refresh_from_db();self.assertIsNone(row.closed_at)
        second=service.save_candidate(self.recruiter,row.pk,{'full_name':'Второй найденный','phone':'2',
            'status':'SCREENING','ready_on':None,'notes':''})
        row.refresh_from_db();self.assertIsNotNone(row.closed_at);self.assertEqual(row.close_kind,'AUTO')
        self.assertEqual(row.closed_by,self.recruiter);self.assertIn('2 из 2',row.close_reason)
        self.assertEqual(service.progress(row)['label'],'Закрыта автоматически')
        self.client.force_login(self.recruiter)
        self.assertNotContains(self.client.get(reverse('personnel:recruitment_requests')),f'№{row.pk} ·')
        closed_page=self.client.get(reverse('personnel:recruitment_requests'),{'state':'completed'})
        self.assertContains(closed_page,f'№{row.pk} ·');self.assertContains(closed_page,'Закрыта автоматически')
        self.assertValidation(service.save_candidate,self.recruiter,row.pk,{'full_name':'Третий','phone':'3',
            'status':'NEW','ready_on':None,'notes':''})
        service.save_candidate(self.recruiter,row.pk,{'pool_candidate':second.pool_candidate,'full_name':second.full_name,
            'phone':second.phone,'status':'REJECTED','ready_on':None,'notes':'Отказ'},second.pk,second.revision)
        row.refresh_from_db();self.assertIsNone(row.closed_at);self.assertEqual(row.close_kind,'')
        self.assertEqual(service.progress(row)['label'],'В работе')
        self.assertTrue(row.events.filter(description__contains='Автоматическое закрытие снято').exists())

    def test_completed_closed_card_combines_both_request_results_without_duplicates(self):
        now=timezone.now()
        completed=self.row()
        RecruitmentRequest.objects.filter(pk=completed.pk).update(completed_at=now)
        closed=self.row()
        RecruitmentRequest.objects.filter(pk=closed.pk).update(
            closed_at=now,close_kind='FORCED',close_reason='Потребность закрыта')
        completed_and_closed=self.row()
        RecruitmentRequest.objects.filter(pk=completed_and_closed.pk).update(
            completed_at=now,closed_at=now,close_kind='AUTO',close_reason='Все сотрудники найдены')
        cancelled=self.row()
        RecruitmentRequest.objects.filter(pk=cancelled.pk).update(
            cancelled_at=now,closed_at=now,close_kind='FORCED',close_reason='Заявка отменена')

        self.client.force_login(self.recruiter)
        response=self.client.get(reverse('personnel:recruitment_requests'),{'state':'completed'})

        self.assertEqual(response.context['request_stats']['completed'],3)
        self.assertEqual(response.context['page'].paginator.count,3)
        self.assertContains(response,'Выполненные / закрытые')
        for row in (completed,closed,completed_and_closed):
            self.assertContains(response,f'№{row.pk} ·')
        self.assertNotContains(response,f'№{cancelled.pk} ·')

    def test_dispatcher_or_any_recruiter_can_force_close_with_required_reason(self):
        row=self.row()
        self.assertValidation(service.close_request,self.recruiter2,row.pk,row.revision,'  ')
        closed=service.close_request(self.recruiter2,row.pk,row.revision,'Потребность снята заказчиком')
        self.assertEqual(closed.close_kind,'FORCED');self.assertEqual(closed.closed_by,self.recruiter2)
        self.assertEqual(closed.close_reason,'Потребность снята заказчиком')
        self.assertValidation(service.save_candidate,self.recruiter,row.pk,{'full_name':'Лишний','phone':'',
            'status':'NEW','ready_on':None,'notes':''})
        second=self.row();service.close_request(self.dispatch,second.pk,second.revision,'Закрыто диспетчером')
        second.refresh_from_db();self.assertEqual(second.closed_by,self.dispatch)
        self.client.force_login(self.recruiter)
        third=self.row();url=reverse('personnel:recruitment_detail',args=[third.pk])
        detail=self.client.get(url);self.assertContains(detail,'Закрыть заявку принудительно')
        response=self.client.post(url,{'action':'close','revision':third.revision,'reason':'Закрыто рекрутером'})
        self.assertRedirects(response,url,fetch_redirect_response=False)
        third.refresh_from_db();self.assertEqual(third.close_kind,'FORCED');self.assertEqual(third.closed_by,self.recruiter)
        detail=self.client.get(url);self.assertContains(detail,'Закрыто рекрутером')
        self.assertNotContains(detail,reverse('personnel:recruitment_candidate_create',args=[third.pk]))
    def test_cancel_preparation_and_rejected_candidates_not_ready(self):
        prep=self.preparation();service.cancel_preparation(self.dispatch,prep.pk,prep.revision,'Отказался')
        row=RecruitmentRequest.objects.get(pk=prep.candidate.request_id)
        self.assertEqual(service.progress(row)['ready'],0);self.assertEqual(service.progress(row)['arrived'],0)
        self.assertValidation(service.prepare_arrival,self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
    def test_same_employee_cannot_be_in_two_expected_arrivals(self):
        a=self.preparation();b=self.preparation()
        service.prepare_arrival(self.dispatch,a.pk,a.revision,self.arrival_values())
        self.assertValidation(service.prepare_arrival,self.dispatch,b.pk,b.revision,self.arrival_values())
    def test_macro_object_supports_child_camps(self):
        parent=ConstructionObject.objects.create(company=self.company,project=self.project,name='Общий объект')
        self.obj.parent=parent;self.obj.save()
        self.assertIn(self.camp,service.allowed_camps(self.company,parent));self.assertNotIn(self.foreign_camp,service.allowed_camps(self.company,parent))
    def test_cannot_change_destination_after_handoff(self):
        prep=self.preparation();row=prep.candidate.request
        other=ConstructionObject.objects.create(company=self.company,project=self.project,name='Другой')
        row.refresh_from_db();self.assertValidation(service.save_request,self.dispatch,self.values(construction_object=other),row.pk,row.revision)
    def test_foreign_request_rejected_at_service_and_model_boundary(self):
        foreign_obj=ConstructionObject.objects.create(company=self.other,project=Project.objects.create(company=self.other,name='Чужой'),name='Чужой')
        self.assertValidation(service.save_request,self.dispatch,self.values(construction_object=foreign_obj))
        row=self.row()
        with self.assertRaises(RecruitmentRequest.DoesNotExist):service.assign_request(self.foreign_hr_head,row.pk,self.foreign,row.revision)
    def test_private_documents_download_scope_and_upload_validation(self):
        row=self.row();service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        values={'full_name':'С резюме','phone':'','status':'NEW','ready_on':None,'notes':''}
        with TemporaryDirectory() as root,override_settings(ACTUATION_FILES_ROOT=root):
            c=service.save_candidate(self.recruiter,row.pk,values,files=[SimpleUploadedFile('resume.pdf',b'%PDF-private'),SimpleUploadedFile('info.txt',b'info')])
            self.assertEqual(c.documents.count(),2);doc=c.documents.first()
            self.assertTrue(Path(doc.file.path).is_relative_to(Path(root)/'recruitment'))
            self.client.force_login(self.dispatch);response=self.client.get(reverse('personnel:recruitment_document',args=[doc.pk]))
            self.assertEqual(b''.join(response.streaming_content),b'%PDF-private');self.assertIn('attachment',response['Content-Disposition']);self.assertEqual(response['Cache-Control'],'private, no-store')
            self.client.force_login(self.foreign);self.assertEqual(self.client.get(reverse('personnel:recruitment_document',args=[doc.pk])).status_code,404)
            self.assertValidation(service.save_candidate,self.recruiter,row.pk,values,files=[SimpleUploadedFile('run.exe',b'x')])
            self.assertEqual(RecruitmentCandidate.objects.count(),1)

    def test_pool_card_paperclips_upload_group_and_protect_documents(self):
        from .models import TalentPoolDocument
        pool=self.candidate(status='MANAGER_APPROVAL',ready_on=None).pool_candidate
        self.client.force_login(self.recruiter);url=reverse('personnel:recruitment_candidate_inline',args=[pool.pk])
        payload={'full_name':pool.full_name,'stage':'MANAGER_APPROVAL','stage_reason':'','position':self.position.pk,
            'construction_object':self.obj.pk,'camp':'','phone':pool.phone,'birth_date':'','passport':'',
            'base_city':'','new_base_city':'','ready_for_arrival_on':'','manager_approved':'on',
            'manager_approved_on':'2026-11-20','security_approved':'on','security_approved_on':'2026-11-21',
            'medical_exam_on':'','skzi_until':'','pass_documents_sent_on':'','pass_ready_on':'',
            'responsible_hr':'','notes':'','base_documents':SimpleUploadedFile('passport.pdf',b'%PDF-base'),
            'manager_documents':SimpleUploadedFile('customer.jpg',b'jpg-manager'),
            'security_documents':SimpleUploadedFile('seb.png',b'png-security')}
        with TemporaryDirectory() as root,override_settings(ACTUATION_FILES_ROOT=root):
            response=self.client.post(url,payload)
            self.assertEqual(response.status_code,200,response.content.decode())
            self.assertContains(response,'📎');self.assertContains(response,'passport.pdf')
            documents=list(TalentPoolDocument.objects.filter(candidate=pool).order_by('kind'))
            self.assertEqual([(doc.kind,doc.original_name) for doc in documents],
                [('BASE','passport.pdf'),('MANAGER','customer.jpg'),('SECURITY','seb.png')])
            self.assertTrue(all(Path(doc.file.path).is_relative_to(Path(root)/'recruitment') for doc in documents))
            card=self.client.get(reverse('personnel:recruitment_candidate_card',args=[pool.pk]))
            for name in ('passport.pdf','customer.jpg','seb.png'):self.assertContains(card,name)
            edit=self.client.get(reverse('personnel:recruitment_pool_edit',args=[pool.pk]))
            self.assertContains(edit,'class="candidate-attachment-button"',count=3)
            for name in ('passport.pdf','customer.jpg','seb.png'):self.assertContains(edit,name)
            download=reverse('personnel:recruitment_pool_document',args=[documents[0].pk])
            file_response=self.client.get(download)
            self.assertEqual(b''.join(file_response.streaming_content),b'%PDF-base')
            self.assertEqual(file_response['Cache-Control'],'private, no-store')
            self.client.force_login(self.foreign);self.assertEqual(self.client.get(download).status_code,404)
            self.client.force_login(self.recruiter)
            invalid=dict(payload);invalid['base_documents']=SimpleUploadedFile('virus.exe',b'x')
            invalid.pop('manager_documents');invalid.pop('security_documents')
            rejected=self.client.post(url,invalid)
            self.assertEqual(rejected.status_code,422);self.assertEqual(TalentPoolDocument.objects.filter(candidate=pool).count(),3)
    def test_upload_failure_cleans_files_and_rolls_back_candidate(self):
        row=self.row();service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        with TemporaryDirectory() as root,override_settings(ACTUATION_FILES_ROOT=root):
            with patch.object(CandidateDocument,'save',side_effect=ValidationError('Отказ')):
                self.assertValidation(service.save_candidate,self.recruiter,row.pk,{'full_name':'X','phone':'','status':'NEW','ready_on':None,'notes':''},files=[SimpleUploadedFile('a.pdf',b'x')])
            self.assertFalse(RecruitmentCandidate.objects.exists());self.assertFalse([p for p in Path(root).rglob('*') if p.is_file()])
    def test_three_actual_sections_and_request_prefill(self):
        self.client.force_login(self.dispatch)
        for route,title in [('housing','Диспетчерская'),('movements','Новая заявка'),('recruitment_list','Банк сотрудников')]:
            page=self.client.get(reverse('personnel:'+route));self.assertNotContains(page,'data-personnel-sections');self.assertContains(page,title)
        page=self.client.get(reverse('personnel:housing'));self.assertNotContains(page,'data-movement-form')
        page=self.client.get(reverse('personnel:movements'));self.assertContains(page,'data-movement-form');self.assertNotContains(page,'data-roster-grid')
        welder=Position.objects.create(company=self.company,name='Сварщик',code='svarshchik')
        page=self.client.get(reverse('personnel:recruitment_create'),{'position':'Сварщик','construction_object':self.obj.pk})
        self.assertEqual(page.context['form'].initial['position_ref'],welder.pk);self.assertEqual(int(page.context['form'].initial['construction_object']),self.obj.pk)
        self.assertContains(page,'<select name="position_ref"',html=False)
        self.assertContains(page,'name="camp"',html=False);self.assertContains(page,'name="author"',html=False)
        self.assertContains(page,self.dispatch.username);self.assertContains(page,'Автор заявки определяется автоматически')
    def test_recruiter_landing_menu_and_direct_route_restrictions(self):
        self.client.force_login(self.recruiter)
        self.assertRedirects(self.client.get(reverse('dashboard:index')),reverse('personnel:recruitment_list'))
        page=self.client.get(reverse('personnel:recruitment_list'));self.assertContains(page,'Банк сотрудников');self.assertNotContains(page,'data-paths="/personnel/" hidden')
        self.assertEqual(self.client.get(reverse('personnel:recruitment_requests')).status_code,200)
        sidebar=page.content.decode().split('<aside class="sidebar"',1)[1].split('</aside>',1)[0]
        for text in ('Справочники','Внесение факта','Обзор','Мои задания'):self.assertNotIn(text,sidebar)
        for route in ['personnel:housing','personnel:movements','resources:employee_list','production:fact_day_workspace','accounts:user_list','planning:workspace_list','personnel:recruitment_create']:
            self.assertEqual(self.client.get(reverse(route)).status_code,403,route)
        self.assertEqual(self.client.get(reverse('instructions:index')).status_code,200)
    def test_recruitment_requester_only_works_with_requests(self):
        self.client.force_login(self.recruitment_requester)
        self.assertRedirects(self.client.get(reverse('dashboard:index')),reverse('personnel:recruitment_requests'))
        page=self.client.get(reverse('personnel:recruitment_requests'))
        self.assertEqual(page.status_code,200)
        self.assertContains(page,'Заявки на подбор персонала')
        self.assertContains(page,'Создать заявку')
        self.assertNotContains(page,'Воронка кандидатов')
        self.assertNotContains(page,'Все кандидаты')
        self.assertNotContains(page,'Рекрутеры')
        self.assertNotContains(page,'Справочник рекрутеров')
        self.assertContains(page,reverse('personnel:recruitment_requests'))
        self.assertNotContains(page,'Банк сотрудников')
        self.assertEqual(self.client.get(reverse('personnel:recruitment_create')).status_code,200)
        created=self.client.post(reverse('personnel:recruitment_create'),{
            'construction_object':self.obj.pk,'camp':self.camp.pk,
            'position_ref':self.position.pk,'quantity':1,'required_on':str(self.day),
            'requirements':'Проверка роли','revision':0,
        })
        row=RecruitmentRequest.objects.get(created_by=self.recruitment_requester)
        self.assertRedirects(created,reverse('personnel:recruitment_detail',args=[row.pk]))
        from apps.accounts.approval_routes import current_instance
        instance=current_instance(row,'RECRUITMENT')
        self.assertEqual(self.client.get(reverse('accounts:approval_center')).status_code,200)
        self.assertEqual(self.client.get(reverse('accounts:approval_detail',args=[instance.pk])).status_code,200)
        self.assertEqual(self.client.get(reverse('instructions:article',args=['recruitment'])).status_code,200)
        for route in ('personnel:recruitment_list','personnel:recruitment_pool',
                      'personnel:recruitment_specialists','personnel:housing','personnel:movements'):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route)).status_code,403)
    def test_dispatcher_cannot_edit_candidates_and_recruiter_cannot_edit_need(self):
        row=self.row();self.client.force_login(self.dispatch)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_candidate_create',args=[row.pk])).status_code,403)
        self.client.force_login(self.recruiter)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_edit',args=[row.pk])).status_code,403)
    def test_http_company_scope_read_and_mutations(self):
        c=self.candidate();self.client.force_login(self.foreign)
        for route,args,method,data in [
            ('recruitment_detail',[c.request_id],'get',{}),('recruitment_handoff',[c.pk],'post',{'revision':c.revision}),
            ('recruitment_candidate_edit',[c.request_id,c.pk],'get',{})]:
            self.assertEqual(getattr(self.client,method)(reverse('personnel:'+route,args=args),data).status_code,404)
    def test_http_request_candidate_handoff_arrival(self):
        self.client.force_login(self.dispatch)
        response=self.client.post(reverse('personnel:recruitment_create'),{'construction_object':self.obj.pk,'camp':self.camp.pk,
            'position_ref':self.position.pk,'quantity':1,'required_on':str(self.day),'requirements':'','revision':0})
        row=RecruitmentRequest.objects.get();self.assertRedirects(response,reverse('personnel:recruitment_detail',args=[row.pk]))
        self.assertEqual(row.camp,self.camp);self.assertEqual(row.created_by,self.dispatch)
        detail=self.client.get(reverse('personnel:recruitment_detail',args=[row.pk]))
        self.assertContains(detail,f'Автор: {self.dispatch.username}');self.assertContains(detail,self.camp.name)
        self.approve_request(row)
        self.client.force_login(self.hr_head)
        self.client.post(reverse('personnel:recruitment_detail',args=[row.pk]),{'action':'assign','recruiter':self.recruiter.pk,'revision':row.revision})
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_candidate_create',args=[row.pk]),{'full_name':'Новый кандидат','phone':'','status':'READY','ready_on':str(self.day),'notes':'','revision':0})
        self.assertEqual(response.status_code,302);c=RecruitmentCandidate.objects.get()
        self.client.post(reverse('personnel:recruitment_handoff',args=[c.pk]),{'revision':c.revision})
        prep=ArrivalPreparation.objects.get();self.client.force_login(self.dispatch)
        response=self.client.post(reverse('personnel:recruitment_arrival',args=[prep.pk]),{'revision':prep.revision,'expected_on':str(self.day),'camp':self.camp.pk,'employee':self.employee.pk,'actual_on':str(self.day),'notes':'','action':'confirm'})
        self.assertRedirects(response,reverse('personnel:movements'));prep.refresh_from_db();self.assertTrue(prep.actually_arrived)
        row.refresh_from_db();self.assertEqual(service.progress(row)['label'],'Закрыта автоматически')

    def test_recruitment_request_uses_project_then_labor_approval_route(self):
        from apps.planning.models import WorkTask
        from .recruitment_request_workflow import decide
        row=service.save_request(self.dispatch,self.values(quantity=1))
        self.assertEqual(row.approval_status,'PROJECT_APPROVAL')
        project_task=WorkTask.objects.get(key=f'personnel-recruitment-approval:{row.pk}:1:PROJECT')
        self.assertEqual((project_task.kind,project_task.target_role,project_task.status),('APPROVAL','MANAGER','OPEN'))
        with self.assertRaises(PermissionDenied):decide(self.labor_economist,row,True)
        with self.assertRaisesMessage(ValidationError,'полного согласования'):
            service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        decide(self.manager,row,True,'Потребность подтверждаю');row.refresh_from_db()
        project_task.refresh_from_db();self.assertEqual(project_task.status,'DONE')
        self.assertEqual(row.approval_status,'LABOR_APPROVAL')
        labor_task=WorkTask.objects.get(key=f'personnel-recruitment-approval:{row.pk}:1:LABOR')
        self.assertEqual((labor_task.target_role,labor_task.status),('LABOR_ECONOMIST','OPEN'))
        with self.assertRaisesMessage(ValidationError,'укажите причину'):
            decide(self.labor_economist,row,False,'')
        decide(self.labor_economist,row,True,'Штатная потребность обоснована');row.refresh_from_db()
        self.assertEqual(row.approval_status,'APPROVED');self.assertEqual(row.approved_by,self.labor_economist)
        service.assign_request(self.hr_head,row.pk,self.recruiter,row.revision)
        row.refresh_from_db();self.assertEqual(row.assigned_to,self.recruiter)

    def test_returned_recruitment_request_keeps_reason_and_restarts_route_after_edit(self):
        from apps.planning.models import WorkTask
        from .recruitment_request_workflow import decide
        row=service.save_request(self.dispatch,self.values(quantity=1))
        decide(self.manager,row,False,'Уточнить количество');row.refresh_from_db()
        self.assertEqual(row.approval_status,'RETURNED')
        self.assertEqual(row.approval_route['PROJECT']['comment'],'Уточнить количество')
        saved=service.save_request(self.dispatch,self.values(quantity=2),row.pk,row.revision)
        self.assertEqual((saved.approval_status,saved.approval_round),('PROJECT_APPROVAL',2))
        self.assertTrue(WorkTask.objects.filter(
            key=f'personnel-recruitment-approval:{row.pk}:2:PROJECT',status='OPEN').exists())

    def test_recruitment_approval_tasks_open_request_and_accept_decisions(self):
        from apps.accounts.models import ApprovalNotice
        from apps.planning.models import WorkTask
        row=service.save_request(self.dispatch,self.values(quantity=1))
        project_task=WorkTask.objects.get(key=f'personnel-recruitment-approval:{row.pk}:1:PROJECT')
        self.assertTrue(ApprovalNotice.objects.filter(process='RECRUITMENT',stage_code='PROJECT',
            task_id=project_task.pk,intended_user=self.manager).exists())
        self.client.force_login(self.manager)
        task_url=reverse('planning:task_detail',args=[project_task.pk])
        page=self.client.get(task_url)
        self.assertContains(page,'Открыть заявку на подбор');self.assertContains(page,'Согласовать заявку')
        self.client.post(task_url,{'action':'approve','text':'Согласовано руководителем'})
        row.refresh_from_db();self.assertEqual(row.approval_status,'LABOR_APPROVAL')
        labor_task=WorkTask.objects.get(key=f'personnel-recruitment-approval:{row.pk}:1:LABOR')
        self.assertTrue(ApprovalNotice.objects.filter(process='RECRUITMENT',stage_code='LABOR',
            task_id=labor_task.pk,intended_user=self.labor_economist).exists())
        self.client.force_login(self.labor_economist)
        self.client.post(reverse('planning:task_detail',args=[labor_task.pk]),
            {'action':'approve','text':'Экономика подтверждена'})
        row.refresh_from_db();self.assertEqual(row.approval_status,'APPROVED')
    def test_queue_includes_expected_not_confirmed_or_cancelled(self):
        prep=self.preparation();self.client.force_login(self.dispatch)
        page=self.client.get(reverse('personnel:movements'));self.assertEqual(page.context['arrival_queue'].paginator.count,1)
        service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        page=self.client.get(reverse('personnel:movements'));self.assertEqual(page.context['arrival_queue'].paginator.count,0)
    def test_mutations_require_post_and_csrf(self):
        from django.test import Client
        c=self.candidate();self.client.force_login(self.recruiter)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_handoff',args=[c.pk])).status_code,405)
        client=Client(enforce_csrf_checks=True);client.force_login(self.recruiter)
        self.assertEqual(client.post(reverse('personnel:recruitment_handoff',args=[c.pk]),{'revision':c.revision}).status_code,403)

    def test_existing_matching_mass_arrival_can_be_explicitly_confirmed(self):
        from . import housing
        prep=self.preparation()
        housing.move(self.dispatch,'ARRIVAL',self.camp,self.day,[],employees=[self.employee])
        stay=CampStay.objects.get()
        prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),confirm=True)
        self.assertEqual(prep.actual_stay_id,stay.pk);self.assertEqual(HousingEvent.objects.count(),1)
    def test_one_actual_arrival_cannot_confirm_two_different_candidates(self):
        first=self.preparation();second=self.preparation()
        service.prepare_arrival(self.dispatch,first.pk,first.revision,self.arrival_values(),confirm=True)
        self.assertValidation(service.prepare_arrival,self.dispatch,second.pk,second.revision,self.arrival_values(),confirm=True)
        self.assertEqual(CampStay.objects.count(),1)
    def test_unassigned_recruiter_edit_is_403_and_not_server_error(self):
        row=self.row();self.client.force_login(self.recruiter)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_candidate_create',args=[row.pk])).status_code,403)
    def test_recruitment_roles_available_to_admin_account_and_access_group_forms(self):
        from apps.accounts.access_groups import GroupForm
        from apps.accounts.forms import CompanyUserAccessForm
        recruiter=Role.objects.get(code='RECRUITER');head=Role.objects.get(code='RECRUITMENT_HEAD')
        requester=Role.objects.get(code='RECRUITMENT_REQUESTER')
        self.assertEqual(recruiter.name,'Рекрутер');self.assertEqual(head.name,'Руководитель банка сотрудников')
        self.assertEqual(requester.name,'Заявки на подбор персонала')
        for form in (GroupForm(company=self.company),CompanyUserAccessForm(company=self.company)):
            self.assertIn(recruiter,form.fields['role'].queryset);self.assertIn(head,form.fields['role'].queryset)
            self.assertIn(requester,form.fields['role'].queryset)

    def test_recruitment_head_assigns_recruiter_and_manages_the_bank(self):
        row=self.row();self.client.force_login(self.recruitment_head)
        detail=self.client.get(reverse('personnel:recruitment_detail',args=[row.pk]))
        self.assertEqual(detail.status_code,200);self.assertTrue(detail.context['can_assign_recruiter']);self.assertTrue(detail.context['can_manage_candidates'])
        self.assertIn(self.recruitment_head,detail.context['assignment_form'].fields['recruiter'].queryset)
        assigned=self.client.post(reverse('personnel:recruitment_detail',args=[row.pk]),{
            'action':'assign','revision':row.revision,'recruiter':self.recruitment_head.pk})
        self.assertRedirects(assigned,reverse('personnel:recruitment_detail',args=[row.pk]))
        row.refresh_from_db();self.assertEqual(row.assigned_to,self.recruitment_head)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_candidate_create',args=[row.pk])).status_code,200)
        specialists=self.client.get(reverse('personnel:recruitment_specialists'))
        self.assertContains(specialists,'Добавить рекрутера')
        self.assertEqual(self.client.get(reverse('personnel:recruitment_specialist_create')).status_code,200)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_create')).status_code,403)
    def test_candidate_multiple_upload_field_and_size_rejection(self):
        from .recruitment_forms import CandidateForm
        row=self.row()
        form=CandidateForm({'full_name':'Кандидат','phone':'','status':'NEW','ready_on':'','notes':'','revision':0},
            {'documents':[SimpleUploadedFile('a.pdf',b'x'),SimpleUploadedFile('b.txt',b'y')]},company=self.company,request_row=row)
        self.assertTrue(form.is_valid(),form.errors);self.assertEqual(len(form.cleaned_data['documents']),2)
        large=SimpleUploadedFile('a.pdf',b'x');large.size=11*1024*1024
        self.assertValidation(service.validate_documents,[large])
    def test_cancelled_request_removed_from_queue_and_progress_excludes_decline(self):
        prep=self.preparation();service.cancel_preparation(self.dispatch,prep.pk,prep.revision,'Отказался')
        row=RecruitmentRequest.objects.get(pk=prep.candidate.request_id)
        self.assertEqual(service.progress(row)['shortlisted'],0)
        row=self.row();c=self.candidate(row);service.handoff(self.recruiter,c.pk,c.revision);row.refresh_from_db()
        service.cancel_request(self.dispatch,row.pk,row.revision,'Отмена потребности')
        self.client.force_login(self.dispatch);page=self.client.get(reverse('personnel:movements'))
        self.assertEqual(page.context['arrival_queue'].paginator.count,0)

    def test_store_2026_import_creates_and_idempotently_updates_pool(self):
        from openpyxl import Workbook
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        from .talent_pool_import import HEADERS,import_sheet
        workbook=Workbook();sheet=workbook.active;sheet.title='Магазин 2026';sheet.append(HEADERS)
        sheet.append([1,'  Иванов   Иван Иванович ','Монтажник (КТП)','КТП',None,'1234 567890',89991234567,None,None,None,None,None,'Уфа','готов',None,'Петров',None,'Комментарий','Иванов Иван Иванович'])
        payload=BytesIO();workbook.save(payload);payload.seek(0)
        self.assertEqual(import_sheet(self.recruiter,payload),{'created':1,'updated':0,'skipped':0})
        row=TalentPoolCandidate.objects.get();self.assertEqual(row.full_name,'Иванов Иван Иванович');self.assertEqual(row.phone,'89991234567')
        self.assertEqual(row.stage,'SELECTED')
        self.assertEqual(row.responsible_hr.name,'Петров')
        self.assertEqual(RecruitmentSpecialist.objects.count(),1)
        self.assertEqual(row.position,self.position);self.assertEqual(row.construction_object,self.obj);self.assertEqual(row.base_city,self.base_city)
        self.assertEqual(row.source_data['position'],'Монтажник (КТП)');self.assertEqual(row.source_data['base_city'],'Уфа')
        payload.seek(0);self.assertEqual(import_sheet(self.recruiter,payload),{'created':0,'updated':0,'skipped':1})
        self.client.force_login(self.recruiter);page=self.client.get(reverse('personnel:recruitment_pool'))
        self.assertContains(page,'Монтажник');self.assertContains(page,'КТП');self.assertContains(page,'Уфа')
        self.assertContains(page,reverse('personnel:recruitment_pool_import'))

    def test_excel_russian_base_city_is_created_and_linked_when_catalogue_row_is_missing(self):
        from openpyxl import Workbook
        from .models import BaseCity,TalentPoolCandidate
        from .talent_pool_import import HEADERS,import_sheet
        self.assertFalse(BaseCity.objects.filter(company=self.company,name='Екатеринбург').exists())
        workbook=Workbook();sheet=workbook.active;sheet.title='Магазин 2026';sheet.append(HEADERS)
        values=['']*len(HEADERS)
        values[0]=1;values[1]='Кандидат с городом из Excel';values[2]='Монтажник';values[3]='КТП'
        values[6]='89991234567';values[12]='г. Екатеринбург'
        sheet.append(values)
        payload=BytesIO();workbook.save(payload);payload.seek(0)
        self.assertEqual(import_sheet(self.recruiter,payload),{'created':1,'updated':0,'skipped':0})
        row=TalentPoolCandidate.objects.get(full_name='Кандидат с городом из Excel')
        self.assertEqual(row.base_city.name,'Екатеринбург')
        self.assertEqual(row.source_data['base_city'],'Екатеринбург')
        self.client.force_login(self.recruiter)
        form=self.client.get(reverse('personnel:recruitment_pool_edit',args=[row.pk])).context['form']
        self.assertEqual(form['base_city'].value(),row.base_city_id)

    def test_kr_sheet_imports_distinct_people_to_reserve_and_is_idempotent(self):
        from openpyxl import Workbook
        from .models import TalentPoolCandidate
        from .talent_pool_import import HEADERS,RESERVE_HEADERS,import_sheet
        workbook=Workbook();store=workbook.active;store.title='Магазин 2026';store.append(HEADERS)
        reserve=workbook.create_sheet('КР');reserve.append(RESERVE_HEADERS)
        reserve.append(['2026-01-05','Александр',self.position.name,89111111111,'Первый','Петров'])
        reserve.append(['2026-01-06','Александр','Машинист',89222222222,'Второй','Петров'])
        reserve.append(['2026-01-07','Александр','Слесарь',None,'Без телефона','Петров'])
        payload=BytesIO();workbook.save(payload);payload.seek(0)
        self.assertEqual(import_sheet(self.recruiter,payload),{'created':3,'updated':0,'skipped':0})
        rows=list(TalentPoolCandidate.objects.filter(full_name='Александр').order_by('phone','pk'))
        self.assertEqual(len(rows),3);self.assertTrue(all(row.stage=='RESERVE' for row in rows))
        self.assertEqual({row.phone for row in rows},{'','89111111111','89222222222'})
        self.assertTrue(all(row.source_data['source_sheet']=='КР' for row in rows))
        self.assertTrue(all(row.source_data['funnel_sources'][0]['stage']=='RESERVE' for row in rows))
        self.assertEqual(next(row for row in rows if row.phone=='89111111111').position,self.position)
        payload.seek(0);self.assertEqual(import_sheet(self.recruiter,payload),{'created':0,'updated':0,'skipped':3})
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_list'))
        groups={row['label']:row['count'] for row in page.context['funnel_groups']}
        self.assertNotIn('Резерв',groups);self.assertEqual(groups['Магазин'],0)
        for row in rows:self.assertContains(page,row.full_name)

    def test_quick_reserve_record_can_be_created_edited_and_deleted(self):
        from .models import TalentPoolCandidate,TalentPoolStageEvent
        self.client.force_login(self.recruiter);url=reverse('personnel:recruitment_reserve_create')
        create_page=self.client.get(url)
        self.assertContains(create_page,'Заполните известные данные')
        self.assertEqual(set(create_page.context['form'].fields),
            {'full_name','phone','position_name','notes','responsible_hr','started_on'})
        response=self.client.post(url,{'full_name':'  Быстрый   Кандидат ','phone':'8 900 000-00-01',
            'position_name':'Новая профессия','notes':'Позвонить через неделю',
            'responsible_hr':'','started_on':'2026-11-26'})
        row=TalentPoolCandidate.objects.get(full_name='Быстрый Кандидат')
        self.assertRedirects(response,reverse('personnel:recruitment_candidate_card',args=[row.pk]))
        self.assertEqual(row.stage,'RESERVE');self.assertEqual(row.source_data['position'],'Новая профессия')
        self.assertEqual(row.notes,'Позвонить через неделю')
        self.assertEqual(row.source_data['reserve_started_on'],'2026-11-26')
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=row,to_stage='RESERVE',note__contains='быстрая запись').exists())
        edit=self.client.get(reverse('personnel:recruitment_pool_edit',args=[row.pk]))
        for field_name in ('stage','construction_object','base_city','responsible_hr','notes','medical_exam_passed'):
            self.assertIn(field_name,edit.context['form'].fields)
        inline_url=reverse('personnel:recruitment_candidate_inline',args=[row.pk])
        inline=self.client.get(inline_url)
        self.assertContains(inline,'Перевести в работу')
        for field_name in ('construction_object','base_city','responsible_hr','notes'):
            self.assertContains(inline,f'name="{field_name}"',html=False)
        row.notes='Исторический комментарий';row.source_data={**row.source_data,'birth_date':'1990-01-01'}
        row.save(update_fields=['notes','source_data','updated_at'])
        saved=self.client.post(inline_url,{'full_name':'Быстрый Кандидат 2','stage':'RESERVE',
            'phone':'89000000002','position':'','birth_date':'1991-02-03','notes':'Обновлённый комментарий'})
        self.assertEqual(saved.status_code,200)
        row.refresh_from_db();self.assertEqual(row.notes,'Обновлённый комментарий')
        self.assertEqual(row.source_data['birth_date'],'1991-02-03')
        duplicate=self.client.post(url,{'full_name':'Быстрый Кандидат 2','phone':'89000000002',
            'position_name':'','notes':'','responsible_hr':'','started_on':'2026-11-26'})
        self.assertContains(duplicate,'Возможный дубль');self.assertEqual(TalentPoolCandidate.objects.count(),1)
        edit_url=reverse('personnel:recruitment_pool_edit',args=[row.pk])
        activated=self.client.post(edit_url,{'full_name':row.full_name,'stage':'RESERVE','phone':row.phone,'position':'',
            'reserve_action':'work'})
        self.assertRedirects(activated,edit_url,fetch_redirect_response=False)
        row.refresh_from_db();self.assertEqual(row.stage,'NEW')
        self.assertIn('construction_object',self.client.get(edit_url).context['form'].fields)
        deleted=self.client.post(reverse('personnel:recruitment_candidate_delete',args=[row.pk]),{'return_to':'bank'})
        self.assertRedirects(deleted,reverse('personnel:recruitment_list'))
        self.assertFalse(TalentPoolCandidate.objects.filter(pk=row.pk).exists())
    def test_all_candidates_is_paginated_and_filters_are_kept_in_page_links(self):
        from .models import TalentPoolCandidate
        TalentPoolCandidate.objects.bulk_create([
            TalentPoolCandidate(company=self.company,full_name=f'Кандидат страницы {number:03d}',phone=f'900{number:03d}',
                stage='NEW',created_by=self.recruiter)
            for number in range(1,56)
        ])
        self.client.force_login(self.recruiter);url=reverse('personnel:recruitment_pool')
        first=self.client.get(url,{'q':'Кандидат страницы','stage':'NEW'})
        self.assertEqual(first.context['page'].paginator.count,55)
        self.assertEqual(len(first.context['rows']),50)
        self.assertContains(first,'Страница 1 из 2')
        self.assertContains(first,'stage=NEW&amp;page=2',html=False)
        second=self.client.get(url,{'q':'Кандидат страницы','stage':'NEW','page':2})
        self.assertEqual(len(second.context['rows']),5)
        self.assertEqual(second.context['rows'][0].full_name,'Кандидат страницы 051')
        self.assertContains(second,'Страница 2 из 2')
    def test_only_mine_filters_funnel_candidates_by_hr_creator_and_assigned_request(self):
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        mine_hr=RecruitmentSpecialist.objects.create(company=self.company,name='Мой HR',user=self.recruiter)
        other_hr=RecruitmentSpecialist.objects.create(company=self.company,name='Другой HR',user=self.recruiter2)
        mine_by_hr=TalentPoolCandidate.objects.create(company=self.company,full_name='Мой по ответственному',
            responsible_hr=mine_hr,created_by=self.recruiter2)
        mine_created=TalentPoolCandidate.objects.create(company=self.company,full_name='Мой созданный',created_by=self.recruiter)
        mine_by_request=TalentPoolCandidate.objects.create(company=self.company,full_name='Мой по заявке',created_by=self.recruiter2)
        other=TalentPoolCandidate.objects.create(company=self.company,full_name='Чужой кандидат',
            responsible_hr=other_hr,created_by=self.recruiter2)
        request_row=self.row();service.assign_request(self.hr_head,request_row.pk,self.recruiter,request_row.revision)
        RecruitmentCandidate.objects.create(company=self.company,request=request_row,pool_candidate=mine_by_request,
            full_name=mine_by_request.full_name,created_by=self.recruiter2)
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_list'),{'mine':'1'})
        self.assertEqual(page.context['candidate_total'],3)
        for candidate in (mine_by_hr,mine_created,mine_by_request):self.assertContains(page,candidate.full_name)
        self.assertNotContains(page,other.full_name)
        self.assertContains(page,'name="mine" value="1" checked',html=False)
    def test_funnel_positions_are_paginated_without_hiding_candidate_cards(self):
        from .models import TalentPoolCandidate
        positions=Position.objects.bulk_create([
            Position(company=self.company,name=f'Должность страницы {number:03d}',code=f'page-{number:03d}')
            for number in range(1,31)
        ])
        TalentPoolCandidate.objects.bulk_create([
            TalentPoolCandidate(company=self.company,full_name=f'Сотрудник страницы {number:03d}',position=position,
                construction_object=self.obj,stage='NEW',created_by=self.recruiter)
            for number,position in enumerate(positions,1)
        ])
        self.client.force_login(self.recruiter);url=reverse('personnel:recruitment_list')
        first=self.client.get(url)
        self.assertEqual(first.context['position_page'].paginator.count,30)
        self.assertEqual(len(first.context['position_summary']),25)
        self.assertContains(first,'Страница 1 из 2')
        self.assertContains(first,'data-candidate-inline-target',html=False)
        second=self.client.get(url,{'position_page':2})
        self.assertEqual(len(second.context['position_summary']),5)
        self.assertEqual(second.context['position_summary'][0]['position'],'Должность страницы 026')
        self.assertContains(second,'Страница 2 из 2')
        self.assertContains(second,'Сотрудник страницы 026')
    def test_recruiter_directory_is_paginated_and_preserves_filters(self):
        from .models import RecruitmentSpecialist
        RecruitmentSpecialist.objects.bulk_create([
            RecruitmentSpecialist(company=self.company,name=f'Рекрутер страницы {number:03d}')
            for number in range(1,56)
        ])
        self.client.force_login(self.hr_head);url=reverse('personnel:recruitment_specialists')
        first=self.client.get(url,{'linked':'no','sort':'candidates'})
        self.assertEqual(first.context['page'].paginator.count,55)
        self.assertEqual(len(first.context['rows']),50)
        self.assertContains(first,'Страница 1 из 2')
        self.assertContains(first,'sort=candidates&amp;page=2',html=False)
        second=self.client.get(url,{'linked':'no','sort':'candidates','page':2})
        self.assertEqual(len(second.context['rows']),5)
        self.assertContains(second,'Страница 2 из 2')
    def test_import_discards_dates_and_excel_errors_from_responsible_hr(self):
        from datetime import date
        from openpyxl import Workbook
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        from .talent_pool_import import HEADERS,import_sheet
        workbook=Workbook();sheet=workbook.active;sheet.title='Магазин 2026';sheet.append(HEADERS)
        for number,name,responsible in ((1,'Кандидат с датой',date(2026,1,30)),(2,'Кандидат с ошибкой','#REF!'),
                (3,'Кандидат со статусом','готов после 14.12'),(4,'Кандидат с отказом','КАНДИДАТ ОТКАЗАЛСЯ')):
            values=['']*len(HEADERS)
            values[0]=number;values[1]=name;values[2]='Монтажник';values[3]='КТП';values[15]=responsible
            sheet.append(values)
        payload=BytesIO();workbook.save(payload);payload.seek(0)
        self.assertEqual(import_sheet(self.recruiter,payload),{'created':4,'updated':0,'skipped':0})
        self.assertFalse(RecruitmentSpecialist.objects.exists())
        for candidate in TalentPoolCandidate.objects.all():
            self.assertIsNone(candidate.responsible_hr)
            self.assertEqual(candidate.source_data['responsible_hr'],'')
            self.assertEqual(candidate.source_data['funnel_sources'][0]['data']['responsible_hr'],'')
    def test_cleanup_migration_removes_existing_invalid_responsible_hr_values(self):
        from importlib import import_module
        from django.apps import apps
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        specialist=RecruitmentSpecialist(company=self.company,name='2026-02-12')
        RecruitmentSpecialist.objects.bulk_create([specialist])
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат с мусором',
            responsible_hr=specialist,created_by=self.recruiter,
            source_data={'responsible_hr':'2026-02-12','funnel_sources':[{'data':{'responsible_hr':'#REF!'}}]})
        migration=import_module('apps.personnel.migrations.0050_cleanup_invalid_recruitment_specialists')
        migration.clean_invalid_specialists(apps,None)
        candidate.refresh_from_db()
        self.assertIsNone(candidate.responsible_hr)
        self.assertEqual(candidate.source_data['responsible_hr'],'')
        self.assertEqual(candidate.source_data['funnel_sources'][0]['data']['responsible_hr'],'')
        self.assertFalse(RecruitmentSpecialist.objects.exists())

    def test_pass_date_migration_backfills_flags_and_ready_stage(self):
        from importlib import import_module
        from django.apps import apps
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат со старым пропуском',
            stage='PASS_PROCESSING',manager_approved=True,manager_approved_on=date(2026,11,10),
            security_approved=True,security_approved_on=date(2026,11,11),medical_exam_passed=True,
            medical_exam_on=date(2026,11,12),created_by=self.recruiter,
            source_data={'pass_submitted':'2026-11-13','pass_received':'2026-11-20'})
        migration=import_module('apps.personnel.migrations.0063_recruitment_pass_dates')
        migration.backfill_pass_dates(apps,None)
        candidate.refresh_from_db()
        self.assertTrue(candidate.pass_documents_sent);self.assertEqual(candidate.pass_documents_sent_on,date(2026,11,13))
        self.assertTrue(candidate.pass_ready);self.assertEqual(candidate.pass_ready_on,date(2026,11,20))
        self.assertEqual(candidate.stage,'READY');self.assertTrue(candidate.ready_for_arrival)
        self.assertEqual(candidate.ready_for_arrival_on,date(2026,11,20))
    def test_directory_cleanup_deactivates_statuses_and_matches_position_base(self):
        from importlib import import_module
        from django.apps import apps
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        specialist=RecruitmentSpecialist(company=self.company,name='готов после увольнения')
        RecruitmentSpecialist.objects.bulk_create([specialist])
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат для очистки',
            responsible_hr=specialist,created_by=self.recruiter,source_data={'position':'Монтажник (КТП)'})
        migration=import_module('apps.personnel.migrations.0053_recruitment_directory_cleanup')
        migration.clean_directories(apps,None)
        specialist.refresh_from_db();candidate.refresh_from_db()
        self.assertFalse(specialist.is_active)
        self.assertEqual(candidate.responsible_hr_id,specialist.pk)
        self.assertEqual(candidate.position_id,self.position.pk)
    def test_directory_cleanup_merges_case_only_recruiter_duplicates(self):
        from importlib import import_module
        from django.apps import apps
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        first=RecruitmentSpecialist.objects.create(company=self.company,name='Дарьина')
        duplicate=RecruitmentSpecialist.objects.create(company=self.company,name='дарьина',user=self.recruiter)
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат с дублем',responsible_hr=duplicate,
            created_by=self.recruiter)
        migration=import_module('apps.personnel.migrations.0053_recruitment_directory_cleanup')
        migration.clean_directories(apps,None)
        first.refresh_from_db();candidate.refresh_from_db()
        self.assertFalse(RecruitmentSpecialist.objects.filter(pk=duplicate.pk).exists())
        self.assertEqual(first.user_id,self.recruiter.pk)
        self.assertEqual(candidate.responsible_hr_id,first.pk)
    def test_workbook_import_unifies_all_funnel_sheets_and_history(self):
        from datetime import datetime
        from openpyxl import Workbook
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        from .talent_pool_import import HEADERS,PLAN_KEYS,import_sheet
        workbook=Workbook();store=workbook.active;store.title='Магазин 2026';store.append(HEADERS)
        store.append([1,'Единый Кандидат','Монтажник','КТП','1990-01-01','1234 567890','89990000001','Согласован',
            '2026-08-20','',datetime(2026,8,21),'2026-08-21','Уфа','готов','','Рекрутер','','','Единый Кандидат'])
        plan=workbook.create_sheet('План найма');plan.append([]);plan.append([]);plan.append([]);plan.append([])
        plan_headers=[f'Колонка {index}' for index in range(len(PLAN_KEYS))];plan_headers[7]='Должность';plan_headers[13]='ФИО кандидата';plan.append(plan_headers)
        plan_row=['']*len(PLAN_KEYS);plan_row[2]='КТП';plan_row[7]='Монтажник';plan_row[13]='Единый Кандидат'
        plan_row[14]='89990000001';plan_row[26]=datetime(2026,8,20);plan_row[29]=datetime(2026,8,22);plan.append(plan_row)
        transferred=workbook.create_sheet('Поставлены на заезд 2026');transferred.append(HEADERS)
        transferred.append([1,'Единый Кандидат','Монтажник','КТП','1990-01-01','1234 567890','89990000001','Согласован',
            '2026-08-20','',datetime(2026,8,21),datetime(2026,8,23),'Уфа','готов','','Рекрутер','','','Единый Кандидат'])
        rejected=workbook.create_sheet('Отказники');rejected.append(['№','ФИО'])
        rejected.append([1,'Другой Кандидат','Водитель','89990000002','Руководитель',datetime(2026,8,19),'',
            datetime(2026,8,20),datetime(2026,8,21),'','Омск','Не прошёл проверку','','Рекрутер','','Отказ работодателя'])
        payload=BytesIO();workbook.save(payload);payload.seek(0)
        self.assertEqual(import_sheet(self.recruiter,payload),{'created':2,'updated':0,'skipped':0})
        unified=TalentPoolCandidate.objects.get(full_name='Единый Кандидат')
        self.assertEqual(unified.stage,'TRANSFERRED');self.assertEqual(len(unified.source_data['funnel_sources']),3)
        self.assertEqual(unified.responsible_hr.name,'Рекрутер');self.assertEqual(RecruitmentSpecialist.objects.count(),1)
        self.assertEqual(unified.position,self.position);self.assertEqual(unified.construction_object,self.obj);self.assertEqual(unified.base_city,self.base_city)
        self.assertTrue(unified.security_approved);self.assertTrue(unified.medical_exam_passed)
        self.assertEqual(TalentPoolCandidate.objects.get(full_name='Другой Кандидат').stage,'REJECTED')
        payload.seek(0);self.assertEqual(import_sheet(self.recruiter,payload),{'created':0,'updated':0,'skipped':2})
        self.client.force_login(self.recruiter)
        card=self.client.get(reverse('personnel:recruitment_candidate_card',args=[unified.pk]))
        self.assertContains(card,'План найма');self.assertContains(card,'Поставлены на заезд 2026')
        self.assertContains(card,'Excel · строка 6');self.assertContains(card,'Поставлен на заезд')
    def test_shop_shows_full_funnel_and_unified_candidate_card(self):
        candidate=self.candidate(status='MANAGER_APPROVAL',ready_on=None)
        pool=candidate.pool_candidate
        self.client.force_login(self.recruiter)
        shop=self.client.get(reverse('personnel:recruitment_list'))
        self.assertContains(shop,'Банк сотрудников');self.assertContains(shop,'Кандидаты по этапам')
        self.assertNotContains(shop,'План найма · заявки на подбор')
        self.assertContains(shop,reverse('personnel:recruitment_requests'))
        self.assertNotContains(shop,'href="#recruitment-requests"')
        self.assertContains(shop,reverse('personnel:recruitment_pool_create'))
        self.assertContains(shop,'Добавить кандидата')
        self.assertContains(shop,'Направлен на согласование Заказчику');self.assertContains(shop,reverse('personnel:recruitment_candidate_card',args=[pool.pk]))
        self.assertContains(shop,reverse('personnel:recruitment_candidate_inline',args=[pool.pk]))
        self.assertNotContains(shop,'data-candidate-row=',html=False)
        requests=self.client.get(reverse('personnel:recruitment_requests'))
        self.assertContains(requests,'Заявки на подбор');self.assertContains(requests,'План найма · заявки на подбор')
        self.assertNotContains(requests,'Кандидаты по этапам')
        self.assertNotContains(requests,'id="recruitment-requests"')
        card=self.client.get(reverse('personnel:recruitment_candidate_card',args=[pool.pk]))
        self.assertContains(card,pool.full_name);self.assertContains(card,'История воронки')
        self.assertContains(card,f'Заявка №{candidate.request_id}');self.assertContains(card,'Кандидат: Направлен на согласование Заказчику.')
        rejected=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':'rejected'})
        self.assertNotContains(rejected,pool.full_name)
        self.assertContains(rejected,'recruitment-funnel-card active',count=1,html=False)

    def test_recruitment_tabs_show_available_workspaces_and_actions(self):
        self.client.force_login(self.hr_head)
        page=self.client.get(reverse('personnel:recruitment_list'))
        for label in ('Заявки на подбор','Воронка кандидатов','Готовы к заезду','Все кандидаты','Рекрутеры','Добавить кандидата','Создать заявку'):
            self.assertContains(page,label)
        self.assertContains(page,'class="recruitment-section-actions"',html=False)
        self.assertNotContains(page,'recruitment-section-tab-action',html=False)
        self.assertContains(page,reverse('personnel:recruitment_ready'))
        self.assertNotContains(page,f'href="{reverse("personnel:new_employee_arrivals")}"',html=False)
        self.assertContains(page,reverse('personnel:recruitment_requests'))
        self.client.force_login(self.recruiter)
        recruiter_page=self.client.get(reverse('personnel:recruitment_list'))
        self.assertContains(recruiter_page,'Все кандидаты')
        self.assertContains(recruiter_page,reverse('personnel:recruitment_ready'))
        self.assertNotContains(recruiter_page,'Создать заявку')

    def test_admin_can_archive_restore_and_bulk_delete_unlinked_pool_cards(self):
        from .models import TalentPoolCandidate
        free=TalentPoolCandidate.objects.create(company=self.company,full_name='Свободная карточка для удаления',
            position=self.position,construction_object=self.obj,created_by=self.recruiter)
        linked=self.candidate().pool_candidate
        foreign=TalentPoolCandidate.objects.create(company=self.other,full_name='Чужая карточка для удаления',created_by=self.foreign)
        bulk_url=reverse('personnel:recruitment_pool_bulk_action')
        self.client.force_login(self.recruiter)
        recruiter_page=self.client.get(reverse('personnel:recruitment_list'))
        self.assertNotContains(recruiter_page,bulk_url);self.assertNotContains(recruiter_page,'Удалить выбранных')
        self.assertEqual(self.client.post(bulk_url,{'action':'archive','selected':[free.pk]}).status_code,403)
        self.client.force_login(self.admin)
        page=self.client.get(reverse('personnel:recruitment_list'))
        self.assertContains(page,bulk_url);self.assertContains(page,'Удалить выбранных');self.assertContains(page,'В архив')
        self.assertContains(page,'id="pool-admin-selected-count"',html=False)
        linked.stage='TRANSFERRED';linked.save(update_fields=['stage','updated_at'])
        ready_page=self.client.get(reverse('personnel:recruitment_ready'))
        self.assertNotContains(ready_page,bulk_url)
        self.assertNotContains(ready_page,'Выбрать все показанные карточки')
        self.assertNotContains(ready_page,'Выбрать для действий администратора')
        self.assertContains(ready_page,'Выбрать для заезда')
        self.assertContains(ready_page,'id="ready-arrival-selected-count"',html=False)
        ready_inline=self.client.get(reverse('personnel:recruitment_candidate_inline',args=[linked.pk]),{'source':'ready'})
        self.assertNotContains(ready_inline,bulk_url)
        bank_inline=self.client.get(reverse('personnel:recruitment_candidate_inline',args=[linked.pk]),{'source':'bank'})
        self.assertContains(bank_inline,bulk_url)
        archived=self.client.post(bulk_url,{'action':'archive','selected':[free.pk,linked.pk]})
        self.assertRedirects(archived,reverse('personnel:recruitment_list'),fetch_redirect_response=False)
        free.refresh_from_db();linked.refresh_from_db()
        self.assertIsNotNone(free.archived_at);self.assertEqual(free.archived_by,self.admin);self.assertFalse(free.is_active)
        self.assertIsNotNone(linked.archived_at);self.assertFalse(linked.is_active)
        active_page=self.client.get(reverse('personnel:recruitment_list'))
        self.assertNotContains(active_page,free.full_name);self.assertNotContains(active_page,linked.full_name)
        archive_page=self.client.get(reverse('personnel:recruitment_list'),{'pool_state':'archived'})
        self.assertContains(archive_page,free.full_name);self.assertContains(archive_page,linked.full_name)
        self.assertContains(archive_page,'Восстановить из архива')
        restored=self.client.post(bulk_url,{'action':'restore','selected':[free.pk],'return_state':'archived'})
        self.assertRedirects(restored,reverse('personnel:recruitment_list')+'?pool_state=archived',fetch_redirect_response=False)
        free.refresh_from_db();self.assertIsNone(free.archived_at);self.assertTrue(free.is_active)
        deleted=self.client.post(bulk_url,{'action':'delete','selected':[free.pk,linked.pk]},follow=True)
        self.assertFalse(TalentPoolCandidate.objects.filter(pk=free.pk).exists())
        self.assertTrue(TalentPoolCandidate.objects.filter(pk=linked.pk).exists())
        self.assertContains(deleted,'Не удалено связанных карточек: 1')
        self.assertEqual(self.client.post(bulk_url,{'action':'archive','selected':[foreign.pk]}).status_code,403)
        self.assertTrue(TalentPoolCandidate.objects.filter(pk=foreign.pk).exists())

    def test_recruiter_can_delete_free_candidate_but_linked_card_is_preserved(self):
        from .models import TalentPoolCandidate
        free=TalentPoolCandidate.objects.create(company=self.company,full_name='Свободный кандидат',
            position=self.position,construction_object=self.obj,created_by=self.recruiter)
        linked=self.candidate().pool_candidate
        foreign=TalentPoolCandidate.objects.create(company=self.other,full_name='Чужой кандидат',created_by=self.foreign)
        self.client.force_login(self.recruiter)
        free_url=reverse('personnel:recruitment_candidate_delete',args=[free.pk])
        card=self.client.get(reverse('personnel:recruitment_candidate_card',args=[free.pk]))
        self.assertContains(card,free_url);self.assertContains(card,'Удалить кандидата')
        deleted=self.client.post(free_url,{'return_to':'card'})
        self.assertRedirects(deleted,reverse('personnel:recruitment_list'),fetch_redirect_response=False)
        self.assertFalse(TalentPoolCandidate.objects.filter(pk=free.pk).exists())
        blocked=self.client.post(reverse('personnel:recruitment_candidate_delete',args=[linked.pk]),
            {'return_to':'card'},follow=True)
        self.assertTrue(TalentPoolCandidate.objects.filter(pk=linked.pk).exists())
        self.assertContains(blocked,'заявки на подбор: 1');self.assertContains(blocked,'Используйте архив')
        self.assertEqual(self.client.post(reverse('personnel:recruitment_candidate_delete',args=[foreign.pk])).status_code,404)
        self.client.force_login(self.dispatch)
        self.assertEqual(self.client.post(reverse('personnel:recruitment_candidate_delete',args=[linked.pk])).status_code,403)

    def test_dismissed_candidate_can_start_new_recruitment_cycle_with_history(self):
        request_row=self.row()
        dismissed=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат на повторный приём',
            phone='89991234567',position=self.position,construction_object=self.obj,stage='DISMISSED',is_active=False,
            employed_employee=self.employee,employed_at=timezone.now()-timedelta(days=30),
            ready_for_arrival=True,ready_for_arrival_on=self.day,
            manager_approved=True,manager_approved_on=self.day,
            security_approved=True,security_approved_on=self.day,
            source_data={'current_recruitment_cycle':1,'current_cycle_started_at':'2026-01-10T09:00:00+03:00',
                'employment_match':{'employee_id':self.employee.pk},'manager_approval':self.day.isoformat()},
            created_by=self.recruiter)
        application=RecruitmentCandidate.objects.create(company=self.company,request=request_row,pool_candidate=dismissed,
            full_name=dismissed.full_name,phone=dismissed.phone,status='EMPLOYED',created_by=self.recruiter)
        old_event=TalentPoolStageEvent.objects.create(company=self.company,candidate=dismissed,from_stage='EMPLOYED',
            to_stage='DISMISSED',actor=self.admin,note='Уволен по данным ЗУП')
        self.client.force_login(self.recruiter)
        card_url=reverse('personnel:recruitment_candidate_card',args=[dismissed.pk])
        restart_url=reverse('personnel:recruitment_candidate_restart',args=[dismissed.pk])
        card=self.client.get(card_url)
        self.assertContains(card,restart_url);self.assertContains(card,'Повторный приём — вернуть в работу')
        # Повторный приём из банка сотрудников сразу открывает новый цикл карточки,
        # а не возвращает пользователя к общему списку.
        restarted=self.client.post(restart_url,{'return_to':'bank'})
        self.assertRedirects(restarted,card_url,fetch_redirect_response=False)
        dismissed.refresh_from_db();application.refresh_from_db()
        self.assertEqual(dismissed.stage,'NEW');self.assertTrue(dismissed.is_active)
        self.assertIsNone(dismissed.employed_employee_id);self.assertIsNone(dismissed.employed_at)
        self.assertFalse(dismissed.ready_for_arrival);self.assertIsNone(dismissed.ready_for_arrival_on)
        self.assertFalse(dismissed.manager_approved);self.assertIsNone(dismissed.manager_approved_on)
        self.assertFalse(dismissed.security_approved);self.assertIsNone(dismissed.security_approved_on)
        self.assertEqual(application.pool_candidate,dismissed)
        self.assertTrue(TalentPoolStageEvent.objects.filter(pk=old_event.pk,candidate=dismissed).exists())
        cycles=dismissed.source_data['recruitment_cycles'];self.assertEqual(len(cycles),1)
        self.assertEqual(cycles[0]['number'],1);self.assertEqual(cycles[0]['final_stage'],'DISMISSED')
        self.assertEqual(cycles[0]['employee']['employee_number'],'R-001')
        self.assertEqual(cycles[0]['application_ids'],[application.pk])
        self.assertEqual(dismissed.source_data['current_recruitment_cycle'],2)
        self.assertTrue(dismissed.stage_events.filter(from_stage='DISMISSED',to_stage='NEW',
            note__contains='начат цикл №2').exists())
        history=self.client.get(card_url)
        self.assertContains(history,'История приёмов');self.assertContains(history,'таб. № R-001')
        advanced=self.client.post(reverse('personnel:recruitment_candidate_stage',args=[dismissed.pk]),{
            'stage':'SCREENING','note':'Новый цикл'})
        self.assertEqual(advanced.status_code,200)
        dismissed.refresh_from_db();self.assertEqual(dismissed.stage,'SCREENING')

    def test_ready_for_arrival_tab_contains_only_transferred_candidates(self):
        from .models import TalentPoolCandidate
        ready=TalentPoolCandidate.objects.create(company=self.company,full_name='Поставленный на заезд',stage='TRANSFERRED',
            position=self.position,construction_object=self.obj,camp=self.camp,created_by=self.recruiter)
        waiting=TalentPoolCandidate.objects.create(company=self.company,full_name='Готов, но ещё не поставлен',stage='READY',
            position=self.position,construction_object=self.obj,ready_for_arrival=True,ready_for_arrival_on=self.day,
            created_by=self.recruiter)
        other_project=Project.objects.create(company=self.company,name='Другой проект готовности')
        other_object=ConstructionObject.objects.create(company=self.company,project=other_project,name='Другой объект готовности')
        other_position=Position.objects.create(company=self.company,name='Другая должность готовности')
        other_ready=TalentPoolCandidate.objects.create(company=self.company,full_name='Другой поставленный сотрудник',stage='TRANSFERRED',
            position=other_position,construction_object=other_object,camp=self.unlinked,created_by=self.recruiter)
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_ready'),{
            'project':[self.obj.pk],'camp':[self.camp.pk],'q':'Поставленный','position':[self.position.pk]})
        self.assertEqual(page.status_code,200);self.assertEqual(page.context['recruitment_page'],'ready')
        self.assertEqual(page.context['candidate_total'],1)
        self.assertContains(page,'Сотрудники, переведённые на этап «Поставлен на заезд»')
        self.assertContains(page,ready.full_name);self.assertNotContains(page,waiting.full_name);self.assertNotContains(page,other_ready.full_name)
        self.assertContains(page,'Показаны только сотрудники, которые уже поставлены на заезд')
        self.assertContains(page,'data-candidate-inline-target',html=False)
        self.assertNotContains(page,'candidate_stage=',html=False)
        self.assertContains(page,'aria-label="Фильтры готовых к заезду"',html=False)
        self.assertNotContains(page,'id="request-state"',html=False)
        content=page.content.decode()
        self.assertLess(content.index('>Проект</label>'),content.index('>Местонахождение</label>'))
        self.assertLess(content.index('>Местонахождение</label>'),content.index('>Сотрудник</label>'))
        self.assertLess(content.index('>Сотрудник</label>'),content.index('>Должность</label>'))
        self.assertNotContains(page,'Оформить заявку на заезд')
        self.client.force_login(self.dispatch)
        dispatcher_page=self.client.get(reverse('personnel:recruitment_ready'),{
            'project':[self.obj.pk],'camp':[self.camp.pk],'q':'Поставленный','position':[self.position.pk]})
        self.assertContains(dispatcher_page,'Оформить заявку на заезд')
        self.assertContains(dispatcher_page,'Оформить выбранных одной заявкой')
        response=self.client.post(reverse('personnel:recruitment_ready_arrival_bulk'),{
            'selected':[ready.pk,other_ready.pk]})
        arrivals=list(MovementReviewRequest.objects.filter(pool_candidate_id__in=[ready.pk,other_ready.pk]).order_by('pk'))
        self.assertEqual(len(arrivals),2);self.assertEqual(len({row.approval_batch for row in arrivals}),1)
        self.assertTrue(response.url.startswith(reverse('personnel:recruitment_arrival_bulk_edit',args=[arrivals[0].approval_batch])))
        refreshed=self.client.get(reverse('personnel:recruitment_ready'),{
            'project':[self.obj.pk],'camp':[self.camp.pk],'q':'Поставленный','position':[self.position.pk]})
        self.assertContains(refreshed,'Заявка на заезд оформлена');self.assertContains(refreshed,'Открыть заявку')
        self.assertNotContains(refreshed,'Оформить заявку на заезд')
        duplicate=self.client.post(reverse('personnel:recruitment_ready_arrival_bulk'),{'selected':[ready.pk]})
        self.assertRedirects(duplicate,reverse('personnel:recruitment_ready'),fetch_redirect_response=False)
        self.assertEqual(MovementReviewRequest.objects.filter(pool_candidate_id__in=[ready.pk,other_ready.pk]).count(),2)
        service.cancel_bulk_arrival_draft(self.dispatch,arrivals[0].approval_batch,'Изменился план')
        ready.refresh_from_db();other_ready.refresh_from_db()
        self.assertEqual(ready.stage,'READY');self.assertEqual(other_ready.stage,'READY')
        self.client.force_login(self.recruiter)
        self.assertEqual(self.client.post(reverse('personnel:recruitment_ready_arrival_bulk'),{'selected':[ready.pk]}).status_code,403)

    def test_perevakhta_can_prepare_ready_candidate_without_dispatcher(self):
        from .models import TalentPoolCandidate
        ready=TalentPoolCandidate.objects.create(company=self.company,full_name='Готовый для перевахты',stage='TRANSFERRED',
            position=self.position,construction_object=self.obj,camp=self.camp,base_city=self.base_city,phone='89990007766',created_by=self.recruiter)
        self.client.force_login(self.perevakhta)
        page=self.client.get(reverse('personnel:recruitment_ready'))
        self.assertEqual(page.status_code,200);self.assertContains(page,ready.full_name)
        self.assertContains(page,'Оформить заявку на заезд');self.assertContains(page,'Оформить выбранных одной заявкой')
        response=self.client.post(reverse('personnel:recruitment_ready_arrival_bulk'),{'selected':[ready.pk]})
        arrival=MovementReviewRequest.objects.get(pool_candidate=ready)
        edit_url=reverse('personnel:recruitment_arrival_bulk_edit',args=[arrival.approval_batch])
        self.assertTrue(response.url.startswith(edit_url));self.assertEqual(arrival.requested_by,self.perevakhta)
        self.assertContains(self.client.get(edit_url),'Общие данные для всех сотрудников')
        self.assertContains(self.client.get(reverse('personnel:my_movement_requests')),'Готовый для перевахты')
        personnel_page=self.client.get(reverse('personnel:housing'))
        for label in ('Диспетчерская','Перевахта','Банк сотрудников','Справочник рекрутеров',
                'Базовые города','Сотрудники','Должности'):
            with self.subTest(menu=label):self.assertContains(personnel_page,label)
        for name in ('personnel:housing','personnel:movement_reviews','personnel:movement_position_summary',
                'personnel:camp_create','personnel:recruitment_create','personnel:recruitment_specialist_create',
                'personnel:base_city_list','resources:employee_list','resources:employee_create',
                'resources:brigade_list','resources:brigade_create','resources:position_list'):
            with self.subTest(route=name):self.assertEqual(self.client.get(reverse(name),follow=True).status_code,200)
        self.assertEqual(self.client.post(reverse('personnel:base_city_create'),{'name':'Новый город перевахты'}).status_code,302)
        self.assertTrue(BaseCity.objects.filter(company=self.company,name='Новый город перевахты').exists())
        self.assertEqual(self.client.get(reverse('personnel:admin_cleanup')).status_code,403)
        self.assertEqual(self.client.get(reverse('resources:employee_zup_import')).status_code,403)

    def test_shop_compares_position_plan_with_every_funnel_tab_and_exact_request(self):
        from .models import TalentPoolCandidate
        candidate=self.candidate(status='MANAGER_APPROVAL',ready_on=None)
        driver=Position.objects.create(company=self.company,name='Водитель',code='driver-summary')
        unattached=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат без заявки',position=driver,
            stage='REJECTED',is_active=False,created_by=self.recruiter,
            source_data={'funnel_sources':[{'sheet':'План найма'}]})
        self.client.force_login(self.recruiter)
        shop=self.client.get(reverse('personnel:recruitment_list'))
        summary={row['position']:row for row in shop.context['position_summary']}
        montage=summary['Монтажник'];self.assertEqual((montage['request_count'],montage['required'],montage['candidate_count']),(1,2,1))
        self.assertEqual(montage['counts']['review'],1);self.assertEqual(montage['counts']['rejected'],0)
        self.assertEqual([(person['pk'],person['full_name'],person['request_id']) for person in montage['visible_people']],
            [(candidate.pool_candidate_id,candidate.full_name,candidate.request_id)])
        self.assertEqual(summary['Водитель']['counts']['rejected'],1)
        groups={row['value']:row for row in shop.context['funnel_groups']}
        self.assertEqual((shop.context['candidate_position_count'],groups['review']['position_count'],groups['rejected']['position_count']),(2,1,1))
        expected=['Магазин','На рассмотрении','На СБ','Не согласован СБ','На МК',
            'Не прошёл МК (по состоянию здоровья)','На пропуске','Отказ в пропуске','Готов к заезду',
            'Поставлены на заезд','Заехали','Не заехали','Трудоустроены','Уволены','Отказники','Черный список']
        self.assertEqual([group['label'] for group in shop.context['funnel_groups']],expected)
        cards=shop.content.decode().split('<nav class="recruitment-funnel-cards"',1)[1].split('</nav>',1)[0]
        ordered_cards=['Магазин','Вся воронка',*expected[1:]]
        positions=[cards.index(f'<span>{label}</span>') for label in ordered_cards]
        self.assertEqual(positions,sorted(positions))
        self.assertContains(shop,'План и воронка по должностям')
        self.assertContains(shop,'data-position-details-action="expand"',html=False);self.assertContains(shop,'data-position-details-action="collapse"',html=False)
        self.assertContains(shop,'data-position-toggle',html=False);self.assertContains(shop,'aria-expanded="true"',html=False)
        self.assertContains(shop,'data-candidate-inline-target',html=False)
        self.assertContains(shop,'data-candidate-inline-row',html=False)
        self.assertNotContains(shop,'data-candidate-inline-toggle',html=False)
        self.assertContains(shop,reverse('personnel:recruitment_candidate_inline',args=[candidate.pool_candidate_id]))
        self.assertContains(shop,f'№{candidate.request_id} · Монтажник · {self.obj}')
        self.assertContains(shop,'Не прикреплён к заявке');self.assertNotContains(shop,'План найма: 1')
        pool=self.client.get(reverse('personnel:recruitment_pool'))
        self.assertContains(pool,f'№{candidate.request_id} · Монтажник · {self.obj}');self.assertContains(pool,'Не прикреплён')
        self.assertContains(pool,unattached.full_name)
        rejected=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':'rejected'})
        rejected_summary={row['position']:row for row in rejected.context['position_summary']}
        self.assertNotIn('Монтажник',rejected_summary)
        self.assertEqual([person['full_name'] for person in rejected_summary['Водитель']['visible_people']],[unattached.full_name])
        self.assertContains(rejected,'data-position-toggle',html=False);self.assertContains(rejected,unattached.full_name)

    def test_shop_filters_candidates_by_multiple_positions_camps_and_projects(self):
        first=self.candidate(status='SCREENING',ready_on=None);first.pool_candidate.camp=self.camp
        first.pool_candidate.save(update_fields=['camp','updated_at'])
        driver=Position.objects.create(company=self.company,name='Водитель фильтра',code='driver-filter')
        second_object=ConstructionObject.objects.create(company=self.company,project=self.project,name='Второй объект фильтра')
        second_camp=Camp.objects.create(company=self.company,name='Второе местонахождение фильтра')
        CampObjectLink.objects.create(company=self.company,camp=second_camp,construction_object=second_object)
        second_request=self.approved_request(construction_object=second_object,
            camp=second_camp,position_ref=driver,position=driver.name,quantity=1)
        second=self.candidate(second_request,status='SCREENING',ready_on=None);second.pool_candidate.camp=second_camp
        second.pool_candidate.save(update_fields=['camp','updated_at'])
        self.client.force_login(self.recruiter);url=reverse('personnel:recruitment_list')
        response=self.client.get(url,{'position':[self.position.pk,driver.pk],'camp':[self.camp.pk,second_camp.pk],
            'project':[self.obj.pk,second_object.pk]})
        self.assertEqual(response.context['candidate_total'],2)
        self.assertEqual(response.context['selected_position_ids'],sorted([self.position.pk,driver.pk]))
        self.assertContains(response,'name="position" multiple',html=False)
        self.assertContains(response,'name="camp" multiple',html=False)
        self.assertContains(response,'name="project" multiple',html=False)
        self.assertContains(response,'Проект → КТП');self.assertContains(response,'Второй объект фильтра')
        self.assertContains(response,f'position={self.position.pk}&amp;position={driver.pk}',html=False)
        only_first=self.client.get(url,{'position':[self.position.pk],'camp':[self.camp.pk],'project':[self.obj.pk]})
        self.assertEqual(only_first.context['candidate_total'],1)
        self.assertContains(only_first,first.full_name);self.assertNotContains(only_first,second.full_name)
        only_second=self.client.get(url,{'position':[driver.pk],'camp':[second_camp.pk],'project':[second_object.pk]})
        self.assertEqual(only_second.context['candidate_total'],1)
        self.assertContains(only_second,second.full_name);self.assertNotContains(only_second,first.full_name)

    def test_shop_filters_candidates_by_multiple_exact_stages(self):
        first=self.candidate(status='MANAGER_APPROVAL',ready_on=None)
        second_request=self.approved_request(position='Сварщик этапов',quantity=1)
        second=self.candidate(second_request,status='SECURITY_CHECK',ready_on=None)
        third_request=self.approved_request(position='Водитель этапов',quantity=1)
        third=self.candidate(third_request,status='MEDICAL_DOCUMENTS',ready_on=None)
        self.client.force_login(self.recruiter);url=reverse('personnel:recruitment_list')
        response=self.client.get(url,{'stage':['MANAGER_APPROVAL','SECURITY_CHECK']})
        self.assertEqual(response.context['candidate_total'],2)
        self.assertEqual(response.context['selected_stage_values'],['MANAGER_APPROVAL','SECURITY_CHECK'])
        self.assertContains(response,'name="stage" multiple',html=False)
        self.assertContains(response,'Этап кандидата');self.assertContains(response,'Этапов: 2')
        self.assertContains(response,first.full_name);self.assertContains(response,second.full_name)
        self.assertNotContains(response,third.full_name)
        self.assertIn('stage=MANAGER_APPROVAL',response.context['position_query'])
        self.assertIn('stage=SECURITY_CHECK',response.context['position_query'])
        invalid=self.client.get(url,{'stage':'UNKNOWN'})
        self.assertEqual(invalid.context['selected_stage_values'],[])
        self.assertEqual(invalid.context['candidate_total'],3)

    def test_full_candidate_card_can_be_loaded_and_saved_inline(self):
        from .models import TalentPoolStageEvent
        candidate=self.candidate(status='MANAGER_APPROVAL',ready_on=None);pool=candidate.pool_candidate
        pool.source_data={**(pool.source_data or {}),'agency':'Историческое агентство'}
        pool.save(update_fields=['source_data','updated_at'])
        self.client.force_login(self.recruiter)
        url=reverse('personnel:recruitment_candidate_inline',args=[pool.pk])
        response=self.client.get(url)
        self.assertEqual(response.status_code,200)
        self.assertContains(response,'data-candidate-inline-form',html=False)
        self.assertContains(response,'name="passport"',html=False)
        self.assertContains(response,'name="position"',html=False)
        self.assertContains(response,'name="construction_object"',html=False)
        self.assertContains(response,'name="responsible_hr"',html=False)
        self.assertNotContains(response,'name="agency"',html=False)
        self.assertNotContains(response,'Название агентства')
        self.assertContains(response,'candidate-inline-compact-grid',html=False)
        self.assertContains(response,'candidate-inline-form-row-primary',html=False)
        self.assertContains(response,'candidate-inline-form-row-contact',html=False)
        self.assertContains(response,'candidate-inline-form-row-readiness',html=False)
        self.assertContains(response,'data-save-state="clean"',html=False)
        self.assertContains(response,'data-candidate-save disabled',html=False)
        self.assertNotContains(response,'Свернуть')
        self.assertContains(response,'>Сохранить<',html=False)
        invalid=self.client.post(url,{'full_name':'','stage':'SCREENING','phone':'','notes':''})
        self.assertEqual(invalid.status_code,422)
        self.assertContains(invalid,'data-save-state="error"',html=False,status_code=422)
        self.assertContains(invalid,'Исправьте ошибки и сохраните.',status_code=422)
        response=self.client.post(url,{
            'full_name':'Изменённый кандидат','stage':'MANAGER_APPROVAL','stage_reason':'',
            'position':self.position.pk,'construction_object':self.obj.pk,'camp':self.camp.pk,
            'phone':'89990000000','birth_date':'1990-02-03','passport':'1234 567890',
            'base_city':self.base_city.pk,'new_base_city':'','ready_for_arrival_on':'',
            'manager_approved_on':'','security_approved_on':'','medical_exam_on':'','skzi_until':'',
            'pass_documents':'','responsible_hr':'','agency':'','notes':'Изменено на главной'})
        self.assertEqual(response.status_code,200);self.assertContains(response,'Сохранено.')
        pool.refresh_from_db()
        self.assertEqual((pool.full_name,pool.stage,pool.phone, pool.notes),
            ('Изменённый кандидат','MANAGER_APPROVAL','89990000000','Изменено на главной'))
        self.assertEqual(pool.source_data['agency'],'Историческое агентство')
        self.assertEqual(pool.position,self.position);self.assertEqual(pool.construction_object,self.obj)
        self.assertFalse(TalentPoolStageEvent.objects.filter(candidate=pool).exists())

    def test_inline_candidate_card_is_read_only_outside_recruitment_role_and_company_scoped(self):
        from .models import TalentPoolCandidate
        candidate=self.candidate(status='NEW',ready_on=None);pool=candidate.pool_candidate
        url=reverse('personnel:recruitment_candidate_inline',args=[pool.pk])
        self.client.force_login(self.dispatch)
        response=self.client.get(url)
        self.assertEqual(response.status_code,200);self.assertNotContains(response,'Сохранить карточку')
        self.assertContains(response,'disabled',html=False)
        self.assertEqual(self.client.post(url,{'full_name':'Нельзя изменить'}).status_code,403)
        foreign_pool=TalentPoolCandidate.objects.create(company=self.other,full_name='Чужой кандидат',
            position=Position.objects.create(company=self.other,name='Чужая должность',code='foreign-inline'),
            construction_object=ConstructionObject.objects.create(company=self.other,project=Project.objects.create(
                company=self.other,name='Чужой проект'),name='Чужой объект'),created_by=self.foreign)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_candidate_inline',args=[foreign_pool.pk])).status_code,404)

    def test_recruiter_changes_pool_stage_inline_in_both_directions(self):
        from .models import TalentPoolStageEvent
        candidate=self.candidate(status='MANAGER_APPROVAL',ready_on=None);pool=candidate.pool_candidate
        self.client.force_login(self.recruiter)
        url=reverse('personnel:recruitment_candidate_stage',args=[pool.pk])
        response=self.client.post(url,{'stage':'REJECTED','note':'Не прошёл проверку'})
        self.assertEqual(response.status_code,200);self.assertEqual(response.json()['stage'],'REJECTED')
        pool.refresh_from_db();self.assertEqual(pool.stage,'REJECTED');self.assertFalse(pool.is_active)
        event=TalentPoolStageEvent.objects.get(candidate=pool)
        self.assertEqual((event.from_stage,event.to_stage,event.note),('MANAGER_APPROVAL','REJECTED','Не прошёл проверку'))
        response=self.client.post(url,{'stage':'SCREENING','note':'Повторное рассмотрение'})
        self.assertEqual(response.status_code,200)
        pool.refresh_from_db();self.assertEqual(pool.stage,'SCREENING');self.assertTrue(pool.is_active)
        self.assertEqual(TalentPoolStageEvent.objects.filter(candidate=pool).count(),2)

    def test_inline_pool_stage_rejects_unknown_stage(self):
        candidate=self.candidate(status='NEW',ready_on=None);pool=candidate.pool_candidate
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_candidate_stage',args=[pool.pk]),{'stage':'UNKNOWN'})
        self.assertEqual(response.status_code,400)
        pool.refresh_from_db();self.assertEqual(pool.stage,'NEW')

    def test_approval_route_advances_in_order_and_records_completed_checks(self):
        candidate=self.candidate(status='MANAGER_APPROVAL',ready_on=None);pool=candidate.pool_candidate
        self.client.force_login(self.recruiter)
        url=reverse('personnel:recruitment_candidate_stage_advance',args=[pool.pk])
        expected=[
            ('SECURITY_CHECK','manager_approved'),
            ('MEDICAL_DOCUMENTS','security_approved'),
            ('PASS_PROCESSING','medical_exam_passed'),
        ]
        for stage,flag in expected:
            response=self.client.post(url)
            self.assertRedirects(response,reverse('personnel:recruitment_list'),fetch_redirect_response=False)
            pool.refresh_from_db();self.assertEqual(pool.stage,stage);self.assertTrue(getattr(pool,flag))
        self.assertEqual(TalentPoolStageEvent.objects.filter(candidate=pool).count(),3)
        inline=reverse('personnel:recruitment_candidate_inline',args=[pool.pk])
        response=self.client.post(inline,{
            'full_name':pool.full_name,'stage':'PASS_PROCESSING','position':self.position.pk,
            'construction_object':self.obj.pk,'phone':pool.phone,'base_city':'','new_base_city':'',
            'ready_for_arrival_on':'','manager_approved':'1','manager_approved_on':pool.manager_approved_on.isoformat(),
            'security_approved':'1','security_approved_on':pool.security_approved_on.isoformat(),
            'medical_exam_passed':'1','medical_exam_on':pool.medical_exam_on.isoformat(),
            'pass_documents_sent':'1','pass_documents_sent_on':'2026-11-22',
            'pass_ready':'1','pass_ready_on':'2026-11-23','responsible_hr':'','notes':''})
        self.assertEqual(response.status_code,200)
        pool.refresh_from_db();self.assertEqual(pool.stage,'PASS_PROCESSING');self.assertFalse(pool.ready_for_arrival)
        self.assertTrue(pool.pass_documents_sent);self.assertTrue(pool.pass_ready)
        response=self.client.post(url)
        self.assertRedirects(response,reverse('personnel:recruitment_list'),fetch_redirect_response=False)
        pool.refresh_from_db();self.assertEqual(pool.stage,'READY');self.assertTrue(pool.ready_for_arrival)
        self.assertEqual(pool.ready_for_arrival_on,date(2026,11,23))
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=pool,from_stage='PASS_PROCESSING',to_stage='READY').exists())

    def test_inline_save_does_not_return_managed_stage_to_first_unconfirmed_step(self):
        from .models import TalentPoolStageEvent
        candidate=self.candidate(status='MEDICAL_DOCUMENTS',ready_on=None);pool=candidate.pool_candidate
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_candidate_inline',args=[pool.pk]),{
            'full_name':pool.full_name,'stage':'MEDICAL_DOCUMENTS','position':self.position.pk,
            'construction_object':self.obj.pk,'phone':pool.phone,'base_city':'','new_base_city':'',
            'ready_for_arrival_on':'','manager_approved_on':'','security_approved_on':'',
            'medical_exam_on':'','pass_documents_sent_on':'','pass_ready_on':'',
            'responsible_hr':'','notes':''})
        self.assertEqual(response.status_code,200)
        pool.refresh_from_db();self.assertEqual(pool.stage,'MEDICAL_DOCUMENTS')
        self.assertContains(response,'Этап не изменён автоматически')
        self.assertFalse(TalentPoolStageEvent.objects.filter(candidate=pool).exists())

    def test_inline_save_preserves_completed_confirmation_steps(self):
        candidate=self.candidate(status='MEDICAL_DOCUMENTS',ready_on=None);pool=candidate.pool_candidate
        pool.manager_approved=True;pool.manager_approved_on=date(2026,11,18)
        pool.security_approved=True;pool.security_approved_on=date(2026,11,19)
        pool.save(update_fields=['manager_approved','manager_approved_on','security_approved','security_approved_on','updated_at'])
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_candidate_inline',args=[pool.pk]),{
            'full_name':pool.full_name,'stage':'MEDICAL_DOCUMENTS','position':self.position.pk,
            'construction_object':self.obj.pk,'phone':pool.phone,'base_city':'','new_base_city':'',
            'ready_for_arrival_on':'','manager_approved_on':'','security_approved_on':'',
            'medical_exam_on':'','pass_documents_sent_on':'','pass_ready_on':'',
            'responsible_hr':'','notes':'Обычное сохранение'})
        self.assertEqual(response.status_code,200)
        pool.refresh_from_db();self.assertEqual(pool.stage,'MEDICAL_DOCUMENTS')
        self.assertTrue(pool.manager_approved);self.assertEqual(pool.manager_approved_on,date(2026,11,18))
        self.assertTrue(pool.security_approved);self.assertEqual(pool.security_approved_on,date(2026,11,19))

    def test_managed_stage_return_requires_reason_and_clears_returned_steps(self):
        candidate=self.candidate(status='PASS_PROCESSING',ready_on=None);pool=candidate.pool_candidate
        pool.manager_approved=True;pool.manager_approved_on=date(2026,11,18)
        pool.security_approved=True;pool.security_approved_on=date(2026,11,19)
        pool.medical_exam_passed=True;pool.medical_exam_on=date(2026,11,20)
        pool.pass_documents_sent=True;pool.pass_documents_sent_on=date(2026,11,21)
        pool.pass_ready=True;pool.pass_ready_on=date(2026,11,22)
        pool.save(update_fields=['manager_approved','manager_approved_on','security_approved','security_approved_on',
            'medical_exam_passed','medical_exam_on','pass_documents_sent','pass_documents_sent_on',
            'pass_ready','pass_ready_on','updated_at'])
        self.client.force_login(self.recruiter)
        inline=self.client.get(reverse('personnel:recruitment_candidate_inline',args=[pool.pk]))
        self.assertContains(inline,'data-candidate-stage-return',html=False)
        self.assertContains(inline,'name="reason"',html=False);self.assertContains(inline,'Подтвердить возврат')
        url=reverse('personnel:recruitment_candidate_stage_return',args=[pool.pk])
        response=self.client.post(url,{'stage':'SECURITY_CHECK','reason':''},HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,422,response.content.decode())
        pool.refresh_from_db();self.assertEqual(pool.stage,'PASS_PROCESSING')
        response=self.client.post(url,{'stage':'SECURITY_CHECK','reason':'СЭБ запросила повторную проверку'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200)
        pool.refresh_from_db();self.assertEqual(pool.stage,'SECURITY_CHECK');self.assertTrue(pool.manager_approved)
        self.assertFalse(pool.security_approved);self.assertIsNone(pool.security_approved_on)
        self.assertFalse(pool.medical_exam_passed);self.assertFalse(pool.pass_documents_sent);self.assertFalse(pool.pass_ready)
        event=TalentPoolStageEvent.objects.get(candidate=pool)
        self.assertEqual((event.from_stage,event.to_stage,event.note),
            ('PASS_PROCESSING','SECURITY_CHECK','СЭБ запросила повторную проверку'))

    def test_approval_stage_advance_supports_inline_ajax_without_redirect(self):
        candidate=self.candidate(status='MANAGER_APPROVAL',ready_on=None);pool=candidate.pool_candidate
        self.client.force_login(self.recruiter)
        inline=self.client.get(reverse('personnel:recruitment_candidate_inline',args=[pool.pk]))
        self.assertContains(inline,'data-candidate-stage-advance',html=False)
        response=self.client.post(reverse('personnel:recruitment_candidate_stage_advance',args=[pool.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['stage'],'SECURITY_CHECK')
        self.assertNotIn('Location',response)
        pool.refresh_from_db();self.assertTrue(pool.manager_approved)

    def test_approval_route_sla_and_direct_stage_selection_are_both_available(self):
        from .recruitment_stage_flow import stage_status
        candidate=self.candidate(status='MANAGER_APPROVAL',ready_on=None);pool=candidate.pool_candidate
        pool.stage_started_at=timezone.now()-timedelta(days=5);pool.save(update_fields=['stage_started_at','updated_at'])
        status=stage_status(pool)
        self.assertTrue(status['overdue']);self.assertEqual(status['overdue_days'],2)
        self.client.force_login(self.recruiter)
        skipped=self.client.post(reverse('personnel:recruitment_candidate_stage',args=[pool.pk]),{'stage':'MEDICAL_DOCUMENTS'})
        self.assertEqual(skipped.status_code,200)
        returned=self.client.post(reverse('personnel:recruitment_candidate_stage',args=[pool.pk]),{'stage':'SCREENING'})
        self.assertEqual(returned.status_code,200)
        pool.refresh_from_db();self.assertEqual(pool.stage,'SCREENING')
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=pool,
            from_stage='MANAGER_APPROVAL',to_stage='MEDICAL_DOCUMENTS').exists())
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=pool,
            from_stage='MEDICAL_DOCUMENTS',to_stage='SCREENING').exists())

    def test_every_current_stage_offers_every_funnel_stage_to_editors_and_readers(self):
        from .recruitment_forms import TalentPoolForm
        from .recruitment_models import RECRUITMENT_STAGES
        expected=[code for code,_ in RECRUITMENT_STAGES]
        pool=TalentPoolCandidate.objects.create(company=self.company,full_name='Все этапы',stage='NEW',
            position=self.position,construction_object=self.obj,created_by=self.recruiter)
        for current in expected:
            pool.stage=current
            form=TalentPoolForm(company=self.company,user=self.recruiter,instance=pool)
            self.assertEqual([code for code,_ in form.fields['stage'].choices],expected)
            self.assertFalse(form.fields['stage'].disabled)
        self.client.force_login(self.dispatch)
        response=self.client.get(reverse('personnel:recruitment_candidate_inline',args=[pool.pk]))
        self.assertEqual([code for code,_ in response.context['form'].fields['stage'].choices],expected)
        self.assertTrue(response.context['form'].fields['stage'].disabled)

    def test_requested_bank_stages_are_available_and_blacklist_is_manual(self):
        from .models import TalentPoolCandidate
        labels=dict(TalentPoolCandidate._meta.get_field('stage').choices)
        self.assertEqual({code:labels[code] for code in ('EMPLOYED','DISMISSED','MEDICAL_DOCUMENTS','SECURITY_CHECK',
            'PASS_PROCESSING','READY','BLACKLIST','SECURITY_REJECTED','MEDICAL_REJECTED','PASS_REJECTED')},{
            'EMPLOYED':'Трудоустроен','DISMISSED':'Уволен','MEDICAL_DOCUMENTS':'На МК','SECURITY_CHECK':'На СБ',
            'PASS_PROCESSING':'На пропуске','READY':'Готов к заезду','BLACKLIST':'Черный список',
            'SECURITY_REJECTED':'Не согласован СБ',
            'MEDICAL_REJECTED':'Не прошёл МК (по состоянию здоровья)',
            'PASS_REJECTED':'Отказ в пропуске'})
        pool=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат Черного списка',stage='SELECTED',
            position=self.position,construction_object=self.obj,created_by=self.recruiter)
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_candidate_stage',args=[pool.pk]),
            {'stage':'BLACKLIST','note':'Подтверждено службой безопасности'})
        self.assertEqual(response.status_code,200)
        pool.refresh_from_db();self.assertEqual(pool.stage,'BLACKLIST');self.assertFalse(pool.is_active)
        self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=pool,to_stage='BLACKLIST').exists())
        for number,(source,target) in enumerate((('SECURITY_CHECK','SECURITY_REJECTED'),
                ('MEDICAL_DOCUMENTS','MEDICAL_REJECTED'),('PASS_PROCESSING','PASS_REJECTED')),1):
            candidate=TalentPoolCandidate.objects.create(company=self.company,full_name=f'Отказ этапа {number}',stage=source,
                position=self.position,construction_object=self.obj,created_by=self.recruiter)
            rejected=self.client.post(reverse('personnel:recruitment_candidate_stage',args=[candidate.pk]),
                {'stage':target,'note':'Отрицательный результат проверки'})
            self.assertEqual(rejected.status_code,200)
            candidate.refresh_from_db();self.assertEqual(candidate.stage,target);self.assertFalse(candidate.is_active)
            self.assertTrue(TalentPoolStageEvent.objects.filter(candidate=candidate,to_stage=target).exists())

    def test_requested_bank_stages_have_separate_funnel_cards_and_filters(self):
        from .models import TalentPoolCandidate
        stages={
            'security':('SECURITY_CHECK','На СБ'),
            'security_rejected':('SECURITY_REJECTED','Не согласован СБ'),
            'medical':('MEDICAL_DOCUMENTS','На МК'),
            'medical_rejected':('MEDICAL_REJECTED','Не прошёл МК (по состоянию здоровья)'),
            'pass':('PASS_PROCESSING','На пропуске'),
            'pass_rejected':('PASS_REJECTED','Отказ в пропуске'),
            'ready':('READY','Готов к заезду'),
            'employed':('EMPLOYED','Трудоустроены'),
            'dismissed':('DISMISSED','Уволены'),
            'blacklist':('BLACKLIST','Черный список'),
        }
        people={value:TalentPoolCandidate.objects.create(company=self.company,full_name=f'Этап {stage}',stage=stage,
            position=self.position,construction_object=self.obj,created_by=self.recruiter)
            for value,(stage,label) in stages.items()}
        self.client.force_login(self.recruiter)
        page=self.client.get(reverse('personnel:recruitment_list'))
        cards={row['value']:row for row in page.context['funnel_groups']}
        for value,(stage,label) in stages.items():
            self.assertEqual(cards[value]['label'],label)
            self.assertGreaterEqual(cards[value]['count'],1)
            filtered=self.client.get(reverse('personnel:recruitment_list'),{'candidate_stage':value})
            self.assertContains(filtered,people[value].full_name)

    def test_medical_stage_deadline_counts_working_days(self):
        from .recruitment_stage_flow import stage_status
        candidate=self.candidate(status='MEDICAL_DOCUMENTS',ready_on=None);pool=candidate.pool_candidate
        pool.stage_started_at=timezone.make_aware(datetime(2026,11,23,9,0));pool.save(update_fields=['stage_started_at','updated_at'])
        status=stage_status(pool,today=date(2026,11,23))
        self.assertEqual(status['deadline'].isoformat(),'2026-12-07')
        self.assertEqual((status['limit'],status['unit']),(10,'рабочих дней'))

    def test_ready_pass_requires_sent_documents_and_date(self):
        candidate=self.candidate(status='PASS_PROCESSING',ready_on=None);pool=candidate.pool_candidate
        pool.manager_approved=True;pool.manager_approved_on=date(2026,11,18)
        pool.security_approved=True;pool.security_approved_on=date(2026,11,19)
        pool.medical_exam_passed=True;pool.medical_exam_on=date(2026,11,20)
        pool.save(update_fields=['manager_approved','manager_approved_on','security_approved','security_approved_on',
            'medical_exam_passed','medical_exam_on','updated_at'])
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_candidate_inline',args=[pool.pk]),{
            'full_name':pool.full_name,'stage':'PASS_PROCESSING','position':self.position.pk,
            'construction_object':self.obj.pk,'phone':pool.phone,'base_city':'','new_base_city':'',
            'ready_for_arrival_on':'','manager_approved':'1','manager_approved_on':'2026-11-18',
            'security_approved':'1','security_approved_on':'2026-11-19',
            'medical_exam_passed':'1','medical_exam_on':'2026-11-20',
            'pass_ready':'1','pass_ready_on':'2026-11-23','responsible_hr':'','notes':''})
        self.assertEqual(response.status_code,422)
        self.assertContains(response,'Сначала отметьте, что документы направлены на пропуск.',status_code=422)
        pool.refresh_from_db();self.assertEqual(pool.stage,'PASS_PROCESSING');self.assertFalse(pool.pass_ready)

    def test_manual_pool_card_saves_store_fields(self):
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        specialist=RecruitmentSpecialist.objects.create(company=self.company,name='Петрова',user=self.recruiter)
        position=Position.objects.create(company=self.company,name='Электромонтажник',code='elektromontazhnik')
        self.client.force_login(self.recruiter)
        form_page=self.client.get(reverse('personnel:recruitment_pool_create'))
        self.assertContains(form_page,'<select name="responsible_hr"',html=False)
        self.assertContains(form_page,'Петрова')
        self.assertContains(form_page,'class="candidate-attachment-button"',count=3)
        self.assertContains(form_page,'📎',count=3)
        for field_name in ('base_documents','manager_documents','security_documents'):
            self.assertContains(form_page,f'name="{field_name}"',html=False)
        response=self.client.post(reverse('personnel:recruitment_pool_create'),{
            'full_name':'Ручной Кандидат','position':position.pk,'construction_object':self.obj.pk,'camp':self.camp.pk,'phone':'89990001122',
            'birth_date':'1990-02-03','passport':'1234 567890','base_city':self.base_city.pk,'new_base_city':'',
            'ready_for_arrival':'1','ready_for_arrival_on':'2026-11-20','manager_approved':'1','manager_approved_on':'2026-11-18',
            'security_approved':'1','security_approved_on':'2026-11-19','medical_exam_passed':'1','medical_exam_on':'2026-11-19',
            'skzi_until':'2027-01-01','pass_documents_sent':'1','pass_documents_sent_on':'2026-11-20',
            'pass_ready':'1','pass_ready_on':'2026-11-21',
            'responsible_hr':specialist.pk,'agency':'Агентство','stage':'NEW','notes':'Комментарий'})
        self.assertRedirects(response,reverse('personnel:recruitment_pool'),fetch_redirect_response=False)
        row=TalentPoolCandidate.objects.get(full_name='Ручной Кандидат')
        self.assertEqual(row.position,position);self.assertEqual(row.construction_object,self.obj);self.assertEqual(row.camp,self.camp)
        self.assertEqual(row.source_data['position'],'Электромонтажник');self.assertEqual(row.source_data['construction_site'],'КТП')
        self.assertEqual(row.source_data['birth_date'],'1990-02-03');self.assertEqual(row.source_data['base_city'],'Уфа')
        self.assertEqual(row.responsible_hr,specialist);self.assertEqual(row.source_data['responsible_hr'],'Петрова')
        self.assertTrue(row.ready_for_arrival);self.assertEqual(row.ready_for_arrival_on.isoformat(),'2026-11-20')
        self.assertTrue(row.manager_approved);self.assertTrue(row.security_approved);self.assertTrue(row.medical_exam_passed)
        self.assertTrue(row.pass_documents_sent);self.assertTrue(row.pass_ready);self.assertEqual(row.stage,'NEW')
        page=self.client.get(reverse('personnel:recruitment_pool'))
        self.assertContains(page,'Электромонтажник');self.assertContains(page,'Все данные кандидата')
        duplicate=self.client.post(reverse('personnel:recruitment_pool_create'),{
            'full_name':'  ручной   кандидат ','phone':'8 (999) 000-11-22','stage':'NEW','notes':'Повтор'})
        self.assertEqual(duplicate.status_code,200);self.assertContains(duplicate,'Найден повторяющийся кандидат')
        self.assertContains(duplicate,'перейти к созданной');self.assertContains(duplicate,'Всё равно завершить создание новой')
        self.assertEqual(TalentPoolCandidate.objects.filter(company=self.company).count(),1)

        created_anyway=self.client.post(reverse('personnel:recruitment_pool_create'),{
            'full_name':'Ручной Кандидат','position':position.pk,'construction_object':self.obj.pk,
            'phone':'+7 999 000 11 22','stage':'NEW','notes':'Отдельная карточка','duplicate_action':'create_anyway'})
        self.assertRedirects(created_anyway,reverse('personnel:recruitment_pool'),fetch_redirect_response=False)
        duplicates=list(TalentPoolCandidate.objects.filter(company=self.company).order_by('pk'))
        self.assertEqual(len(duplicates),2)
        bank=self.client.get(reverse('personnel:recruitment_list'))
        self.assertContains(bank,'Найден дубль по ФИО и телефону');self.assertContains(bank,'Объединить')

        request_row=self.row()
        application=RecruitmentCandidate.objects.create(company=self.company,request=request_row,pool_candidate=duplicates[1],
            full_name=duplicates[1].full_name,phone=duplicates[1].phone,created_by=self.recruiter)
        TalentPoolStageEvent.objects.create(company=self.company,candidate=duplicates[1],from_stage='NEW',to_stage='NEW',
            actor=self.recruiter,note='История дубля')
        merged=self.client.post(reverse('personnel:recruitment_candidate_merge',args=[duplicates[1].pk]),{
            'target':duplicates[0].pk})
        self.assertRedirects(merged,reverse('personnel:recruitment_pool'),fetch_redirect_response=False)
        self.assertFalse(TalentPoolCandidate.objects.filter(pk=duplicates[1].pk).exists())
        application.refresh_from_db();self.assertEqual(application.pool_candidate_id,duplicates[0].pk)
        primary=TalentPoolCandidate.objects.get(pk=duplicates[0].pk)
        self.assertIn(duplicates[1].pk,[item['id'] for item in primary.source_data['merged_candidates']])
        self.assertTrue(primary.stage_events.filter(note='История дубля').exists())

    def test_recruitment_specialist_directory_navigation_crud_and_scope(self):
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        self.recruiter.last_login=timezone.make_aware(datetime(2026,12,9,8,15),timezone.get_current_timezone())
        self.recruiter.last_seen_at=timezone.now()
        self.recruiter.save(update_fields=['last_login','last_seen_at'])
        existing=RecruitmentSpecialist.objects.create(company=self.company,name='Дарина Н.',user=self.recruiter)
        foreign=RecruitmentSpecialist.objects.create(company=self.other,name='Чужой рекрутер',user=self.foreign)
        candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Кандидат рекрутера',position=self.position,
            construction_object=self.obj,responsible_hr=existing,created_by=self.recruiter,source_data={'responsible_hr':'Дарина Н.'})
        url=reverse('personnel:recruitment_specialists')
        self.client.force_login(self.hr_head)
        bank=self.client.get(reverse('personnel:recruitment_list'))
        sidebar=bank.content.decode().split('<aside class="sidebar"',1)[1].split('</aside>',1)[0]
        self.assertEqual(sidebar.count(f'href="{url}"'),2)
        page=self.client.get(url)
        self.assertContains(page,'Справочник рекрутеров');self.assertContains(page,'Дарина Н.')
        self.assertContains(page,'Присутствие');self.assertContains(page,'Последний вход')
        self.assertContains(page,'Онлайн');self.assertContains(page,'09.12.2026 08:15')
        self.assertContains(page,self.recruiter.username);self.assertNotContains(page,foreign.name)
        User.objects.filter(pk=self.recruiter.pk).update(last_seen_at=timezone.now()-timedelta(minutes=6))
        self.assertContains(self.client.get(url),'Не онлайн')
        self.assertContains(page,reverse('personnel:recruitment_specialist_delete',args=[existing.pk]));self.assertContains(page,'Удалить')
        create=reverse('personnel:recruitment_specialist_create')
        create_page=self.client.get(create)
        self.assertContains(create_page,self.recruitment_head.username)
        self.assertContains(create_page,'руководителем банка сотрудников')
        response=self.client.post(create,{'name':'Новый рекрутер','user':self.recruiter2.pk,'is_active':'on'})
        self.assertRedirects(response,url)
        saved=RecruitmentSpecialist.objects.get(company=self.company,name='Новый рекрутер')
        self.assertEqual(saved.user,self.recruiter2);self.assertTrue(saved.is_active)
        duplicate=self.client.post(create,{'name':'  новый   РЕКРУТЕР ','user':'','is_active':'on'})
        self.assertEqual(duplicate.status_code,200);self.assertContains(duplicate,'Такой рекрутер уже есть в справочнике.')
        invalid=self.client.post(create,{'name':'2026-02-12','user':'','is_active':'on'})
        self.assertEqual(invalid.status_code,200);self.assertContains(invalid,'Укажите корректное ФИО или краткое имя HR.')
        edit=reverse('personnel:recruitment_specialist_edit',args=[existing.pk])
        self.assertRedirects(self.client.post(edit,{'name':'Дарина Николаевна','user':self.recruiter.pk}),url)
        existing.refresh_from_db();self.assertEqual(existing.name,'Дарина Николаевна');self.assertFalse(existing.is_active)
        self.assertEqual(self.client.get(reverse('personnel:recruitment_specialist_edit',args=[foreign.pk])).status_code,404)
        delete=reverse('personnel:recruitment_specialist_delete',args=[existing.pk])
        self.assertEqual(self.client.get(delete).status_code,405)
        self.assertRedirects(self.client.post(delete),url)
        existing.refresh_from_db();self.assertFalse(existing.is_active)
        candidate.refresh_from_db();self.assertEqual(candidate.responsible_hr_id,existing.pk);self.assertEqual(candidate.source_data['responsible_hr'],'Дарина Н.')
        self.assertTrue(User.objects.filter(pk=self.recruiter.pk).exists())
        self.assertEqual(self.client.post(reverse('personnel:recruitment_specialist_delete',args=[foreign.pk])).status_code,404)
        self.client.force_login(self.recruiter)
        readonly=self.client.get(url)
        self.assertEqual(readonly.status_code,200);self.assertNotContains(readonly,'Добавить рекрутера');self.assertNotContains(readonly,'Удалить')
        self.assertEqual(self.client.post(create,{'name':'Нельзя добавить','is_active':'on'}).status_code,403)
        self.assertEqual(self.client.post(reverse('personnel:recruitment_specialist_delete',args=[saved.pk])).status_code,403)

    def test_recruitment_specialists_support_company_scoped_bulk_selection_and_delete(self):
        from .models import RecruitmentSpecialist,TalentPoolCandidate
        first=RecruitmentSpecialist.objects.create(company=self.company,name='Первый рекрутер',user=self.recruiter)
        second=RecruitmentSpecialist.objects.create(company=self.company,name='Второй рекрутер',user=self.recruiter2)
        foreign=RecruitmentSpecialist.objects.create(company=self.other,name='Чужой рекрутер',user=self.foreign)
        first_candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Первый кандидат',
            responsible_hr=first,created_by=self.recruiter)
        second_candidate=TalentPoolCandidate.objects.create(company=self.company,full_name='Второй кандидат',
            responsible_hr=second,created_by=self.recruiter)
        url=reverse('personnel:recruitment_specialists')
        bulk_url=reverse('personnel:recruitment_specialist_bulk_delete')
        self.client.force_login(self.hr_head)
        page=self.client.get(url)
        self.assertContains(page,'select-all-specialists',html=False)
        self.assertContains(page,'class="form-check-input specialist-selection"',count=2,html=False)
        self.assertContains(page,'Удалить неиспользуемых')
        self.assertEqual(self.client.get(bulk_url).status_code,405)
        self.assertEqual(self.client.post(bulk_url,{'selected':[first.pk,foreign.pk]}).status_code,403)
        self.assertTrue(RecruitmentSpecialist.objects.filter(pk=first.pk).exists())
        response=self.client.post(bulk_url,{'selected':[first.pk,second.pk]})
        self.assertRedirects(response,url)
        self.assertEqual(RecruitmentSpecialist.objects.filter(pk__in=[first.pk,second.pk],is_active=False).count(),2)
        first_candidate.refresh_from_db();second_candidate.refresh_from_db()
        self.assertEqual(first_candidate.responsible_hr_id,first.pk);self.assertEqual(second_candidate.responsible_hr_id,second.pk)
        self.assertEqual(User.objects.filter(pk__in=[self.recruiter.pk,self.recruiter2.pk]).count(),2)
        self.client.force_login(self.recruiter)
        self.assertEqual(self.client.post(bulk_url,{'selected':[foreign.pk]}).status_code,403)

    def test_pool_confirmation_flags_require_dates_and_can_add_base_city(self):
        from .models import TalentPoolCandidate
        pool=TalentPoolCandidate.objects.create(company=self.company,full_name='Проверка дат',stage='SCREENING',
            created_by=self.recruiter,position=self.position,construction_object=self.obj)
        self.client.force_login(self.recruiter);url=reverse('personnel:recruitment_pool_edit',args=[pool.pk])
        response=self.client.post(url,{'full_name':pool.full_name,'stage':'SCREENING','position':self.position.pk,
            'construction_object':self.obj.pk,'new_base_city':'Норильск','ready_for_arrival':'1','phone':'','notes':''})
        self.assertEqual(response.status_code,200);self.assertContains(response,'Укажите дату подтверждения.')
        response=self.client.post(url,{'full_name':pool.full_name,'stage':'SCREENING','position':self.position.pk,
            'construction_object':self.obj.pk,'new_base_city':'Норильск','ready_for_arrival':'1',
            'ready_for_arrival_on':'2026-11-20','phone':'','notes':''})
        self.assertRedirects(response,reverse('personnel:recruitment_pool'),fetch_redirect_response=False)
        pool.refresh_from_db();self.assertEqual(pool.base_city.name,'Норильск');self.assertTrue(pool.ready_for_arrival)

    def test_dudinka_arrival_is_read_from_ticket_then_actual_movement(self):
        candidate=self.candidate(status='READY',ready_on=self.day);prep=service.handoff(self.recruiter,candidate.pk,candidate.revision)
        prep=service.prepare_arrival(self.dispatch,prep.pk,prep.revision,self.arrival_values(),workflow=True)
        movement=prep.movement_request;movement.tickets_ready=True;movement.movement_date=self.day
        movement.save(update_fields=['tickets_ready','movement_date','updated_at'])
        pool=type(candidate.pool_candidate).objects.get(pk=candidate.pool_candidate_id)
        self.assertEqual(pool.dudinka_arrival,{'date':self.day,'actual':False})
        movement.hub_arrived_on=self.day+timedelta(days=1);movement.save(update_fields=['hub_arrived_on','updated_at'])
        pool=type(pool).objects.get(pk=pool.pk)
        self.assertEqual(pool.dudinka_arrival,{'date':self.day+timedelta(days=1),'actual':True})
        self.client.force_login(self.recruiter)
        card=self.client.get(reverse('personnel:recruitment_candidate_card',args=[pool.pk]))
        self.assertContains(card,'факт')
    def test_rejected_candidate_can_return_to_any_funnel_stage(self):
        from .models import TalentPoolCandidate,TalentPoolStageEvent
        from .recruitment_forms import CandidateForm
        pool=TalentPoolCandidate.objects.create(company=self.company,full_name='Вернувшийся Кандидат',phone='89995554433',
            stage='REJECTED',is_active=False,created_by=self.recruiter)
        self.client.force_login(self.recruiter)
        response=self.client.post(reverse('personnel:recruitment_pool_edit',args=[pool.pk]),{
            'full_name':pool.full_name,'phone':pool.phone,'stage':'SCREENING','stage_reason':'Рассматриваем повторно',
            'position':self.position.pk,'construction_object':self.obj.pk,'notes':''})
        self.assertRedirects(response,reverse('personnel:recruitment_pool'),fetch_redirect_response=False)
        pool.refresh_from_db();self.assertEqual(pool.stage,'SCREENING');self.assertTrue(pool.is_active)
        event=TalentPoolStageEvent.objects.get(candidate=pool)
        self.assertEqual((event.from_stage,event.to_stage),('REJECTED','SCREENING'));self.assertEqual(event.actor,self.recruiter)
        self.assertEqual(event.note,'Рассматриваем повторно')
        vacancy=self.row();service.assign_request(self.hr_head,vacancy.pk,self.recruiter,vacancy.revision)
        self.assertIn(pool,CandidateForm(company=self.company,request_row=vacancy).fields['pool_candidate'].queryset)
        card=self.client.get(reverse('personnel:recruitment_candidate_card',args=[pool.pk]))
        self.assertContains(card,'Отказ работодателя → На рассмотрении');self.assertContains(card,'Рассматриваем повторно')
    def test_rejected_application_can_be_moved_back_to_review(self):
        candidate=self.candidate(status='REJECTED',ready_on=None)
        pool=candidate.pool_candidate;pool.refresh_from_db();self.assertFalse(pool.is_active)
        updated=service.save_candidate(self.recruiter,candidate.request_id,{
            'pool_candidate':pool,'full_name':candidate.full_name,'phone':candidate.phone,'status':'HR_INTERVIEW',
            'ready_on':None,'notes':'Повторное собеседование'},candidate.pk,candidate.revision)
        pool.refresh_from_db();self.assertEqual(updated.status,'HR_INTERVIEW');self.assertEqual(pool.stage,'HR_INTERVIEW')
        self.assertTrue(pool.is_active)
