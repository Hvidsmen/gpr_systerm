from django.db import migrations


def unify_plan_assignments(apps,schema_editor):
    Assignment=apps.get_model('accounts','ApprovalAssignment')
    groups={}
    active=Assignment.objects.filter(process__in=['GPR','SMG'],is_active=True).order_by('updated_at','pk')
    for row in active:
        key=(row.company_id,row.stage_code,row.construction_object_id,row.camp_id)
        groups.setdefault(key,[]).append(row)
    for (company_id,stage_code,object_id,camp_id),rows in groups.items():
        winner=max(rows,key=lambda row:(row.updated_at,row.pk))
        scope=dict(company_id=company_id,stage_code=stage_code,
            construction_object_id=object_id,camp_id=camp_id)
        for process in ('GPR','SMG'):
            current=Assignment.objects.filter(process=process,**scope).first()
            if current:
                Assignment.objects.filter(pk=current.pk).update(user_id=winner.user_id,is_active=True,
                    changed_by_id=winner.changed_by_id)
            else:
                Assignment.objects.create(process=process,user_id=winner.user_id,is_active=True,
                    changed_by_id=winner.changed_by_id,**scope)


class Migration(migrations.Migration):
    dependencies=[('accounts','0055_rmm_service_role')]
    operations=[migrations.RunPython(unify_plan_assignments,migrations.RunPython.noop)]
