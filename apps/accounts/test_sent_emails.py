from django.test import TestCase
from django.urls import reverse

from .invitation_models import SentEmail
from .models import Company,Role,User


class SentEmailJournalTests(TestCase):
    def setUp(self):
        self.company=Company.objects.create(name='Mail journal company')
        self.other_company=Company.objects.create(name='Other mail journal company')
        self.admin=User.objects.create_user(username='mail-journal-admin',company=self.company,
            role=Role.objects.get(code='ADMIN'))
        self.planner=User.objects.create_user(username='mail-journal-planner',company=self.company,
            role=Role.objects.get(code='PLANNER'))
        self.url=reverse('accounts:sent_emails')
        self.templates_url=reverse('accounts:email_templates')
        self.email=SentEmail.objects.create(company=self.company,category='TASK',
            intended_user=self.planner,intended_name='Планировщик Пётр',intended_email='planner@example.org',
            recipients=['admin@example.org'],recipient_emails='admin@example.org',sender_email='portal@example.org',
            subject='Новое задание: заполнить ГПР',text_body='Полный текст письма о заполнении ГПР.',
            status='SENT',delivery_backend='SMTP',message_id='<portal-task-123@example.org>')
        SentEmail.objects.create(company=self.other_company,category='APPROVAL',
            recipients=['foreign@example.org'],recipient_emails='foreign@example.org',
            subject='Чужое письмо',text_body='Чужое содержание',status='SENT')

    def test_administrator_sees_company_mail_and_content(self):
        self.client.force_login(self.admin)
        response=self.client.get(self.url)
        self.assertContains(response,'Отправленные письма')
        self.assertContains(response,'admin@example.org')
        self.assertContains(response,'Планировщик Пётр')
        self.assertContains(response,'Новое задание: заполнить ГПР')
        self.assertContains(response,'Полный текст письма о заполнении ГПР.')
        self.assertContains(response,'Передано почтовому серверу')
        self.assertContains(response,'SMTP принял письмо, но не подтверждает доставку')
        self.assertContains(response,'&lt;portal-task-123@example.org&gt;')
        self.assertNotContains(response,'Чужое письмо')
        self.assertContains(response,'href="'+self.url+'"')

    def test_search_and_filters_are_company_scoped(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url,{'q':'planner@example.org'}),self.email.subject)
        self.assertContains(self.client.get(self.url,{'q':'Полный текст'}),self.email.subject)
        self.assertContains(self.client.get(self.url,{'q':'portal-task-123'}),self.email.subject)
        self.assertNotContains(self.client.get(self.url,{'category':'APPROVAL'}),self.email.subject)
        self.assertNotContains(self.client.get(self.url,{'q':'foreign@example.org'}),'Чужое письмо')

    def test_non_administrator_cannot_open_journal(self):
        self.client.force_login(self.planner)
        self.assertEqual(self.client.get(self.url).status_code,403)

    def test_administrator_sees_active_template_sources(self):
        self.client.force_login(self.admin)
        response=self.client.get(self.templates_url)
        self.assertContains(response,'Шаблоны писем')
        self.assertContains(response,'Новое задание')
        self.assertContains(response,'Проверка заявок перевахты')
        self.assertContains(response,'Приглашение в учебную копию')
        self.assertContains(response,'planning/email/task.txt')
        self.assertContains(response,'Назначенный исполнитель:')
        self.assertEqual(response.content.decode().count('Действует'),6)

    def test_non_administrator_cannot_open_templates(self):
        self.client.force_login(self.planner)
        self.assertEqual(self.client.get(self.templates_url).status_code,403)
