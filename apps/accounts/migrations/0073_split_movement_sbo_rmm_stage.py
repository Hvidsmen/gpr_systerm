from django.db import migrations


def split_stage(apps, schema_editor):
    Assignment = apps.get_model('accounts', 'ApprovalAssignment')
    Change = apps.get_model('accounts', 'ApprovalAssignmentChange')
    Route = apps.get_model('accounts', 'ApprovalRouteTemplate')
    Stage = apps.get_model('accounts', 'ApprovalStageTemplate')
    GraphNode = apps.get_model('accounts', 'ApprovalGraphNode')
    Group = apps.get_model('resources', 'BrigadeGroup')
    alias = schema_editor.connection.alias

    old_assignments = Assignment.objects.using(alias).filter(
        process='MOVEMENT', stage_code='SBO_RMM',
    ).order_by('pk')
    for assignment in old_assignments:
        existing = Assignment.objects.using(alias).filter(
            company_id=assignment.company_id,
            process='MOVEMENT',
            stage_code='SBO',
            construction_object_id=assignment.construction_object_id,
            camp_id=assignment.camp_id,
            user_id=assignment.user_id,
        ).first()
        if existing:
            Change.objects.using(alias).filter(assignment_id=assignment.pk).update(assignment_id=existing.pk)
            assignment.delete()
        else:
            assignment.stage_code='SBO'
            assignment.save(update_fields=['stage_code','updated_at'])

    routes = Route.objects.using(alias).filter(process='MOVEMENT').order_by('pk')
    for route in routes:
        old = Stage.objects.using(alias).filter(route_id=route.pk, code='SBO_RMM').first()
        stage = Stage.objects.using(alias).filter(route_id=route.pk, code='SBO').first()
        if old and stage:
            GraphNode.objects.using(alias).filter(stage_id=old.pk).update(stage_id=stage.pk, name='СБО')
            old.delete()
        elif old:
            old.code='SBO';old.name='СБО';old.is_required=True
            old.save(update_fields=['code','name','is_required','updated_at'])
            stage=old
        if stage:
            stage.name='СБО';stage.is_required=True;stage.include_ungrouped=True
            stage.save(update_fields=['name','is_required','include_ungrouped','updated_at'])
            stage.position_groups.clear()
            sbo=Group.objects.using(alias).filter(company_id=route.company_id,name__iexact='СБО').first()
            if sbo:stage.position_groups.add(sbo)
            GraphNode.objects.using(alias).filter(stage_id=stage.pk).update(name='СБО')

        mechanization = Stage.objects.using(alias).filter(
            route_id=route.pk, code='RMM_MECHANIZATION',
        ).first()
        if mechanization:
            mechanization.include_ungrouped=True
            mechanization.save(update_fields=['include_ungrouped','updated_at'])
            mechanization.position_groups.clear()
            drivers=Group.objects.using(alias).filter(
                company_id=route.company_id,name__iexact='Водительский состав',
            ).first()
            if drivers:mechanization.position_groups.add(drivers)


class Migration(migrations.Migration):
    dependencies = [('accounts','0072_match_users_to_timesheet_employees')]
    operations = [migrations.RunPython(split_stage,migrations.RunPython.noop)]
