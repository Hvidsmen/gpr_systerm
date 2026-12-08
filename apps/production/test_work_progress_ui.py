from datetime import timedelta,date
from decimal import Decimal
from django.test import TestCase
from . import test_work_entry_ui as fixtures
from .work_entry_ui import plan_before
from .models import DailyFact
from apps.planning.models import DailySchedule,DailyScheduleEntry

class WorkProgressIndicatorsTests(TestCase):
    setUpTestData=classmethod(fixtures.WorkEntryPresentationTests.setUpTestData.__func__)
    setUp=fixtures.WorkEntryPresentationTests.setUp
    page=fixtures.WorkEntryPresentationTests.page
    def test_month_to_date_excludes_previous_month_selected_day_and_draft(self):
        previous=(self.day.replace(day=1)-timedelta(days=1)).replace(day=1)
        for revision,status,qty in [(1,'ARCHIVED',100),(2,'APPLIED',200),(3,'DRAFT',900)]:
            schedule=DailySchedule.objects.create(company=self.company,construction_object=self.obj,month=previous,revision=revision,status=status,created_by=self.users['ADMIN'])
            DailyScheduleEntry.objects.create(schedule=schedule,key='work:'+str(self.work.pk),kind='work',label=self.work.name,metadata={'id':self.work.pk},rows=[{'date':str(previous),'item_id':None,'quantity':str(qty)}])
        selected=self.day.replace(day=15)
        current=self.schedule.entries.get(key='work:'+str(self.work.pk))
        current.rows=[{'date':str(selected.replace(day=1)),'item_id':None,'quantity':'20'}]
        current.save(update_fields=['rows'])
        DailyFact.objects.create(company=self.company,project_work=self.work,date=previous,actual_quantity=160)
        DailyFact.objects.create(company=self.company,project_work=self.work,date=selected.replace(day=1),actual_quantity=12)
        DailyFact.objects.create(company=self.company,project_work=self.work,date=selected,actual_quantity=999)
        totals=plan_before(self.obj,selected);self.assertEqual(totals[(self.work.pk,None)],20)
        response=self.page(selected);choice=next(c for c in response.context['production_work_choices'] if c['work']==self.work.pk and c['item'] is None)
        self.assertEqual(choice['display']['previous'],12);self.assertEqual(choice['display']['deviation'],Decimal('-40'))
        self.assertContains(response,'План до этой даты');self.assertContains(response,'progress-behind')
        self.assertContains(response,'Текущий месяц · выбранный день не включён')
        self.assertContains(response,'Предыдущие месяцы и входящий остаток не включаются')
