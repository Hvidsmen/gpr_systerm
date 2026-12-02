from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect, render

from core.permissions import require_roles
from .approval_assignments import PROCESS_STAGES, accepted_roles, disable, replace, sync_active
from .models import ApprovalAssignment, ApprovalAssignmentChange, ApprovalNotice, ApprovalObserver, Role, User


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
                    rule=PlanFormationRule.objects.get(pk=request.POST.get('rule_id'),company=request.user.company)
                    assigned=list(rule.users.values_list('pk',flat=True))
                    AuditLog.objects.create(user=request.user,action='DELETE',entity_type='planning.planformationrule',
                        entity_id=str(rule.pk),old_value={'process':rule.process,'role':rule.role_code,'resource':rule.resource_kind,
                        'group':rule.group_id,'object':rule.construction_object_id,'users':assigned,
                        'add':rule.can_add,'edit':rule.can_edit,'delete':rule.can_delete},comment=reason)
                    rule.delete();messages.success(request,'Правило корректировки удалено. История сохранена.')
                elif request.POST['action']=='save_formation_rule':
                    reason=request.POST.get('reason','').strip()
                    if not reason:raise ValidationError('Укажите причину изменения правила корректировки.')
                    rule=PlanFormationRule.objects.get(pk=request.POST.get('rule_id'),company=request.user.company)
                    user_ids=request.POST.getlist('formation_users')
                    users=list(User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True,
                        pk__in=user_ids).select_related('role'))
                    if len(users)!=len(set(user_ids)) or any(not user.role_id or user.role.code!=rule.role_code for user in users):
                        raise ValidationError('Выберите активных сотрудников с ролью этого правила.')
                    old={'add':rule.can_add,'edit':rule.can_edit,'delete':rule.can_delete,
                        'users':list(rule.users.values_list('pk',flat=True))}
                    rule.can_add=bool(request.POST.get('can_add'));rule.can_edit=bool(request.POST.get('can_edit'))
                    rule.can_delete=bool(request.POST.get('can_delete'));rule.changed_by=request.user
                    with transaction.atomic():
                        rule.full_clean();rule.save(update_fields=['can_add','can_edit','can_delete','changed_by','updated_at'])
                        rule.users.set(users)
                    AuditLog.objects.create(user=request.user,action='UPDATE',entity_type='planning.planformationrule',
                        entity_id=str(rule.pk),old_value=old,new_value={'add':rule.can_add,'edit':rule.can_edit,
                        'delete':rule.can_delete,'users':[user.pk for user in users]},comment=reason)
                    messages.success(request,'Разрешённые действия и исполнители обновлены.')
                else:
                    process=request.POST.get('formation_process','');role=request.POST.get('formation_role','')
                    resource=request.POST.get('formation_resource','');object_id=request.POST.get('formation_object','').strip()
                    object_value=ConstructionObject.objects.get(pk=object_id,company=request.user.company) if object_id else None
                    user_ids=request.POST.getlist('formation_users')
                    users=list(User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True,
                        pk__in=user_ids).select_related('role'))
                    if len(users)!=len(set(user_ids)) or any(not user.role_id or user.role.code!=role for user in users):
                        raise ValidationError('Выберите активных сотрудников с выбранной ролью портала.')
                    group_ids=request.POST.getlist('formation_groups')
                    groups=list(BrigadeGroup.objects.filter(company=request.user.company,pk__in=group_ids))
                    if len(groups)!=len(set(group_ids)):raise ValidationError('Выберите группы должностей своей компании.')
                    if resource!='labor':groups=[None]
                    elif not groups:groups=[None]
                    created=[]
                    with transaction.atomic():
                        for group in groups:
                            rule=PlanFormationRule(company=request.user.company,process=process,role_code=role,
                                resource_kind=resource,construction_object=object_value,group=group,
                                can_add=bool(request.POST.get('can_add')),can_edit=bool(request.POST.get('can_edit')),
                                can_delete=bool(request.POST.get('can_delete')),changed_by=request.user)
                            duplicate=PlanFormationRule.objects.filter(company=rule.company,process=rule.process,
                                role_code=rule.role_code,resource_kind=rule.resource_kind,
                                construction_object=rule.construction_object,group=rule.group).exists()
                            if duplicate:raise ValidationError('Такое правило корректировки уже существует. Измените существующее правило или выберите другую область.')
                            rule.full_clean();rule.save();rule.users.set(users);created.append(rule)
                            AuditLog.objects.create(user=request.user,action='CREATE',entity_type='planning.planformationrule',
                                entity_id=str(rule.pk),new_value={'process':rule.process,'role':rule.role_code,
                                'resource':rule.resource_kind,'group':rule.group_id,'object':rule.construction_object_id,
                                'users':[user.pk for user in users],'add':rule.can_add,'edit':rule.can_edit,
                                'delete':rule.can_delete},comment='Добавлено правило матрицы корректировки')
                    messages.success(request,f'Добавлено правил корректировки: {len(created)}.')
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
            count=retry_failed(request.user.company)
            messages.success(request,f'Повторная отправка поставлена в очередь: {count}.')
            return redirect('accounts:approval_settings')
        if request.POST.get('action')=='delete_assignment':
            try:
                row=disable(company=request.user.company,assignment_id=request.POST.get('assignment_id'),
                    actor=request.user,reason=request.POST.get('reason',''))
                sync_active(request.user.company,row.process)
                messages.success(request,'Условие удалено. История изменений сохранена.')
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
            else:
                object_id=request.POST.get('construction_object','').strip()
                camp_id=request.POST.get('camp','').strip()
                construction_object=ConstructionObject.objects.get(pk=object_id,company=request.user.company) if object_id else None
                camp=Camp.objects.get(pk=camp_id,company=request.user.company) if camp_id else None
            if camp and process!='MOVEMENT':
                raise ValidationError('Условие по местонахождению применяется только к заявкам на заезд и выезд.')
            if request.POST.get('action')=='add_assignment' and ApprovalAssignment.objects.filter(
                    company=request.user.company,process=process,stage_code=stage_code,
                    construction_object=construction_object,camp=camp,is_active=True).exists():
                raise ValidationError('Такое условие уже есть. Используйте кнопку «Изменить» рядом с ним.')
            replace(company=request.user.company,process=process,stage_code=stage_code,user=user,
                    actor=request.user,reason=request.POST.get('reason',''),
                    construction_object=construction_object,camp=camp)
            sync_active(request.user.company,process)
            messages.success(request,'Условие согласования сохранено. Открытые задания переназначены; завершённые решения не изменены.')
            return redirect('accounts:approval_settings')
        except (User.DoesNotExist,ApprovalAssignment.DoesNotExist):
            messages.error(request,'Выберите пользователя своей компании.')
        except (ConstructionObject.DoesNotExist,Camp.DoesNotExist):
            messages.error(request,'Выберите строительный объект и местонахождение своей компании.')
        except ValidationError as exc:
            messages.error(request,'; '.join(exc.messages))
    assignments={}
    for row in ApprovalAssignment.objects.filter(company=request.user.company,is_active=True).select_related('user__role','construction_object','camp'):
        assignments.setdefault((row.process,row.stage_code),[]).append(row)
    role_names=dict(Role.objects.values_list('code','name'))
    rows=[]
    for process,(process_label,stages) in PROCESS_STAGES.items():
        stage_rows=[]
        for code,(label,role) in stages.items():
            choices=User.objects.filter(company=request.user.company,is_active=True,archived_at__isnull=True,
                role__code__in=accepted_roles(process,code,role)|{'ADMIN'}).select_related('role').order_by('last_name','first_name','username')
            rules=assignments.get((process,code),[])
            accepted=accepted_roles(process,code,role)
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
    from apps.planning.models import PlanFormationRule,PlanLaborGroupPermission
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
    for rule in formation_rules:rule.formation_user_ids={person.pk for person in rule.users.all()}
    formation_matrices=[{'code':code,'label':label,'rules':[rule for rule in formation_rules if rule.process==code]}
        for code,label in PlanFormationRule.PROCESS_CHOICES]
    return render(request,'accounts/approval_settings.html',{'processes':rows,'history':history,'notices':notices,
        'observers':observers,'observer_choices':observer_choices,'approval_objects':objects,'approval_camps':camps,
        'formation_groups':formation_groups,'formation_matrices':formation_matrices,
        'formation_roles':PlanFormationRule.ROLE_CHOICES,'formation_resources':PlanFormationRule.RESOURCE_CHOICES,
        'formation_labor_groups':labor_groups,'formation_people':formation_people})
