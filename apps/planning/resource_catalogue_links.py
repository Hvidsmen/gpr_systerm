"""Company-scoped catalogue targets, including merged resource aliases."""
from functools import lru_cache
from urllib.parse import urlencode
from django.urls import reverse
from apps.resources.models import Brigade, EquipmentType


def catalogue_links(company, resources=(), *, resource_ids=None):
    prefetched={}
    resource_rows=list(resources)
    for kind,model,field in (
        ('labor',Brigade,'brigade_id'),
        ('equipment',EquipmentType,'equipment_type_id'),
    ):
        ids={getattr(resource,field,None) for resource in resource_rows}
        ids.update((resource_ids or {}).get(kind, ()))
        ids.discard(None)
        if ids:
            rows=model.objects.filter(company=company,pk__in=ids).select_related('merge_source__target','catalogue_review')
            prefetched.update({(kind,row.pk):row for row in rows})

    @lru_cache(maxsize=None)
    def resolve(kind, resource_id):
        if kind not in {'labor','equipment'} or not resource_id:
            return {}
        model, stem = (Brigade,'brigade') if kind=='labor' else (EquipmentType,'equipment_type')
        row=prefetched.get((kind,resource_id))
        if row is None:
            row=model.objects.filter(company=company,pk=resource_id).select_related('merge_source__target','catalogue_review').first()
        if row is None:
            return {}
        alias=getattr(row,'merge_source',None)
        if alias:
            row=alias.target
            if row.company_id!=company.pk:
                return {}
        proposal=getattr(row,'catalogue_review',None)
        route='resources:'+stem+'_update'
        return {'catalogue_review_status':proposal.status if proposal else '', 'catalogue_review_label':proposal.get_status_display() if proposal else '','catalogue_edit_route':route,'catalogue_url':reverse(route,args=[row.pk]),
                'catalogue_read_url':reverse('resources:'+stem+'_list')+'?'+urlencode({'name':row.name})}
    return resolve
