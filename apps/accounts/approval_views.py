from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render

from core.permissions import require_roles
from .approval_assignments import PROCESS_STAGES, accepted_roles, add, disable, eligible_users, replace, replace_user, sync_active
from .models import ApprovalAssignment, ApprovalAssignmentChange, ApprovalNotice, ApprovalObserver, Role, User


FORMATION_PROCESSES=('GPR','SMG')
PLAN_APPROVAL_PROCESSES=('GPR','SMG')


def _approval_processes(process):
    return PLAN_APPROVAL_PROCESSES if process in {'PLAN',*PLAN_APPROVAL_PROCESSES} else (process,)


def _formation_rule_ids(request):
    raw=request.POST.get('rule_ids') or request.POST.get('rule_id','')
    try:values={int(value) for value in raw.split(',') if value.strip()}
    except ValueError:raise ValidationError('Не удалось определить правило корректировки.')
    if not values:raise ValidationError('Не удалось определить правило корректировки.')
    return values


def _formation_scope_values(request,company,resource):
    from apps.resources.models import BrigadeGroup
    values=request.POST.getlist('formation_groups')
    if resource!='labor':return [(None,False)]
    if '__all__' in values:
        if len(values)>1:raise ValidationError('«Все группы» нельзя выбирать вместе с отдельными группами.')
        return [(None,False)]
    ungrouped='__ungrouped__' in values
    group_ids=[value for value in values if value not in {'__all__','__ungrouped__'}]
    groups=list(BrigadeGroup.objects.filter(company=company,pk__in=group_ids))
    if len(groups)!=len(set(group_ids)):raise ValidationError('Выберите группы должностей своей компании.')
    scopes=[(group,False) for group in groups]
    if ungrouped:scopes.append((None,True))
    return scopes or [(None,False)]


def _expand_formation_bundle(company,rules):
    if not rules:return rules
    seed=rules[0]
    user_ids=tuple(sorted(seed.users.values_list('pk',flat=True)))
    candidates=type(seed).objects.filter(company=company,role_code=seed.role_code,
        resource_kind=seed.resource_kind,construction_object_id=seed.construction_object_id,
        process__in=FORMATION_PROCESSES).prefetch_related('users')
    return [candidate for candidate in candidates
        if tuple(sorted(candidate.users.values_list('pk',flat=True)))==user_ids]


def _formation_bundles(rules):
    bundles={}
    for rule in rules:
        people=tuple(sorted(rule.users.all(),key=lambda person:person.pk))
        key=(rule.role_code,rule.resource_kind,rule.construction_object_id,
            tuple(person.pk for person in people))
        bundle=bundles.setdefault(key,{
            'role_code':rule.role_code,'role_label':rule.get_role_code_display(),
            'resource_kind':rule.resource_kind,'resource_label':rule.get_resource_kind_display(),
            'construction_object':rule.construction_object,'users':people,
            'formation_user_ids':{person.pk for person in people},'rules':[],
            'processes':set(),
            'groups':[],'group_ids':set(),'all_groups':False,'ungrouped':False,
            'can_add':False,'can_edit':False,'can_delete':False,
        })
        bundle['rules'].append(rule);bundle['processes'].add(rule.process);bundle['can_add']|=rule.can_add
        bundle['can_edit']|=rule.can_edit;bundle['can_delete']|=rule.can_delete
        if rule.group_id:
            if rule.group_id not in bundle['group_ids']:bundle['groups'].append(rule.group)
            bundle['group_ids'].add(rule.group_id)
        elif rule.ungrouped_only:bundle['ungrouped']=True
        else:bundle['all_groups']=True
    result=[]
    for bundle in bundles.values():
        bundle['rule_ids']=','.join(str(rule.pk) for rule in bundle['rules'])
        bundle['groups'].sort(key=lambda group:(group.sort_order,group.name))
        result.append(bundle)
    return result


def _formation_role_groups(bundles):
    """Group matrix rows that share a role and the same employee scope."""
    groups={}
    for bundle in bundles:
        key=(bundle['role_code'],tuple(sorted(bundle['formation_user_ids'])))
        group=groups.setdefault(key,{
            'role_code':bundle['role_code'],
            'role_label':bundle['role_label'],
            'users':bundle['users'],
            'formation_user_ids':bundle['formation_user_ids'],
            'rows':[],
        })
        group['rows'].append(bundle)
    return list(groups.values())


@login_required
def settings_view(request):
    require_roles(request.user,{'ADMIN'})
    if request.method=='POST':
        if request.POST.get('action') in {'add_formation_rule','save_formation_rule','delete_formation_rule'}:
            from apps.audit.models import AuditLog
            from apps.planning.models import PlanFormationRule
            from apps.projects.models import ConstructionObject
            from apps.resources.models import BrigadeGroup
            try:
                if request.POST['action']=='delete_formation_rule':
                    reason=request.POST.get('reason','').strip()
                    if not reason:raise ValidationError('Укажите причину удаления правила корректировки.')
                    rule_ids=_formation_rule_ids(request)
                    rules=list(PlanFormationRule.objects.filter(pk__in=rule_ids,company=request.user.company).prefetch_related('users'))
                    if len(rules)!=len(rule_ids):raise ValidationError('Правило корректировки уже удалено или недоступно.')
                    rules=_expand_formation_bundle(request.user.company,rules)
                    with transaction.atomic():
                        for rule in rules:
                            assigned=list(rule.users.values_list('pk',flat=True))
                            AuditLog.objects.create(user=request.user,action='DELETE',entity_type='planning.planformationrule',
                                entity_id=str(rule.pk),old_value={'process':rule.process,'role':rule.role_code,'resource':rule.resource_kind,
                                'group':rule.group_id,'ungrouped':rule.ungrouped_only,'object':rule.construction_object_id,'users':assigned,
                                'add':rule.can_add,'edit':rule.can_edit,'delete':rule.can_delete},comment=reason)
                            rule.delete()
                    messages.success(request,'Настройка роли удалена. История сохранена.')
                elif request.POST['action']=='save_formation_rule':
                    reason=request.POST.get('reason','').strip()
                    if not reason:raise ValidationError('Укажите причину изменения правила корректировки.')
                    rule_ids=_formation_rule_ids(request)
                    rules=list(PlanFormationRule.objects.filter(pk__in=rule_ids,company=request.user.company).prefetch_related('users'))
                    if len(rules)!=len(rule_ids):raise ValidationError('Правило корректировки уже удалено или недоступно.')
                    rules=_expand_formation_bundle(request.user.company,rules)
                    rule=rules[0]
                    signatures={(item.role_code,item.resource_kind,item.construction_object_id,
                        tuple(sorted(item.users.values_list('pk',flat=True)))) for item in rules}
                    if len(signatures)!=1:raise ValidationError('Выбранные правила относятся к разным областям доступа.')
                    user_ids=request.POST.getlist('formation_users')
                    users=list(User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True,
                        pk__in=user_ids).select_related('role'))
                    if len(users)!=len(set(user_ids)) or any(not user.role_id or user.role.code!=rule.role_code for user in users):
                        raise ValidationError('Выберите активных сотрудников с ролью этого правила.')
                    if request.POST.get('formation_groups_submitted'):
                        scopes=_formation_scope_values(request,request.user.company,rule.resource_kind)
                    else:
                        scopes=[];seen_scopes=set()
                        for item in rules:
                            scope_key=(item.group_id,item.ungrouped_only)
                            if scope_key not in seen_scopes:scopes.append((item.group,item.ungrouped_only));seen_scopes.add(scope_key)
                    if rule.role_code=='RMM_SERVICE' and any(group is None and not ungrouped for group,ungrouped in scopes):
                        raise ValidationError('Для службы РММ выберите группу должностей или область «Без группы».')
                    can_add=bool(request.POST.get('can_add'));can_edit=bool(request.POST.get('can_edit'))
                    can_delete=bool(request.POST.get('can_delete'))
                    old={'rules':[{'id':item.pk,'group':item.group_id,'ungrouped':item.ungrouped_only,
                        'add':item.can_add,'edit':item.can_edit,'delete':item.can_delete} for item in rules],
                        'users':list(rule.users.values_list('pk',flat=True))}
                    role=rule.role_code;resource=rule.resource_kind;object_value=rule.construction_object
                    with transaction.atomic():
                        reusable=list(rules)
                        saved=[]
                        for process in FORMATION_PROCESSES:
                            for group,ungrouped in scopes:
                                exact=next((item for item in reusable if item.process==process and
                                    item.group_id==getattr(group,'pk',None) and item.ungrouped_only==ungrouped),None)
                                item=exact or (reusable[0] if reusable else PlanFormationRule(company=request.user.company))
                                if item in reusable:reusable.remove(item)
                                item.process=process;item.role_code=role;item.resource_kind=resource
                                item.construction_object=object_value;item.group=group;item.ungrouped_only=ungrouped
                                item.can_add=can_add;item.can_edit=can_edit;item.can_delete=can_delete
                                item.changed_by=request.user;item.full_clean();item.save();item.users.set(users);saved.append(item)
                        PlanFormationRule.objects.filter(pk__in=[item.pk for item in reusable]).delete()
                    AuditLog.objects.create(user=request.user,action='UPDATE',entity_type='planning.planformationrule',
                        entity_id=str(saved[0].pk),old_value=old,new_value={
                        'groups':sorted({item.group_id for item in saved if item.group_id}),
                        'ungrouped':any(item.ungrouped_only for item in saved),'all_groups':any(
                            not item.group_id and not item.ungrouped_only for item in saved),
                        'add':can_add,'edit':can_edit,'delete':can_delete,
                        'users':[user.pk for user in users]},comment=reason)
                    messages.success(request,'Группы, действия и исполнители роли обновлены.')
                else:
                    role=request.POST.get('formation_role','')
                    resource=request.POST.get('formation_resource','');object_id=request.POST.get('formation_object','').strip()
                    object_value=ConstructionObject.objects.get(pk=object_id,company=request.user.company) if object_id else None
                    user_ids=request.POST.getlist('formation_users')
                    users=list(User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True,
                        pk__in=user_ids).select_related('role'))
                    if len(users)!=len(set(user_ids)) or any(not user.role_id or user.role.code!=role for user in users):
                        raise ValidationError('Выберите активных сотрудников с выбранной ролью портала.')
                    scopes=_formation_scope_values(request,request.user.company,resource)
                    if role=='RMM_SERVICE' and any(group is None and not ungrouped for group,ungrouped in scopes):
                        raise ValidationError('Для службы РММ выберите группу должностей или область «Без группы».')
                    created=[]
                    with transaction.atomic():
                        for process in FORMATION_PROCESSES:
                            for group,ungrouped in scopes:
                                rule=PlanFormationRule(company=request.user.company,process=process,role_code=role,
                                    resource_kind=resource,construction_object=object_value,group=group,ungrouped_only=ungrouped,
                                    can_add=bool(request.POST.get('can_add')),can_edit=bool(request.POST.get('can_edit')),
                                    can_delete=bool(request.POST.get('can_delete')),changed_by=request.user)
                                duplicate=PlanFormationRule.objects.filter(company=rule.company,process=rule.process,
                                    role_code=rule.role_code,resource_kind=rule.resource_kind,
                                    construction_object=rule.construction_object,group=rule.group,
                                    ungrouped_only=rule.ungrouped_only).exists()
                                if duplicate:raise ValidationError('Такое правило корректировки уже существует. Измените существующее правило или выберите другую область.')
                                rule.full_clean();rule.save();rule.users.set(users);created.append(rule)
                                AuditLog.objects.create(user=request.user,action='CREATE',entity_type='planning.planformationrule',
                                    entity_id=str(rule.pk),new_value={'process':rule.process,'role':rule.role_code,
                                    'resource':rule.resource_kind,'group':rule.group_id,'ungrouped':rule.ungrouped_only,
                                    'object':rule.construction_object_id,
                                    'users':[user.pk for user in users],'add':rule.can_add,'edit':rule.can_edit,
                                    'delete':rule.can_delete},comment='Добавлено общее правило матрицы корректировки ГПР/СМГ')
                    messages.success(request,'Общее правило корректировки добавлено для ГПР и СМГ.')
            except (ValidationError,ConstructionObject.DoesNotExist,BrigadeGroup.DoesNotExist,ValueError) as exc:
                messages.error(request,'; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Выберите объект и группу своей компании.')
            return redirect('accounts:approval_settings')
        if request.POST.get('action')=='save_formation_groups':
            role=request.POST.get('formation_role','')
            if role not in {'TECH_HEAD','SBO_HEAD'}:
                messages.error(request,'Неизвестная служба формирования плана.')
                return redirect('accounts:approval_settings')
            from apps.resources.models import BrigadeGroup
            from apps.planning.models import PlanLaborGroupPermission
            groups=list(BrigadeGroup.objects.filter(company=request.user.company,pk__in=request.POST.getlist('groups')))
            with transaction.atomic():
                PlanLaborGroupPermission.objects.filter(company=request.user.company,role_code=role).delete()
                PlanLaborGroupPermission.objects.bulk_create([
                    PlanLaborGroupPermission(company=request.user.company,role_code=role,group=group) for group in groups
                ])
            messages.success(request,'Доступные группы должностей сохранены.')
            return redirect('accounts:approval_settings')
        if request.POST.get('action')=='add_observer':
            try:
                user=User.objects.get(pk=request.POST.get('observer'),company=request.user.company,
                    is_active=True,archived_at__isnull=True)
                if not user.email:raise ValidationError('У выбранного пользователя не указан email.')
                _,created=ApprovalObserver.objects.get_or_create(company=request.user.company,user=user,
                    defaults={'added_by':request.user})
                messages.success(request,'Общий наблюдатель добавлен.' if created else 'Этот пользователь уже является наблюдателем.')
            except User.DoesNotExist:messages.error(request,'Выберите активного пользователя своей компании.')
            except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
            return redirect('accounts:approval_settings')
        if request.POST.get('action')=='remove_observer':
            deleted,_=ApprovalObserver.objects.filter(pk=request.POST.get('observer_id'),company=request.user.company).delete()
            messages.success(request,'Наблюдатель удалён.' if deleted else 'Наблюдатель уже удалён.')
            return redirect('accounts:approval_settings')
        if request.POST.get('action')=='retry_mail':
            from .approval_mail import retry_failed
            from apps.planning.task_mail import retry_failed as retry_failed_tasks
            count=retry_failed(request.user.company)+retry_failed_tasks(request.user.company)
            messages.success(request,f'Повторная отправка поставлена в очередь: {count}.')
            return redirect('accounts:approval_settings')
        if request.POST.get('action')=='delete_assignment':
            try:
                current=ApprovalAssignment.objects.get(pk=request.POST.get('assignment_id'),
                    company=request.user.company,is_active=True)
                processes=_approval_processes(current.process)
                disable(company=request.user.company,assignment_id=current.pk,
                    actor=request.user,reason=request.POST.get('reason',''))
                sync_active(request.user.company,processes[0])
                messages.success(request,'Условие удалено. История изменений сохранена.')
            except ApprovalAssignment.DoesNotExist:messages.error(request,'Условие уже удалено или недоступно.')
            except ValidationError as exc:messages.error(request,'; '.join(exc.messages))
            return redirect('accounts:approval_settings')
        process=request.POST.get('process','');stage_code=request.POST.get('stage_code','')
        try:
            from apps.projects.models import ConstructionObject
            from apps.personnel.models import Camp
            user=User.objects.get(pk=request.POST.get('user'),company=request.user.company)
            if request.POST.get('action')=='save_assignment':
                current=ApprovalAssignment.objects.get(pk=request.POST.get('assignment_id'),company=request.user.company,is_active=True)
                process=current.process;stage_code=current.stage_code
                construction_object=current.construction_object;camp=current.camp
                department_pattern=current.department_pattern;position_pattern=current.position_pattern
            else:
                object_id=request.POST.get('construction_object','').strip()
                camp_id=request.POST.get('camp','').strip()
                construction_object=ConstructionObject.objects.get(pk=object_id,company=request.user.company) if object_id else None
                camp=Camp.objects.get(pk=camp_id,company=request.user.company) if camp_id else None
                department_pattern=request.POST.get('department_pattern','').strip()
                position_pattern=request.POST.get('position_pattern','').strip()
            if camp and process!='MOVEMENT':
                raise ValidationError('Условие по местонахождению применяется только к заявкам на заезд и выезд.')
            processes=_approval_processes(process)
            if request.POST.get('action')=='add_assignment' and ApprovalAssignment.objects.filter(
                    company=request.user.company,process__in=processes,stage_code=stage_code,
                    construction_object=construction_object,camp=camp,department_pattern=department_pattern,
                    position_pattern=position_pattern,user=user,is_active=True).exists():
                raise ValidationError('Этот согласующий уже назначен для выбранного условия.')
            if request.POST.get('action')=='add_assignment':
                add(company=request.user.company,process=processes[0],stage_code=stage_code,user=user,
                    actor=request.user,construction_object=construction_object,camp=camp,
                    department_pattern=department_pattern,position_pattern=position_pattern)
            elif request.POST.get('action')=='save_assignment':
                replace_user(company=request.user.company,process=processes[0],stage_code=stage_code,
                    previous_user=current.user,user=user,actor=request.user,reason=request.POST.get('reason',''),
                    construction_object=construction_object,camp=camp,department_pattern=department_pattern,
                    position_pattern=position_pattern)
            else:
                replace(company=request.user.company,process=processes[0],stage_code=stage_code,user=user,
                    actor=request.user,reason=request.POST.get('reason',''),
                    construction_object=construction_object,camp=camp,department_pattern=department_pattern,
                    position_pattern=position_pattern)
            sync_active(request.user.company,processes[0])
            messages.success(request,'Условие согласования сохранено. Открытые задания переназначены; завершённые решения не изменены.')
            return redirect('accounts:approval_settings')
        except (User.DoesNotExist,ApprovalAssignment.DoesNotExist):
            messages.error(request,'Выберите пользователя своей компании.')
        except (ConstructionObject.DoesNotExist,Camp.DoesNotExist):
            messages.error(request,'Выберите строительный объект и местонахождение своей компании.')
        except ValidationError as exc:
            messages.error(request,'; '.join(exc.messages))
    assignments={};plan_assignments={}
    active_assignments=ApprovalAssignment.objects.filter(company=request.user.company,is_active=True).select_related(
        'user__role','construction_object','camp').order_by('process','pk')
    for row in active_assignments:
        if row.process in PLAN_APPROVAL_PROCESSES:
            key=(row.stage_code,row.construction_object_id,row.camp_id,row.user_id)
            plan_assignments.setdefault(key,[]).append(row)
        else:assignments.setdefault((row.process,row.stage_code),[]).append(row)
    for (stage_code,object_id,camp_id,user_id),rules in plan_assignments.items():
        representative=next((row for row in rules if row.process=='GPR'),rules[0])
        representative.paired_assignment_ids=','.join(str(row.pk) for row in rules)
        representative.assignment_conflict=len({row.user_id for row in rules})>1
        assignments.setdefault(('PLAN',stage_code),[]).append(representative)
    role_names=dict(Role.objects.values_list('code','name'))
    rows=[]
    display_processes=[('MOVEMENT',PROCESS_STAGES['MOVEMENT']),
        ('RECRUITMENT',PROCESS_STAGES['RECRUITMENT']),
        ('PLAN',('ГПР и СМГ',PROCESS_STAGES['GPR'][1]))]
    for process,(process_label,stages) in display_processes:
        stage_rows=[]
        for code,(label,role) in stages.items():
            role_process='GPR' if process=='PLAN' else process
            choices=(User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True)
                .select_related('role').order_by('last_name','first_name','username') if process=='MOVEMENT' else
                eligible_users(request.user.company,accepted_roles(role_process,code,role),include_admin=True))
            rules=assignments.get((process,code),[])
            accepted=accepted_roles(role_process,code,role)
            role_label=' / '.join(role_names.get(item,item) for item in sorted(accepted))
            stage_rows.append({'code':code,'label':label,'role':role,'role_label':role_label,
                'assignment':next((row for row in rules if not row.construction_object_id and not row.camp_id),None),
                'assignments':rules,'choices':choices})
        rows.append({'code':process,'label':process_label,'stages':stage_rows})
    history=ApprovalAssignmentChange.objects.filter(assignment__company=request.user.company).select_related(
        'assignment','previous_user','new_user','changed_by')[:100]
    notices=ApprovalNotice.objects.filter(company=request.user.company).select_related('intended_user')[:100]
    observers=ApprovalObserver.objects.filter(company=request.user.company).select_related('user__role','added_by')
    observer_choices=User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True).exclude(
        email='').exclude(approval_observer_memberships__company=request.user.company).select_related('role').order_by(
        'last_name','first_name','username')
    from apps.projects.models import ConstructionObject
    from apps.personnel.models import Camp
    from apps.resources.models import BrigadeGroup
    from apps.planning.models import PlanFormationRule,PlanLaborGroupPermission,TaskEmailNotice
    objects=ConstructionObject.objects.filter(company=request.user.company).select_related('project').order_by('project__name','name')
    camps=Camp.objects.filter(company=request.user.company,is_active=True).order_by('name')
    labor_groups=list(BrigadeGroup.objects.filter(company=request.user.company).order_by('sort_order','name'))
    formation_selected={role:set(PlanLaborGroupPermission.objects.filter(company=request.user.company,role_code=role).values_list('group_id',flat=True)) for role in ['TECH_HEAD','SBO_HEAD']}
    formation_groups=[{'code':role,'label':label,'groups':[{'group':group,'selected':group.pk in formation_selected[role]} for group in labor_groups]} for role,label in [('TECH_HEAD','Техническая служба'),('SBO_HEAD','Служба СБО')]]
    formation_people=list(User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True,
        role__code__in=[code for code,label in PlanFormationRule.ROLE_CHOICES]).select_related('role').order_by(
        'role__name','last_name','first_name','username'))
    formation_rules=list(PlanFormationRule.objects.filter(company=request.user.company).select_related(
        'group','construction_object','changed_by').prefetch_related('users__role'))
    task_notices=TaskEmailNotice.objects.filter(company=request.user.company).select_related(
        'task','intended_user')[:100]
    formation_bundles=_formation_bundles(formation_rules)
    formation_role_groups=_formation_role_groups(formation_bundles)
    return render(request,'accounts/approval_settings.html',{'processes':rows,'history':history,'notices':notices,
        'task_notices':task_notices,
        'observers':observers,'observer_choices':observer_choices,'approval_objects':objects,'approval_camps':camps,
        'formation_groups':formation_groups,'formation_rules':formation_bundles,
        'formation_role_groups':formation_role_groups,
        'formation_roles':PlanFormationRule.ROLE_CHOICES,'formation_resources':PlanFormationRule.RESOURCE_CHOICES,
        'formation_labor_groups':labor_groups,'formation_people':formation_people})
