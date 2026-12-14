"""Versioned approval graph templates and deterministic graph execution."""
from collections import defaultdict, deque
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import (
    ApprovalAssignment, ApprovalGraphEdge, ApprovalGraphNode, ApprovalRouteGraphRevision,
    ApprovalRouteTemplate, ApprovalStageTemplate,
)


ENTRY_EVENTS = {
    'ARRIVAL': 'Заезд', 'DEPARTURE': 'Выезд', 'TRANSFER': 'Перемещение', 'DEFAULT': 'Начало',
}


def _key(prefix):
    return f'{prefix}_{uuid4().hex[:12]}'


def _edge(revision, source, target, position=10, **extra):
    return ApprovalGraphEdge.objects.create(
        revision=revision, source=source, target=target, position=position, **extra,
    )


@transaction.atomic
def build_initial_revision(route, actor=None):
    route = ApprovalRouteTemplate.objects.select_for_update().get(pk=route.pk)
    existing = route.graph_revisions.filter(status='PUBLISHED').first()
    if existing:
        return existing
    revision = ApprovalRouteGraphRevision.objects.create(
        route=route, number=1, status='PUBLISHED', created_by=actor, published_at=timezone.now(),
    )
    entries = []
    events = ('ARRIVAL', 'DEPARTURE', 'TRANSFER') if route.process == 'MOVEMENT' else ('DEFAULT',)
    for index, event in enumerate(events):
        entries.append(ApprovalGraphNode.objects.create(
            revision=revision, key=f'ENTRY_{event}', node_type='ENTRY',
            name=ENTRY_EVENTS[event], x=30, y=40 + index * 100, config={'event': event},
        ))
    stages_by_position = defaultdict(list)
    for stage in route.stages.filter(is_active=True).order_by('position', 'pk'):
        stages_by_position[stage.position].append(stage)
    frontier = entries
    column = 1
    for _, stages in sorted(stages_by_position.items()):
        if len(stages) > 1:
            split = ApprovalGraphNode.objects.create(
                revision=revision, key=_key('AND'), node_type='AND', name='Параллельный запуск',
                x=column * 260, y=120,
            )
            for source in frontier:
                _edge(revision, source, split)
            column += 1
            nodes = []
            for index, stage in enumerate(stages):
                nodes.append(ApprovalGraphNode.objects.create(
                    revision=revision, key=f'STAGE_{stage.code}', node_type='STAGE', name=stage.name,
                    stage=stage, x=column * 260, y=30 + index * 105,
                ))
                _edge(revision, split, nodes[-1], position=(index + 1) * 10)
            column += 1
            join = ApprovalGraphNode.objects.create(
                revision=revision, key=_key('JOIN'), node_type='JOIN', name='Завершение параллельных этапов',
                x=column * 260, y=120,
            )
            for node in nodes:
                _edge(revision, node, join)
            frontier = [join]
        else:
            stage = stages[0]
            node = ApprovalGraphNode.objects.create(
                revision=revision, key=f'STAGE_{stage.code}', node_type='STAGE', name=stage.name,
                stage=stage, x=column * 260, y=120,
            )
            for source in frontier:
                _edge(revision, source, node)
            frontier = [node]
        column += 1
    end = ApprovalGraphNode.objects.create(
        revision=revision, key='END', node_type='END', name='Маршрут завершён', x=column * 260, y=120,
    )
    for source in frontier:
        _edge(revision, source, end)
    return revision


def published_revision(route, actor=None):
    return route.graph_revisions.filter(status='PUBLISHED').first() or build_initial_revision(route, actor)


@transaction.atomic
def draft_revision(route, actor):
    draft = route.graph_revisions.filter(status='DRAFT').first()
    if draft:
        return draft
    source = published_revision(route, actor)
    number = (route.graph_revisions.aggregate(value=Max('number'))['value'] or 0) + 1
    draft = ApprovalRouteGraphRevision.objects.create(
        route=route, number=number, status='DRAFT', based_on=source, created_by=actor,
    )
    nodes = {}
    for node in source.nodes.all():
        nodes[node.pk] = ApprovalGraphNode.objects.create(
            revision=draft, key=node.key, node_type=node.node_type, name=node.name,
            stage=node.stage, x=node.x, y=node.y, config=node.config,
        )
    for edge in source.edges.all():
        ApprovalGraphEdge.objects.create(
            revision=draft, source=nodes[edge.source_id], target=nodes[edge.target_id],
            position=edge.position, condition=edge.condition, condition_label=edge.condition_label,
            is_else=edge.is_else,
        )
    return draft


def _reachable(start_ids, adjacency):
    seen, queue = set(start_ids), deque(start_ids)
    while queue:
        current = queue.popleft()
        for target in adjacency.get(current, ()):
            if target not in seen:
                seen.add(target); queue.append(target)
    return seen


def validate_revision(revision):
    nodes = list(revision.nodes.select_related('stage'))
    edges = list(revision.edges.select_related('source', 'target'))
    errors = []
    entries = [node for node in nodes if node.node_type == 'ENTRY']
    endings = [node for node in nodes if node.node_type == 'END']
    if not entries:
        errors.append('Добавьте хотя бы одну точку входа.')
    if not endings:
        errors.append('Добавьте точку завершения.')
    entry_events = [(node.config or {}).get('event', 'DEFAULT') for node in entries]
    if len(entry_events) != len(set(entry_events)):
        errors.append('Для одного события разрешена только одна точка входа.')
    stage_ids = [node.stage_id for node in nodes if node.node_type == 'STAGE' and node.stage_id]
    if len(stage_ids) != len(set(stage_ids)):
        errors.append('Один этап согласования нельзя использовать в графе дважды.')
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for edge in edges:
        incoming[edge.target_id].append(edge)
        outgoing[edge.source_id].append(edge)
    for node in nodes:
        if node.node_type != 'ENTRY' and not incoming[node.pk]:
            errors.append(f'Узел «{node.name}» не имеет входящего перехода.')
        if node.node_type != 'END' and not outgoing[node.pk]:
            errors.append(f'Узел «{node.name}» не имеет исходящего перехода.')
        if node.node_type == 'STAGE' and not node.stage_id:
            errors.append(f'Узел «{node.name}» не связан с этапом согласования.')
        if node.node_type == 'STAGE' and node.stage_id and node.stage.is_required and revision.route.process in {'MOVEMENT', 'RECRUITMENT'}:
            pool = ApprovalAssignment.objects.filter(company=revision.route.company, process=revision.route.process,
                stage_code=node.stage.code, is_active=True)
            if not pool.exists():
                if revision.route.process == 'MOVEMENT' and node.stage.code == 'MECHANIZATION':
                    continue
                errors.append(f'Для обязательного этапа «{node.name}» не заполнен пул согласующих.')
            elif node.stage.decision_rule == 'LEAD_ONE':
                ids = set(pool.filter(user__is_active=True, user__archived_at__isnull=True).values_list('user_id', flat=True))
                if node.stage.lead_user_id not in ids or len(ids) < 2:
                    errors.append(f'Для этапа «{node.name}» нужны обязательный согласующий и ещё один участник.')
            elif pool.count() > 1 and not pool.filter(is_default=True).exists():
                errors.append(f'Для обязательного этапа «{node.name}» не выбран согласующий по умолчанию.')
        if node.node_type in {'AND', 'OR', 'XOR'} and len(outgoing[node.pk]) < 2:
            errors.append(f'Узел «{node.name}» должен иметь минимум две исходящие ветки.')
        if node.node_type == 'JOIN' and len(incoming[node.pk]) < 2:
            errors.append(f'Узел «{node.name}» должен объединять минимум две ветки.')
        if node.node_type == 'XOR' and sum(bool(edge.is_else) for edge in outgoing[node.pk]) != 1:
            errors.append(f'Для узла «{node.name}» нужна ровно одна ветка «Иначе».')
    adjacency = {node.pk: [edge.target_id for edge in outgoing[node.pk]] for node in nodes}
    if entries:
        reached = _reachable([node.pk for node in entries], adjacency)
        for node in nodes:
            if node.pk not in reached:
                errors.append(f'Узел «{node.name}» недостижим от точки входа.')
    reverse = {node.pk: [edge.source_id for edge in incoming[node.pk]] for node in nodes}
    if endings:
        reaches_end = _reachable([node.pk for node in endings], reverse)
        for node in nodes:
            if node.pk not in reaches_end:
                errors.append(f'Из узла «{node.name}» нельзя дойти до завершения.')
    indegree = {node.pk: len(incoming[node.pk]) for node in nodes}
    queue = deque(pk for pk, degree in indegree.items() if degree == 0)
    visited = 0
    while queue:
        current = queue.popleft(); visited += 1
        for target in adjacency.get(current, ()):
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    if visited != len(nodes):
        errors.append('Маршрут содержит цикл. Циклические согласования запрещены.')
    return list(dict.fromkeys(errors))


@transaction.atomic
def publish(revision, actor):
    revision = ApprovalRouteGraphRevision.objects.select_for_update().get(pk=revision.pk)
    if revision.status != 'DRAFT':
        raise ValidationError('Опубликовать можно только черновик маршрута.')
    errors = validate_revision(revision)
    if errors:
        raise ValidationError(errors)
    revision.route.graph_revisions.filter(status='PUBLISHED').update(status='ARCHIVED')
    revision.status = 'PUBLISHED'; revision.published_at = timezone.now(); revision.created_by = actor
    revision.save(update_fields=['status', 'published_at', 'created_by', 'updated_at'])
    return revision


def _edge_matches(edge, document):
    condition = edge.condition or {}
    field, value = condition.get('field'), condition.get('value')
    if not field or field == 'ALWAYS':
        return True
    if field == 'MOVEMENT_KIND':
        current = getattr(document, 'kind', None)
    elif field == 'CONSTRUCTION_OBJECT':
        current = getattr(getattr(document, 'construction_object', None), 'pk', None)
    elif field == 'CAMP':
        current = getattr(getattr(document, 'camp', None), 'pk', None)
    else:
        return False
    values = value if isinstance(value, list) else [value]
    return str(current) in {str(item) for item in values}


def execution_plan(route, document):
    """Return reachable stage nodes with a topological wave used by the existing engine."""
    revision = published_revision(route)
    nodes = {node.pk: node for node in revision.nodes.select_related('stage').prefetch_related('stage__position_groups')}
    edges = list(revision.edges.select_related('source', 'target'))
    outgoing = defaultdict(list)
    for edge in edges:
        outgoing[edge.source_id].append(edge)
    event = getattr(document, 'kind', 'DEFAULT') if route.process == 'MOVEMENT' else 'DEFAULT'
    entries = [node for node in nodes.values() if node.node_type == 'ENTRY' and
        (node.config or {}).get('event', 'DEFAULT') == event]
    if not entries:
        entries = [node for node in nodes.values() if node.node_type == 'ENTRY']
    reached, queue, selected_edges = set(), deque(), []
    for node in entries:
        reached.add(node.pk); queue.append(node.pk)
    while queue:
        source_id = queue.popleft()
        source = nodes[source_id]
        candidates = outgoing[source_id]
        matched = [edge for edge in candidates if not edge.is_else and _edge_matches(edge, document)]
        if source.node_type == 'XOR':
            selected = matched[:1] or [edge for edge in candidates if edge.is_else][:1]
        else:
            selected = matched + ([edge for edge in candidates if edge.is_else] if not matched else [])
        for edge in selected:
            selected_edges.append(edge)
            target_id = edge.target_id
            if target_id not in reached:
                reached.add(target_id); queue.append(target_id)
    selected_edges = [edge for edge in selected_edges if edge.source_id in reached and edge.target_id in reached]
    indegree = {pk: 0 for pk in reached}
    selected_outgoing = defaultdict(list)
    for edge in selected_edges:
        indegree[edge.target_id] += 1
        selected_outgoing[edge.source_id].append(edge.target_id)
    depth = {node.pk: 0 for node in entries}
    topo = deque(pk for pk, degree in indegree.items() if degree == 0)
    while topo:
        source_id = topo.popleft()
        for target_id in selected_outgoing[source_id]:
            depth[target_id] = max(depth.get(target_id, 0), depth.get(source_id, 0) + 1)
            indegree[target_id] -= 1
            if indegree[target_id] == 0:
                topo.append(target_id)
    stage_nodes = [node for node in nodes.values() if node.pk in reached and node.node_type == 'STAGE' and node.stage_id]
    waves = {value: index + 1 for index, value in enumerate(sorted({depth[node.pk] for node in stage_nodes}))}
    return revision, [(node, waves[depth[node.pk]]) for node in sorted(stage_nodes, key=lambda n: (depth[n.pk], n.y, n.x, n.pk))]


def revision_payload(revision):
    return {
        'revision_id': revision.pk, 'version': revision.number, 'status': revision.status,
        'nodes': [{'key': node.key, 'type': node.node_type, 'name': node.name,
                   'stage_code': node.stage.code if node.stage_id else '', 'x': node.x, 'y': node.y,
                   'config': node.config} for node in revision.nodes.select_related('stage')],
        'edges': [{'source': edge.source.key, 'target': edge.target.key,
                   'condition': edge.condition, 'condition_label': edge.condition_label,
                   'is_else': edge.is_else} for edge in revision.edges.select_related('source', 'target')],
    }
