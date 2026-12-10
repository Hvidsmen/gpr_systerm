from datetime import date
from decimal import Decimal
from django.test import TestCase

from .live_catalogue import overlay_snapshot
from .models import ProjectWork,WorkPrice
from .test_schedule_sync import CatalogueSyncTests
from .schedule_sync import apply_catalogue


class LiveCatalogueSnapshotTests(TestCase):
    setUp = CatalogueSyncTests.setUp

    def test_historical_rows_use_current_metadata_and_effective_dated_prices(self):
        apply_catalogue(self.user,self.obj,self.profile,CatalogueSyncTests.rows_with_sections(self))
        work=ProjectWork.objects.get(section__construction_object=self.obj);item=work.items.get(name='Кабель')
        WorkPrice.objects.create(company=self.company,work=work,price=10,effective_from=date(2026,1,1),created_by=self.user)
        WorkPrice.objects.create(company=self.company,work=work,price=20,effective_from=date(2026,2,1),created_by=self.user)
        snapshot={'works':[{'id':work.pk,'name':'Старое название','unit':'стар.','unit_price':'1','kind':'COMPOSITE',
            'items':[{'id':item.pk,'name':'Старый кабель','unit':'стар.','norm':'290','weight':'50'}],
            'plans':[{'date':'2026-01-15','item_id':item.pk,'quantity':'290','value':'0','origin':'PLAN'},
                     {'date':'2026-02-15','item_id':item.pk,'quantity':'290','value':'0','origin':'PLAN'}]}]}
        work.name='Новое название';work.save()
        item.name='Новый кабель';item.weight=100;item.save()
        result=overlay_snapshot(snapshot,self.company,start=date(2026,1,1),end=date(2026,2,28))['works'][0]
        self.assertEqual(result['name'],'Новое название');self.assertEqual(result['items'][0]['name'],'Новый кабель')
        self.assertEqual([Decimal(row['value']) for row in result['plans']],[Decimal('10'),Decimal('20')])
