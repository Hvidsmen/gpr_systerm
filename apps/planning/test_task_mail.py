from django.core import mail
from django.test import TestCase,override_settings
from django.urls import reverse

from apps.accounts.approval_mail import queue_task as queue_approval
from apps.accounts.invitation_models import CompanyMailSettings,SentEmail
from apps.accounts.models import AccessGroup,ApprovalNotice,Company,Role,User
from .models import TaskEmailNotice,WorkTask


@override_settings(
    STAGING_MODE=False,
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    PORTAL_PUBLIC_URL='http://portal.example.org/',
)
class TaskEmailTests(TestCase):
    def setUp(self):
        self.company=Company.objects.create(name='Task email company')
        self.admin=User.objects.create_user(username='task-email-admin',company=self.company,
            role=Role.objects.get(code='ADMIN'),email='admin@example.org')
        self.assignee=User.objects.create_user(username='task-email-planner',company=self.company,
            first_name='Пётр',last_name='Планировщик',role=Role.objects.get(code='PLANNER'),
            email='planner@example.org')
        self.rmm=User.objects.create_user(username='task-email-rmm',company=self.company,
            first_name='Роман',last_name='Механик',role=Role.objects.get(code='RMM_SERVICE'),
            email='rmm@example.org')
        self.rmm_secondary=User.objects.create_user(username='task-email-rmm-secondary',company=self.company,
            role=Role.objects.get(code='PLANNER'),email='rmm-secondary@example.org')
        rmm_group=AccessGroup.objects.create(company=self.company,name='РММ по дополнительной роли',
            role=Role.objects.get(code='RMM_SERVICE'))
        self.rmm_secondary.access_groups.add(rmm_group)
        CompanyMailSettings.objects.create(company=self.company,host='smtp.example.org',port=25,
            security='NONE',from_email='portal@example.org',portal_url='http://portal.example.org/')

    def test_reassignment_only_delivers_current_pending_notice(self):
        from .task_mail import queue_task
        with self.captureOnCommitCallbacks(execute=True):
            task = WorkTask.objects.create(company=self.company, key='mail:resources:1', kind='RESOURCES',
                                           title='Ресурсы', assigned_to=self.assignee, created_by=self.admin)
            task.assigned_to = self.rmm
            task.save(update_fields=['assigned_to'])
            queue_task(task, repeat=True)
        self.assertEqual([letter.to for letter in mail.outbox], [[self.rmm.email]])
        self.assertEqual(TaskEmailNotice.objects.get(task=task).status, 'SENT')

    def test_each_new_task_is_emailed_to_assignee(self):
        with self.captureOnCommitCallbacks(execute=True):
            task=WorkTask.objects.create(company=self.company,key='mail:task:1',kind='MANUAL',
                title='Заполнить ресурсы плана',description='Добавьте технику и должности.',
                assigned_to=self.assignee,created_by=self.admin)
        notice=TaskEmailNotice.objects.get(task=task)
        self.assertEqual((notice.status,notice.delivered_to,notice.intended_user_id),
            ('SENT',[self.assignee.email],self.assignee.pk))
        self.assertEqual(len(mail.outbox),1)
        self.assertEqual(mail.outbox[0].to,[self.assignee.email])
        self.assertNotIn(self.admin.email,mail.outbox[0].to)
        self.assertIn('Планировщик Пётр',mail.outbox[0].body)
        self.assertIn('Добавьте технику и должности.',mail.outbox[0].body)
        self.assertIn(reverse('planning:task_detail',args=[task.pk]),mail.outbox[0].body)
        logged=SentEmail.objects.get(category='TASK')
        self.assertEqual((logged.status,logged.recipients,logged.intended_user_id),
            ('SENT',[self.assignee.email],self.assignee.pk))
        self.assertEqual((logged.subject,logged.text_body),(mail.outbox[0].subject,mail.outbox[0].body))
        self.assertEqual(logged.sender_email,'portal@example.org')
        self.assertIn('.portal-task@',logged.message_id)
        self.assertEqual(mail.outbox[0].extra_headers['Message-ID'],logged.message_id)
        self.client.force_login(self.admin)
        settings_page=self.client.get(reverse('accounts:approval_settings'))
        self.assertContains(settings_page,'Последние письма по заданиям')
        self.assertContains(settings_page,task.title)
        self.assertContains(settings_page,self.assignee.email)

        task.description='Уточнённое задание';task.save(update_fields=['description','updated_at'])
        self.assertEqual(TaskEmailNotice.objects.filter(task=task).count(),1)
        self.assertEqual(len(mail.outbox),1)

    def test_role_task_is_mailed_and_approval_uses_approval_letter_only(self):
        with self.captureOnCommitCallbacks(execute=True):
            role_task=WorkTask.objects.create(company=self.company,key='mail:role-task',kind='RESOURCES',
                title='Подготовить раздел РММ',target_role='RMM_SERVICE',created_by=self.admin)
        role_notice=TaskEmailNotice.objects.get(task=role_task)
        self.assertEqual(role_notice.status,'SENT')
        self.assertEqual(role_notice.delivered_to,[self.rmm.email,self.rmm_secondary.email])
        self.assertEqual([message.to for message in mail.outbox],[[self.rmm.email],[self.rmm_secondary.email]])
        self.assertIn('Служба РММ',mail.outbox[0].body)

        with self.captureOnCommitCallbacks(execute=True):
            approval=WorkTask.objects.create(company=self.company,key='mail:approval',kind='APPROVAL',
                title='Согласовать ГПР',target_role='PLANNER',assigned_to=self.assignee,
                created_by=self.admin)
            queue_approval(approval,'GPR','PROJECT',self.assignee)
        self.assertFalse(TaskEmailNotice.objects.filter(task=approval).exists())
        approval_notice=ApprovalNotice.objects.get(task_id=approval.pk)
        self.assertEqual((approval_notice.status,approval_notice.delivered_to),
            ('SENT',[self.assignee.email]))
        self.assertEqual(len(mail.outbox),3)
        self.assertTrue(mail.outbox[2].subject.startswith('Согласование:'))
        approval_log=SentEmail.objects.get(category='APPROVAL')
        self.assertEqual((approval_log.recipients,approval_log.intended_user_id),
            ([self.assignee.email],self.assignee.pk))

    def test_admin_can_resend_regular_task_email_from_task_card(self):
        with self.captureOnCommitCallbacks(execute=True):
            task=WorkTask.objects.create(company=self.company,key='mail:resend:regular',kind='MANUAL',
                title='Повторное письмо по заданию',description='Проверить повторную отправку.',
                assigned_to=self.assignee,created_by=self.admin)
        self.assertEqual(len(mail.outbox),1)
        self.client.force_login(self.admin)
        url=reverse('planning:task_detail',args=[task.pk])
        self.assertContains(self.client.get(url),'Повторно отправить письмо')
        with self.captureOnCommitCallbacks(execute=True):
            response=self.client.post(url,{'action':'resend_email'})
        self.assertRedirects(response,url)
        notice=TaskEmailNotice.objects.get(task=task)
        self.assertEqual((notice.status,notice.delivered_to),('SENT',[self.assignee.email]))
        self.assertEqual(len(mail.outbox),2)
        self.assertTrue(task.events.filter(action='Запрошена повторная отправка письма',actor=self.admin).exists())
        self.client.force_login(self.assignee)
        self.assertNotContains(self.client.get(url),'Повторно отправить письмо')
        self.assertEqual(self.client.post(url,{'action':'resend_email'}).status_code,403)
        self.assertEqual(len(mail.outbox),2)

    def test_admin_can_resend_current_approval_email_from_task_card(self):
        with self.captureOnCommitCallbacks(execute=True):
            task=WorkTask.objects.create(company=self.company,key='mail:resend:approval',kind='APPROVAL',
                title='Повторное согласование ГПР',target_role='HR_HEAD',assigned_to=self.assignee,
                created_by=self.admin)
            queue_approval(task,'GPR','HR',self.assignee)
        self.assertEqual(len(mail.outbox),1)
        self.client.force_login(self.admin)
        url=reverse('planning:task_detail',args=[task.pk])
        self.assertContains(self.client.get(url),'Повторно отправить письмо')
        with self.captureOnCommitCallbacks(execute=True):
            response=self.client.post(url,{'action':'resend_email'})
        self.assertRedirects(response,url)
        notice=ApprovalNotice.objects.get(task_id=task.pk)
        self.assertEqual((notice.status,notice.delivered_to),('SENT',[self.assignee.email]))
        self.assertEqual(len(mail.outbox),2)
        self.assertTrue(mail.outbox[-1].subject.startswith('Согласование:'))
