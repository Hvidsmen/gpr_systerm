from calendar import monthrange
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from importlib import import_module
import json
from unittest.mock import patch
from django.apps import apps as django_apps
from django.core.exceptions import PermissionDenied,ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from apps.accounts.models import User,Role
from apps.works.models import ComplexObject,ProjectWork,WorkPrice
from . import test_estimate_review as fixtures,estimate_review as service
from .models import WorkMonthAllocation,WorkTask
from .independent_smg import create
from .daily_schedule_table import add_work_branch
from .preparation import handoff


def prepare_future(test):
    test.prepare()
    month=(timezone.localdate().replace(day=1)+timedelta(days=32)).replace(day=1)
    end=month.replace(day=monthrange(month.year,month.month)[1])
    type(test.version.workspace).objects.filter(pk=test.version.workspace_id).update(start_date=month,end_date=end)
    type(test.version).objects.filter(pk=test.version.pk).update(start_date=month,end_date=end)
    test.version.refresh_from_db()
    test.version.work_allocations.filter(month=fixtures.fixtures.JAN).update(month=month)
    test.day=month
    test.second=ProjectWork.objects.create(company=test.company,section=test.simple.section,name='Вторая работа',unit=test.simple.unit,unit_price=20,load_profile=test.simple.load_profile)
    WorkMonthAllocation.objects.create(company=test.company,version=test.version,work=test.second,month=month,quantity=10)


class PriceReviewBatchTests(TestCase):
    setUpTestData=classmethod(fixtures.EstimateReviewTests.setUpTestData.__func__)
    create=fixtures.EstimateReviewTests.create
    prepare=fixtures.EstimateReviewTests.prepare

    def setUp(self):
        prepare_future(self)
        self.url=reverse('planning:estimate_review_detail',args=[self.task.pk])
        self.client.force_login(self.estimator)

    def data(self,changes=None):
        return {'action':'save_prices','effective_from':str(self.day),'reason':'Согласованная расценка','snapshot':service.price_edit_token(self.estimator,self.task),'changes':json.dumps(changes or [{'work_id':self.simple.pk,'price':'12.50'},{'work_id':self.second.pk,'price':'25'}])}

    def test_batch_saves_prices_without_names_or_plan_changes_and_returns_live_state(self):
        allocations=list(self.version.work_allocations.values());name=self.simple.name
        response=self.client.post(self.url,self.data(),HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200,response.content)
        result=response.json();self.assertTrue(result['ok']);self.assertEqual(len(result['review']['rows']),2)
        self.assertEqual({row['price'] for row in result['review']['rows']},{'12.50','25.00'})
        self.assertTrue(result['review']['snapshot'])
        self.simple.refresh_from_db();self.assertEqual(self.simple.name,name)
        self.assertEqual(list(self.version.work_allocations.values()),allocations)
        self.assertEqual(WorkPrice.objects.filter(work__in=[self.simple,self.second],effective_from=self.day).count(),2)
        result=self.client.post(self.url,{'action':'bulk_approve','selected':[self.simple.pk,self.second.pk]},HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()
        self.assertEqual(result['review']['checked'],2)
        result=self.client.post(self.url,{'action':'approve'},HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()
        self.assertEqual(result['review']['task_status'],'APPROVED');self.assertFalse(result['review']['can_review'])

    def test_price_form_remains_valid_after_being_open_overnight(self):
        token=service.price_edit_token(self.estimator,self.task)
        with patch('django.core.signing.time.time',return_value=timezone.now().timestamp()+24*3600):
            response=self.client.post(self.url,{
                **self.data([{'work_id':self.simple.pk,'price':'12.50'}]),
                'snapshot':token,
            },HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200,response.content)
        self.assertTrue(response.json()['ok'])
        self.assertEqual(WorkPrice.objects.filter(
            work=self.simple,effective_from=self.day).latest('pk').price,Decimal('12.50'))

    def test_estimator_can_set_period_start_price_after_period_has_started(self):
        with patch('apps.works.prices.timezone.localdate',return_value=self.day+timedelta(days=8)):
            response=self.client.post(self.url,self.data([
                {'work_id':self.simple.pk,'price':'12.50'},
            ]),HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200,response.content)
        entry=WorkPrice.objects.filter(work=self.simple,effective_from=self.day).latest('pk')
        self.assertEqual((entry.price,entry.reason),(Decimal('12.50'),'Согласованная расценка'))

    def test_estimator_head_can_save_prices_in_assigned_estimators_review(self):
        self.client.force_login(self.estimator_head)
        payload=self.data([{'work_id':self.simple.pk,'price':'18.75'}])
        payload['snapshot']=service.price_edit_token(self.estimator_head,self.task)
        response=self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200,response.content)
        self.assertTrue(response.json()['ok'])
        self.assertEqual(WorkPrice.objects.filter(work=self.simple,effective_from=self.day).latest('pk').price,Decimal('18.75'))

    def test_open_review_can_refresh_a_price_changed_in_another_tab(self):
        from apps.works.prices import change_price
        change_price(self.planner,self.simple.pk,Decimal('3269.35'),self.day,'Цена изменена в справочнике')

        response=self.client.get(self.url,{'live':'1'},HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200)
        row=next(row for row in response.json()['review']['rows'] if row['id']==self.simple.pk)
        self.assertEqual(row['price'],'3269.35')
        self.assertEqual(row['history'][-1]['reason'],'Цена изменена в справочнике')
        page=self.client.get(self.url)
        self.assertContains(page,'Цена для плана')

    def test_previously_set_catalogue_price_replaces_stale_initial_zero_in_review(self):
        self.simple.price_history.update(price=0)
        ProjectWork.objects.filter(pk=self.simple.pk).update(unit_price=Decimal('3269.35'))
        self.simple.refresh_from_db()

        response=self.client.get(self.url)
        self.assertContains(response,'value="3269.35"')
        self.assertContains(response,'ранее установленная цена справочника')
        service.review_work(self.estimator,self.task,self.simple.pk,True)

        self.simple.refresh_from_db()
        self.assertEqual(self.simple.unit_price,Decimal('3269.35'))
        self.assertEqual(service.price_for_review(self.simple,self.day)[0],Decimal('3269.35'))
        self.assertTrue(self.simple.price_history.filter(
            price=Decimal('3269.35'),reason='Восстановлено из ранее установленной цены справочника').exists())

    def test_price_from_current_revision_is_shown_and_copied_to_planned_revision(self):
        self.simple.price_history.update(price=0)
        ProjectWork.objects.filter(pk=self.simple.pk).update(unit_price=0,is_legacy_structure=False)
        current=ProjectWork.objects.create(
            company=self.company,section=self.simple.section,name=self.simple.name,
            unit=self.simple.unit,unit_price=Decimal('3269.35'),load_profile=self.simple.load_profile)
        self.simple.refresh_from_db()

        response=self.client.get(self.url)
        self.assertContains(response,'value="3269.35"')
        self.assertContains(response,f'текущей редакции справочника №{current.pk}')
        service.review_work(self.estimator,self.task,self.simple.pk,True)

        self.simple.refresh_from_db();current.refresh_from_db()
        self.assertEqual(self.simple.unit_price,Decimal('3269.35'))
        self.assertEqual(current.unit_price,Decimal('3269.35'))
        self.assertTrue(self.simple.price_history.filter(
            price=Decimal('3269.35'),reason__contains=f'№{current.pk}').exists())

    def test_visible_catalogue_price_is_used_even_when_its_history_starts_later(self):
        later=self.day+timedelta(days=3)
        self.simple.price_history.update(price=0)
        WorkPrice.objects.create(company=self.company,work=self.simple,
            price=Decimal('3269.35'),effective_from=later,created_by=self.planner,
            reason='Установленная цена справочника')
        ProjectWork.objects.filter(pk=self.simple.pk).update(unit_price=Decimal('3269.35'))
        self.simple.refresh_from_db()

        response=self.client.get(self.url)
        self.assertContains(response,'value="3269.35"')
        self.assertContains(response,'Цена для плана')

    def test_mass_price_recovery_uses_saved_plan_snapshot_and_repairs_history(self):
        self.simple.price_history.update(price=0)
        ProjectWork.objects.filter(pk=self.simple.pk).update(unit_price=0)
        type(self.version).objects.filter(pk=self.version.pk).update(snapshot={'works':[{
            'id':self.simple.pk,'unit_price':'3269.35','revenue_prices':[],
        }]})

        migration=import_module('apps.planning.migrations.0065_restore_catalogue_prices')
        migration.restore_prices(django_apps,None)

        self.simple.refresh_from_db()
        self.assertEqual(self.simple.unit_price,Decimal('3269.35'))
        self.assertTrue(self.simple.price_history.filter(
            price=Decimal('3269.35'),reason__contains='Восстановление цены').exists())

    def test_mass_price_recovery_respects_a_later_explicit_zero(self):
        self.simple.price_history.update(price=0)
        WorkPrice.objects.create(company=self.company,work=self.simple,price=0,
            effective_from=timezone.localdate(),created_by=self.planner,reason='Цена явно снята')
        ProjectWork.objects.filter(pk=self.simple.pk).update(unit_price=0)
        type(self.version).objects.filter(pk=self.version.pk).update(snapshot={'works':[{
            'id':self.simple.pk,'unit_price':'3269.35','revenue_prices':[],
        }]})

        migration=import_module('apps.planning.migrations.0065_restore_catalogue_prices')
        migration.restore_prices(django_apps,None)

        self.simple.refresh_from_db()
        self.assertEqual(self.simple.unit_price,0)

    def test_confirmed_uza_price_is_restored_without_a_surviving_source(self):
        complex_object=ComplexObject.objects.create(
            company=self.company,construction_object=self.obj,
            section=self.simple.section,name='УЗА 26')
        work=ProjectWork.objects.create(
            company=self.company,section=self.simple.section,
            complex_object=complex_object,kind='COMPOSITE',unit='точка',unit_price=0,
            name='Расключение кабельных линий на УЗА (в том числе сборка шкафов и прокладка линий внутри КТПЛП)')

        migration=import_module('apps.planning.migrations.0066_restore_confirmed_uza_price')
        migration.restore_confirmed_price(django_apps,None)

        work.refresh_from_db()
        self.assertEqual(work.unit_price,Decimal('3269.35'))
        self.assertTrue(work.price_history.filter(
            price=Decimal('3269.35'),reason__contains='подтверждённой ранее цены').exists())

    def test_remaining_prices_are_restored_from_estimator_change_events(self):
        self.second.price_history.update(price=0)
        ProjectWork.objects.filter(pk=self.second.pk).update(unit_price=0)
        event_model=django_apps.get_model('planning','EstimateReviewEvent')
        event_model.objects.create(
            company=self.company,task=self.task,actor=self.estimator,action='CHANGE',
            details={'work':self.second.pk,'price':{
                'price':'777.25','effective_from':self.day.isoformat(),
            }})

        migration=import_module('apps.planning.migrations.0066_restore_confirmed_uza_price')
        migration.restore_confirmed_price(django_apps,None)

        self.second.refresh_from_db()
        self.assertEqual(self.second.unit_price,Decimal('777.25'))

    def test_all_zero_prices_can_be_restored_from_unchanged_test_database_rows(self):
        self.second.price_history.update(price=0)
        ProjectWork.objects.filter(pk=self.second.pk).update(unit_price=0)
        row=(self.second.pk,self.second.company_id,self.second.section_id,
             self.second.complex_object_id,self.second.name,self.second.kind,
             self.second.unit,Decimal('845.70'))

        migration=import_module('apps.planning.migrations.0067_restore_prices_from_test_database')
        restored=migration.restore_rows(django_apps,[row])

        self.second.refresh_from_db()
        self.assertEqual(restored,1)
        self.assertEqual(self.second.unit_price,Decimal('845.70'))
        self.assertTrue(self.second.price_history.filter(
            price=Decimal('845.70'),reason__contains='YDS_PORTAL_TEST').exists())

    def test_one_invalid_row_or_missing_basis_saves_nothing(self):
        before=WorkPrice.objects.count()
        payload=self.data([{'work_id':self.simple.pk,'price':'12'},{'work_id':self.second.pk,'price':'-1'}])
        response=self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,400);self.assertIn(str(self.second.pk),response.json()['errors'])
        self.assertEqual(WorkPrice.objects.count(),before)
        payload=self.data();payload['reason']='';payload['effective_from']=''
        result=self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(result.status_code,400);self.assertIn('reason',result.json()['errors']);self.assertIn('effective_from',result.json()['errors'])
        self.assertEqual(WorkPrice.objects.count(),before)

    def test_late_price_validation_error_rolls_back_earlier_rows(self):
        old=self.day-timedelta(days=60)
        WorkPrice.objects.create(company=self.company,work=self.simple,price=10,effective_from=old,created_by=self.planner,reason='Старая цена')
        before=WorkPrice.objects.count();payload=self.data();payload['effective_from']=str(old)
        response=self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,400);self.assertEqual(WorkPrice.objects.count(),before)
        self.task.refresh_from_db();self.assertEqual(self.task.status,'OPEN')

    def test_stale_and_other_actor_tokens_do_not_overwrite_prices(self):
        payload=self.data();self.second.name='Изменена в другой вкладке';self.second.save()
        response=self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,409);self.assertTrue(response.json()['retry'])
        self.assertTrue(response.json()['snapshot']);self.assertIn('ещё раз',response.json()['message'])
        self.assertFalse(WorkPrice.objects.filter(work=self.simple,effective_from=self.day).exists())
        # An already open page may still carry the old signed snapshot.  The
        # second explicit click must save its visible values without a reload.
        response=self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,200,response.content)
        self.assertEqual(WorkPrice.objects.filter(
            work=self.simple,effective_from=self.day).latest('pk').price,Decimal('12.50'))
        other=User.objects.create_user(username='price-batch-admin',company=self.company,role=Role.objects.get(code='ADMIN'))
        payload=self.data();payload['snapshot']=service.price_edit_token(other,self.task)
        self.assertEqual(self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code,403)

    def test_conflict_retry_is_invalidated_by_another_concurrent_change(self):
        payload=self.data([{'work_id':self.simple.pk,'price':'12.50'}])
        self.second.name='Первое изменение';self.second.save()
        self.assertEqual(self.client.post(
            self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code,409)
        self.second.name='Второе изменение';self.second.save()
        response=self.client.post(self.url,payload,HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code,409)
        self.assertFalse(WorkPrice.objects.filter(work=self.simple,effective_from=self.day).exists())

    def test_only_price_actions_are_exposed_and_structural_posts_and_services_are_denied(self):
        page=self.client.get(self.url);self.assertContains(page,'data-review-price-input');self.assertContains(page,'Сохранить цены')
        for forbidden in ['Изменить название','Добавить работу в составе','Заменить дубль','composite_setup','recommended_work']:
            self.assertNotContains(page,forbidden)
        before=list(self.version.work_allocations.values())
        for action in ['item','replace','bulk_merge','composite_setup','composite_confirm']:
            self.assertEqual(self.client.post(self.url,{'action':action,'work_id':self.simple.pk}).status_code,403)
        self.assertEqual(self.client.post(self.url,{'action':'change','work_id':self.simple.pk,'name':'Подмена','price':12,'effective_from':str(self.day),'reason':'Тест'}).status_code,403)
        for call in [lambda:service.change(self.estimator,self.task,self.simple.pk,name='Подмена'),lambda:service.change(self.estimator,self.task,self.simple.pk,item_data={'name':'Подмена'}),lambda:service.replace_work(self.estimator,self.task,self.simple.pk,self.second.pk),lambda:service.merge_duplicates(self.estimator,self.task,[self.simple.pk,self.second.pk],self.simple.pk),lambda:service.merge_composite(self.estimator,self.task,[self.simple.pk,self.second.pk],{})]:
            with self.assertRaises(PermissionDenied):call()
        self.assertEqual(list(self.version.work_allocations.values()),before)

    def test_smg_confirmation_updates_prices_but_preserves_captured_work_structure(self):
        schedule=create(self.planner,self.obj,self.day,name='Проверка цены')
        entry=add_work_branch(self.planner,schedule,'package:'+str(self.simple.pk))[0]
        old_label=entry.label;old_metadata=deepcopy(entry.metadata);old_rows=[{k:v for k,v in row.items() if k!='value'} for row in entry.rows]
        handoff(self.planner,schedule,self.manager,self.estimator);task=schedule.estimate_reviews.order_by('-pk').first()
        service.change_prices(self.estimator,task,[{'work_id':self.simple.pk,'price':'30'}],effective_from=self.day,reason='Цена СМГ',snapshot=service.price_edit_token(self.estimator,task))
        service.review_work(self.estimator,task,self.simple.pk,True);service.finish(self.estimator,task,True)
        entry.refresh_from_db();task.refresh_from_db()
        self.assertEqual(entry.label,old_label)
        self.assertEqual({k:v for k,v in entry.metadata.items() if k not in {'unit_price','revenue_prices'}},{k:v for k,v in old_metadata.items() if k not in {'unit_price','revenue_prices'}})
        self.assertEqual([{k:v for k,v in row.items() if k!='value'} for row in entry.rows],old_rows)
        work=self.simple;self.assertEqual(task.decisions[str(work.pk)]['signature'],service.decision_signature(work,schedule))
