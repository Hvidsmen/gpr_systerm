import json,os,shutil,subprocess
from pathlib import Path
from unittest import skipUnless
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse
from . import task_services, test_estimate_review as fixtures


@skipUnless(os.environ.get('ESTIMATE_REVIEW_BROWSER_TESTS')=='1','Optional estimator review browser scenario')
class EstimateReviewBrowserTests(StaticLiveServerTestCase):
    serialized_rollback=True
    create=fixtures.EstimateReviewTests.create
    prepare=fixtures.EstimateReviewTests.prepare
    def test_review_selection_filtering_and_completion(self):
        fixtures.EstimateReviewTests.setUpTestData.__func__(type(self));self.prepare();self.client.force_login(self.estimator)
        from .models import WorkMonthAllocation
        from apps.works.models import ProjectWork
        second = ProjectWork.objects.create(company=self.company, section=self.simple.section,
                                            name='Вторая работа', unit='м', unit_price=25,
                                            load_profile=self.simple.load_profile)
        WorkMonthAllocation.objects.create(company=self.company, version=self.version, work=second,
                                           month=self.version.start_date, quantity=5)
        remark = task_services.create_remark(
            self.estimator, self.task, self.planner, 'Уточнить цену', 'Сверить со сметой',
            work_id=self.simple.pk,
        )
        task_services.discussion_action(self.planner, remark, 'resolve', 'Цена подтверждена')
        inline = task_services.create_remark(
            self.estimator, self.task, self.planner, 'Уточнить цену', 'Сверить с договором',
            work_id=second.pk,
        )
        task_services.discussion_action(self.planner, inline, 'resolve', 'Исправлено по договору')
        config={'base':self.live_server_url,'path':reverse('planning:estimate_review_detail',args=[self.task.pk]),'cookie':self.client.cookies['sessionid'].value,'chromium':shutil.which('chromium')}
        config['remark'] = reverse('planning:task_detail', args=[remark.pk])
        config['inline'] = inline.pk
        result=subprocess.run(['node',str(Path(__file__).resolve().parents[2]/'tests/browser/estimate_review.js')],capture_output=True,text=True,env={**os.environ,'ESTIMATE_REVIEW_CONFIG':json.dumps(config)},timeout=90)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr);print(result.stdout.strip())
        inline.refresh_from_db()
        self.assertEqual(inline.status, 'DONE')
        self.task.refresh_from_db();self.assertEqual(self.task.status,'APPROVED')
