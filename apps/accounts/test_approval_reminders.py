from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.template.loader import render_to_string

from apps.planning import test_workspace as fixtures
from .approval_routes import route_block, document_identity
from .invitation_models import CompanyMailSettings, SentEmail
from .models import ApprovalRouteInstance, User, Role


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   APPROVAL_EMAIL_FORCE_SMTP=False, PORTAL_PUBLIC_URL='http://portal.example.org/')
class ReminderTests(TestCase):
    create = fixtures.WorkspaceTests.create

    @classmethod
    def setUpTestData(cls):
        fixtures.WorkspaceTests.setUpTestData.__func__(cls)
        cls.admin = User.objects.create_user(username='reminder-admin', company=cls.company,
                                             role=Role.objects.get(code='ADMIN'))
        CompanyMailSettings.objects.create(company=cls.company, host='smtp.example.org', port=25,
            security='NONE', from_email='portal@example.org', portal_url='http://portal.example.org/')

    def setUp(self):
        self.client.force_login(self.admin)
        self.doc = self.create().baseline_version
        self.doc.status = 'SUBMITTED'
        self.doc.approval_round = 1
        type(self.doc).objects.filter(pk=self.doc.pk).update(status='SUBMITTED', approval_round=1)
        kind, pk, label, url = document_identity(self.doc, 'GPR')
        self.instance = ApprovalRouteInstance.objects.create(company=self.company, process='GPR',
            document_type=kind, document_id=pk, document_label=label, document_url=url, initiated_by=self.planner)
        self.rows = []
        for code, state in [('WORK','PENDING'),('HR','PENDING'),('SBO','PENDING'),('CEO','WAITING'),('RMM','APPROVED')]:
            user = self.manager if code in ('WORK','HR') else self.planner
            user.email = user.username+'@example.org'
            user.save(update_fields=['email'])
            stage = self.instance.stages.create(code=code, name=code, status=state)
            self.rows.append(stage.assignees.create(user=user))
        self.url = reverse('planning:approval_reminder')
        self.refresh()

    def refresh(self):
        self.block = route_block(self.doc,'GPR',self.admin)
        self.data = dict(ticket=self.block['ticket'],
                         recipient=[a.pk for a in self.rows[:2]],comment='Срок <завтра>')

    def send(self):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url,self.data)

    def test_selected_only_grouped(self):
        self.assertEqual(len(self.block['remind']),3)
        html = render_to_string('accounts/_document_approval.html',dict(unified_approval=self.block))
        self.assertIn('Повторно отправить письмо',html)
        self.assertEqual(self.send().status_code,302)
        self.send()  # Double click on the same form.
        self.assertEqual(len(mail.outbox),1)
        msg = mail.outbox[0]
        self.assertEqual(msg.to,[self.manager.email])
        self.assertIn('WORK, HR',msg.body)
        self.assertIn('Срок <завтра>',msg.body)
        self.assertIn('&lt;завтра&gt;',msg.alternatives[0][0])
        self.assertIn('#approval-route',msg.body)
        self.assertEqual(SentEmail.objects.get(category='APPROVAL').status,'SENT')
        self.assertEqual(self.instance.stages.filter(status='PENDING').count(),3)

    def test_waiting_and_changed_decisions_block_send(self):
        self.data['recipient'] = [self.rows[3].pk]
        self.send()
        self.refresh()
        self.rows[0].status = 'APPROVED'
        self.rows[0].save()
        self.send()
        self.assertFalse(mail.outbox)

    def test_rework_warning_and_no_comment(self):
        self.doc.status='REJECTED'
        type(self.doc).objects.filter(pk=self.doc.pk).update(status='REJECTED')
        self.refresh()
        self.data.pop('comment')
        self.send()
        self.assertIn('План на доработке',mail.outbox[0].body)
        self.assertNotIn('примите решение',mail.outbox[0].body)

    def test_wrong_actor(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.send().status_code,403)
        self.assertFalse(mail.outbox)

    def test_schedule_reminder_from_initiator(self):
        from apps.planning.independent_smg import create
        self.doc = create(self.planner,self.obj,fixtures.JAN)
        self.doc.status = 'SUBMITTED'
        self.doc.approval_round = 1
        self.doc.save(update_fields=['status','approval_round'])
        kind, pk, label, url = document_identity(self.doc, 'SMG')
        route = ApprovalRouteInstance.objects.create(company=self.company, process='SMG',
            document_type=kind, document_id=pk, document_label=label, document_url=url, initiated_by=self.planner)
        row = route.stages.create(name='Работы',code='WORK',status='PENDING').assignees.create(user=self.manager)
        block = route_block(self.doc,'SMG',self.planner)
        self.data.update(ticket=block['ticket'],recipient=[row.pk])
        self.client.force_login(self.planner)
        self.assertEqual(self.send().status_code,302)
        self.assertIn(url+'#approval-route',mail.outbox[0].body)
