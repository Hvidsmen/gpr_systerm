from datetime import date, timedelta

from django.test import TestCase

from apps.accounts.models import Company, Role, User
from apps.projects.models import ConstructionObject, Project

from .models import DailySchedule, WorkTask
from .task_services import generate_daily


class ProductionDailyScheduleTests(TestCase):
    month = date(2026, 12, 1)
    today = date(2026, 12, 21)

    @classmethod
    def setUpTestData(cls):
        cls.company = Company.objects.create(name='Подрядчик')
        project = Project.objects.create(company=cls.company, name='КТП')
        objects = ConstructionObject.objects
        cls.parent = objects.create(company=cls.company, project=project, name='КТП', code='KTP')
        cls.first = objects.create(company=cls.company, project=project, parent=cls.parent, name='КТП-1', code='KTP1')
        cls.second = objects.create(company=cls.company, project=project, parent=cls.parent, name='КТП-2', code='KTP2')
        cls.dispatcher = cls.make_user('DISPATCHER')
        cls.dispatcher.assigned_objects.add(cls.parent, cls.first, cls.second)

    @classmethod
    def make_user(cls, code):
        return User.objects.create_user(username=code, company=cls.company, role=Role.objects.get(code=code))

    def schedule(self, obj, month=None, status='APPLIED', archived=False):
        return DailySchedule.objects.create(
            company=self.company, construction_object=obj, created_by=self.dispatcher,
            month=month or self.month, revision=1, status=status, is_archived=archived,
        )

    def test_only_main_objects_with_their_own_applied_schedule_get_one_task_each(self):
        self.schedule(self.first)
        self.schedule(self.second)
        extra = ConstructionObject.objects.create(
            company=self.company, project=self.parent.project, name='Дополнительный', code='EXTRA',
        )
        self.dispatcher.production_additional_objects.add(extra)
        self.schedule(extra)

        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 2)
        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 0)
        tasks = WorkTask.objects.filter(assigned_to=self.dispatcher, kind='FACT')
        day = self.today - timedelta(days=1)
        self.assertCountEqual(
            tasks.values_list('construction_object_id', 'fact_date', 'status'),
            [(self.first.pk, day, 'OPEN'), (self.second.pk, day, 'OPEN')],
        )

    def test_draft_approved_and_archived_schedules_do_not_trigger_tasks(self):
        self.schedule(self.parent, status='DRAFT')
        self.schedule(self.first, status='APPROVED')
        self.schedule(self.second, archived=True)

        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 0)
        self.assertFalse(WorkTask.objects.filter(assigned_to=self.dispatcher, kind='FACT').exists())

    def test_schedule_applied_after_first_run_creates_yesterdays_task_once(self):
        schedule = self.schedule(self.first, status='APPROVED')
        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 0)

        schedule.status = 'APPLIED'
        schedule.save(update_fields=['status'])
        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 1)
        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 0)
        task = WorkTask.objects.get(assigned_to=self.dispatcher, kind='FACT')
        self.assertEqual(task.construction_object_id, self.first.pk)
        self.assertEqual(task.fact_date, self.today - timedelta(days=1))
        self.assertEqual(task.status, 'OPEN')

    def test_backlog_checks_each_fact_day_and_keeps_previous_month_open(self):
        self.schedule(self.first)
        self.schedule(self.second, month=date(2027, 1, 1))

        generate_daily(self.dispatcher, today=date(2026, 12, 31))
        generate_daily(self.dispatcher, today=date(2027, 1, 2))
        tasks = WorkTask.objects.filter(assigned_to=self.dispatcher, kind='FACT')
        self.assertCountEqual(
            tasks.values_list('construction_object_id', 'fact_date', 'status'),
            [
                (self.first.pk, date(2026, 12, 30), 'OPEN'),
                (self.first.pk, date(2026, 12, 31), 'OPEN'),
                (self.second.pk, date(2027, 1, 1), 'OPEN'),
            ],
        )

    def test_reapplying_schedule_for_yesterday_reuses_the_original_task(self):
        schedule = self.schedule(self.first)
        generate_daily(self.dispatcher, today=self.today)
        tasks = WorkTask.objects.filter(assigned_to=self.dispatcher, kind='FACT')
        original = tasks.get()
        schedule.status = 'ARCHIVED'
        schedule.save(update_fields=['status'])
        generate_daily(self.dispatcher, today=self.today)
        self.assertEqual(tasks.get().status, 'SUPERSEDED')

        schedule.status = 'APPLIED'
        schedule.save(update_fields=['status'])
        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 1)
        self.assertEqual(generate_daily(self.dispatcher, today=self.today), 0)
        reopened = tasks.get()
        self.assertEqual(reopened.pk, original.pk)
        self.assertEqual(reopened.status, 'OPEN')

    def test_only_obsolete_open_daily_task_is_cancelled(self):
        schedule = self.schedule(self.parent)
        generate_daily(self.dispatcher, today=self.today - timedelta(days=1))
        tasks = WorkTask.objects.filter(assigned_to=self.dispatcher, construction_object=self.parent)
        completed = tasks.get(kind='FACT')
        completed.status = 'DONE'
        completed.save(update_fields=['status'])
        generate_daily(self.dispatcher, today=self.today)
        obsolete = tasks.get(kind='FACT', status='OPEN')
        manual = WorkTask.objects.create(
            company=self.company, construction_object=self.parent, assigned_to=self.dispatcher,
            title='Сверить объёмы', kind='MANUAL', key='manual:volumes', fact_date=obsolete.fact_date,
        )

        schedule.status = 'ARCHIVED'
        schedule.save(update_fields=['status'])
        generate_daily(self.dispatcher, today=self.today)
        self.assertEqual(
            dict(tasks.values_list('pk', 'status')),
            {completed.pk: 'DONE', obsolete.pk: 'SUPERSEDED', manual.pk: 'OPEN'},
        )

    def test_other_dispatchers_still_receive_tasks_without_schedules(self):
        for code in ('PERSONNEL_DISPATCHER', 'MECHANIZATION_DISPATCHER', 'ALL_FACT_DISPATCHER'):
            with self.subTest(role=code):
                user = self.make_user(code)
                user.assigned_objects.add(self.parent)
                self.assertEqual(generate_daily(user, today=self.today), 1)
                task = WorkTask.objects.get(assigned_to=user, kind='FACT', status='OPEN')
                self.assertEqual(task.construction_object_id, self.parent.pk)
