from django.db import migrations
from django.db.models import F


def split_mechanization(apps, schema_editor):
    db = schema_editor.connection.alias
    stages = apps.get_model('accounts', 'ApprovalStageTemplate').objects.using(db)
    nodes = apps.get_model('accounts', 'ApprovalGraphNode').objects.using(db)
    edges = apps.get_model('accounts', 'ApprovalGraphEdge').objects.using(db)
    assignments = apps.get_model('accounts', 'ApprovalAssignment').objects.using(db)
    # Keep assignment IDs (including the history, scope and default selection).
    assignments.filter(process='MOVEMENT', stage_code='RMM_MECHANIZATION').update(stage_code='RMM')
    for rmm in stages.filter(route__process='MOVEMENT', code='RMM_MECHANIZATION'):
        rmm.code = 'RMM'
        rmm.name = 'РММ'
        rmm.save(using=db, update_fields=['code', 'name', 'updated_at'])
        mech = stages.create(
            route_id=rmm.route_id, code='MECHANIZATION', name='Механизация',
            position=rmm.position, launch_mode=rmm.launch_mode, parallel_group=rmm.parallel_group,
            construction_object_id=rmm.construction_object_id, camp_id=rmm.camp_id,
            include_ungrouped=rmm.include_ungrouped, sla_hours=rmm.sla_hours,
        )
        mech.position_groups.set(list(rmm.position_groups.using(db).values_list('pk', flat=True)))
        # Published and draft graphs can have different layouts and conditions.
        # Leave archived graphs, snapshots, notifications and open tasks alone.
        for node in list(nodes.filter(stage_id=rmm.pk, revision__status__in=['PUBLISHED', 'DRAFT'])):
            node.name = rmm.name
            node.key = 'STAGE_RMM'
            node.save(using=db, update_fields=['name', 'key', 'updated_at'])
            nodes.filter(revision_id=node.revision_id, x__range=(node.x - 212, node.x + 212),
                         y__gt=node.y).update(y=F('y') + 105)
            branch = nodes.create(revision_id=node.revision_id, stage_id=mech.pk, node_type='STAGE',
                                  key='STAGE_MECHANIZATION', name=mech.name, x=node.x, y=node.y + 105)
            for edge in list(edges.filter(target_id=node.pk)) + list(edges.filter(source_id=node.pk)):
                edges.create(revision_id=node.revision_id,
                             source_id=branch.pk if edge.source_id == node.pk else edge.source_id,
                             target_id=branch.pk if edge.target_id == node.pk else edge.target_id,
                             position=edge.position, condition=edge.condition,
                             condition_label=edge.condition_label, is_else=edge.is_else)


class Migration(migrations.Migration):
    dependencies = [('accounts', '0074_mandatory_approver_and_one')]
    operations = [migrations.RunPython(split_mechanization)]
