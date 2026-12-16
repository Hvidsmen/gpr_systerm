"""Administrator-only 1C diagnostics; SQL is executed by the Windows worker."""
import json
import os
import subprocess
import uuid
from datetime import timedelta
from pathlib import Path
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from core.permissions import require_roles
from .models import OneCConnection, OneCDiagnosticRun


class ConnectionForm(forms.ModelForm):
    class Meta:
        model = OneCConnection
        fields = ['server', 'database', 'trust_certificate', 'diagnostic_interval_minutes']
        labels = {'server':'Сервер MS SQL', 'database':'База 1С', 'trust_certificate':'Доверять сертификату SQL без проверки', 'diagnostic_interval_minutes':'Диагностика каждые N минут (0 — только вручную)'}

    def clean_server(self):
        import re
        value=self.cleaned_data['server']
        if not re.fullmatch(r'[a-zA-Z0-9_.\\,\-]+',value):raise ValidationError('Укажите имя сервера, экземпляр или порт.')
        return value

    def clean_database(self):
        import re
        value=self.cleaned_data['database']
        if not re.fullmatch(r'[\w\-]+',value):raise ValidationError('Недопустимое имя базы.')
        return value

    def clean_diagnostic_interval_minutes(self):
        value=self.cleaned_data['diagnostic_interval_minutes']
        if value and value<15:raise ValidationError('Минимальный интервал — 15 минут.')
        return value


def compact_uat_import_report(report, sync_result):
    """Keep job history small while retaining the bounded preview used by the UAT page."""
    tasks = list(report.get('waybill_tasks', []))
    task_preview = tasks[:200]
    parent_ids = {row.get('parent_id') for row in task_preview}
    waybills = list(report.get('waybills', []))
    preview = list(waybills[:50])
    preview_ids = {row.get('source_id') for row in preview}
    preview.extend(row for row in waybills if row.get('source_id') in parent_ids - preview_ids)
    result = {
        'uat_import': True,
        'from_date': report.get('from_date', ''),
        'to_date': report.get('to_date', ''),
        'limited': bool(report.get('limited')),
        'waybill_count': report.get('waybill_count', len(waybills)),
        'waybill_task_count': len(tasks),
        'repair_sheet_count': report.get('repair_sheet_count', len(report.get('repair_sheets', []))),
        'source_stats': report.get('source_stats', []),
        'waybills': preview,
        'waybill_tasks': task_preview,
        'repair_sheets': list(report.get('repair_sheets', []))[:50],
        'sync_result': sync_result,
    }
    return result

def enqueue(connection, actor=None, metadata_only=False, positions=False, employees=False, timesheets=False,
            *, database=None, uat_discovery=False, uat_import_from=None, trust_certificate=None):
    # Conditional update is the cross-process claim, including SQLite deployments.
    now=timezone.now()
    from django.db import transaction
    with transaction.atomic():
        claimed=OneCConnection.objects.filter(pk=connection.pk).filter(active_until__isnull=True).update(active_until=now+timedelta(minutes=20))
        if not claimed:return None
        report=({'employees_import':True} if employees else {'positions_import':True} if positions else
            {'timesheets_import':True,'from_date':(timezone.localdate()-timedelta(days=60)).isoformat()} if timesheets else
            {'uat_import':True,'from_date':uat_import_from.isoformat()} if uat_import_from else
            {'uat_discovery':True} if uat_discovery else {'metadata_only':True} if metadata_only else {})
        return OneCDiagnosticRun.objects.create(connection=connection,created_by=actor,server=connection.server,
            database=database or connection.database,
            trust_certificate=connection.trust_certificate if trust_certificate is None else trust_certificate,
            report=report)


def process_queue(*,uat_only=False):
    now=timezone.now()
    processed=0
    if uat_only:
        uat_jobs=Q(report__uat_discovery=True)|Q(report__uat_import=True)
        stale_runs=OneCDiagnosticRun.objects.filter(uat_jobs,status__in=['QUEUED','RUNNING'],connection__active_until__lt=now)
        stale_ids=list(stale_runs.values_list('connection_id',flat=True).distinct())
        # A queued UAT read is still safe to execute after its claim expired. Only a
        # worker that actually entered RUNNING is considered interrupted.
        stale_runs.filter(status='RUNNING').update(status='ERROR',error='Запуск прерван или превышено время ожидания.',finished_at=now)
        OneCConnection.objects.filter(pk__in=stale_ids).update(active_until=None)
        queue=OneCDiagnosticRun.objects.filter(uat_jobs,status='QUEUED')
    else:
        stale=OneCConnection.objects.filter(active_until__lt=now)
        OneCDiagnosticRun.objects.filter(connection__in=stale,status__in=['QUEUED','RUNNING']).update(status='ERROR',error='Запуск прерван или превышено время ожидания.',finished_at=now)
        stale.update(active_until=None)
        from .one_c_schedules import enqueue_due_imports
        enqueue_due_imports(now)
        from .uat_sync import enqueue_due_uat
        enqueue_due_uat(now)
        for connection in OneCConnection.objects.filter(diagnostic_interval_minutes__gt=0,active_until__isnull=True):
            last=connection.runs.exclude(report__has_key='positions_import').exclude(report__has_key='employees_import').exclude(report__has_key='timesheets_import').exclude(report__has_key='uat_discovery').order_by('-created_at').first()
            if last is None or last.created_at+timedelta(minutes=connection.diagnostic_interval_minutes)<=now:enqueue(connection)
        queue=OneCDiagnosticRun.objects.filter(status='QUEUED')
    for run in queue.order_by('created_at'):
        if not OneCDiagnosticRun.objects.filter(pk=run.pk,status='QUEUED').update(status='RUNNING'):continue
        processed+=1
        employees_import=bool(run.report.get('employees_import'))
        timesheets_import=bool(run.report.get('timesheets_import'))
        uat_discovery=bool(run.report.get('uat_discovery'))
        uat_import=bool(run.report.get('uat_import'))
        try:
            if os.name!='nt':raise RuntimeError('Диагностика MS SQL с Windows-аутентификацией доступна на Windows-сервере портала.')
            root=Path(settings.CONFIG_DIR)
            command=['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(Path(settings.BASE_DIR)/'ops/diagnose-1c.ps1'),'-Root',str(root),'-RunHere','-PythonPath',__import__('sys').executable,'-Server',run.server,'-Database',run.database,'-RunId',run.pk.hex]
            metadata_only=bool(run.report.get('metadata_only'))
            if metadata_only:command.append('-MetadataOnly')
            if uat_discovery:command.append('-UatDiscovery')
            if uat_import:
                command.extend(['-UatImport','-UatFromDate',run.report['from_date']])
            if timesheets_import:
                from .one_c_timesheets import source_mapping
                mapping=source_mapping(run.connection)
                if not mapping:raise ValidationError('Диагностика ЗУП не определила однозначный источник табеля рабочего времени.')
                directory=root/'.runtime/1c-diagnostics'/run.pk.hex;directory.mkdir(parents=True,exist_ok=True)
                mapping_path=directory/'timesheet-mapping.json';mapping_path.write_text(json.dumps(mapping,ensure_ascii=False),encoding='utf-8')
                command.extend(['-TimesheetsImport','-TimesheetsFromDate',run.report['from_date'],
                    '-TimesheetMappingPath',str(mapping_path)])
            positions_import=bool(run.report.get('positions_import'))
            if positions_import:
                from .one_c_positions import source_confirmed
                if not source_confirmed(run.connection):raise ValidationError('Подтвердите структуру штатного расписания диагностикой ЗУП.')
                command.append('-PositionsImport')
            employees_import=bool(run.report.get('employees_import'))
            if employees_import:
                from .one_c_employees import source_confirmed,phone_mapping,phone_mapping_hint
                if not source_confirmed(run.connection):raise ValidationError('Сначала подтвердите структуру сотрудников диагностикой ЗУП.')
                command.append('-EmployeesImport')
                mapping=phone_mapping(run.connection)
                if not mapping:raise ValidationError('Диагностика ЗУП не определила источник телефона. Найдено: '+phone_mapping_hint(run.connection))
                directory=root/'.runtime/1c-diagnostics'/run.pk.hex;directory.mkdir(parents=True,exist_ok=True)
                mapping_path=directory/'phone-mapping.json';mapping_path.write_text(json.dumps(mapping,ensure_ascii=False),encoding='utf-8')
                command.extend(['-PhoneMappingPath',str(mapping_path)])
            if run.trust_certificate:command.append('-TrustServerCertificate')
            subprocess.run(command,timeout=900,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False,creationflags=subprocess.CREATE_NO_WINDOW)
            directory=root/'.runtime/1c-diagnostics'/run.pk.hex
            status=json.loads((directory/'status.json').read_text(encoding='utf-8-sig'))
            if not status.get('ok'):raise RuntimeError(status.get('error','Ошибка диагностики.'))
            run.report=json.loads((directory/'report.json').read_text(encoding='utf-8-sig'))
            if uat_discovery:
                from .uat_sources import status as uat_source_status
                run.report['uat_discovery'] = True
                run.report['uat_source_ready'] = bool(uat_source_status(run.report)['ready'])
            if uat_import:
                run.report['uat_import']=True
                run.report['from_date']=run.report.get('from_date') or command[command.index('-UatFromDate')+1]
                from .uat_sync import apply_uat_report
                sync_result=apply_uat_report(run,run.report)
                run.report=compact_uat_import_report(run.report,sync_result)
            if timesheets_import:
                if run.report.get('timesheets_import') is not True:raise ValidationError('Обработчик 1С выполнил другое задание вместо загрузки табеля.')
                from .one_c_timesheets import apply_timesheets
                result=apply_timesheets(run,run.report)
                run.report={'timesheets_import':True,'from_date':run.report.get('from_date',''),
                    'to_date':run.report.get('to_date',''),'timesheets_result':result,
                    'source_table':run.report.get('source_table',''),'source_name':run.report.get('source_name','')}
            if positions_import:
                if run.report.get('positions_snapshot_version')!=2 or run.report.get('position_source',{}).get('table')!='dbo._Reference394':raise ValidationError('Обработчик вернул прежний источник должностей. Обновите проект и фоновый портал: должности загружаются только из штатного расписания.')
                from .one_c_positions import apply_names
                result=apply_names(run,run.report)
                run.report={'positions_import':True,'positions_result':result,'position_source':run.report.get('position_source',{}),'position_flags':run.report.get('position_flags',[])}
            if employees_import:
                if run.report.get('employees_import') is not True:raise ValidationError('Обработчик 1С выполнил другое задание вместо загрузки сотрудников. Обновите проект и фоновый портал, затем повторите запуск. Изменения не внесены.')
                if run.report.get('employees_card_version') != 8:raise ValidationError('Обработчик 1С вернул прежний формат списка без телефонов. Обновите проект и фоновый портал, затем повторите загрузку. Изменения не внесены.')
                from .one_c_employees import apply_employees
                result=apply_employees(run,run.report)
                run.report={'employees_import':True,'employees_result':result}
            if metadata_only:
                prior=run.connection.runs.filter(status='DONE',server=run.server,database=run.database).exclude(pk=run.pk).exclude(report__has_key='positions_import').exclude(report__has_key='employees_import').exclude(report__has_key='timesheets_import').order_by('-created_at').first()
                if prior:
                    for key in ['candidates','reference_tables_checked','search_terms','sample_limit']:
                        if key in prior.report:run.report[key]=prior.report[key]
                    run.report['source_diagnostic_id']=str(prior.pk)
                run.report['metadata_only']=True
            run.status='DONE'
        except Exception as exc:
            if employees_import:run.report={'employees_import':True}
            elif timesheets_import:
                run.report = {key: run.report[key] for key in (
                    'from_date', 'to_date', 'source_table', 'source_name', 'last_date',
                    'date_column', 'date_offset', 'inactive_only') if key in run.report}
                run.report['timesheets_import'] = True
            elif uat_discovery:run.report={'uat_discovery':True}
            elif uat_import:run.report={'uat_import':True,'from_date':run.report.get('from_date','')}
            run.status='ERROR'
            run.error=(' '.join(exc.messages) if timesheets_import and isinstance(exc, ValidationError) else str(exc))[:4000]
        finally:
            run.finished_at=timezone.now();run.save(update_fields=['status','error','report','finished_at'])
            OneCConnection.objects.filter(pk=run.connection_id).update(active_until=None)
    return processed


@login_required
def integration(request):
    require_roles(request.user,{'ADMIN'})
    connection,_=OneCConnection.objects.get_or_create(company_id=request.user.company_id)
    form=ConnectionForm(instance=connection)
    mapping_error=None
    if request.method=='POST':
        if request.POST.get('action')=='save':
            form=ConnectionForm(request.POST,instance=connection)
            if form.is_valid():
                connection=form.save(commit=False)
                connection.save(update_fields=list(form.fields))
                messages.success(request,'Настройки 1С сохранены.')
                return redirect('accounts:one_c')
        elif request.POST.get('action')=='mapping':
            from .one_c_catalog import parse_mapping
            upload=request.FILES.get('mapping')
            try:
                if not upload or upload.size>32*1024*1024:raise ValidationError('Выберите JSON-файл до 32 МБ.')
                report_run=connection.runs.filter(status='DONE',server=connection.server,database=connection.database).exclude(report__has_key='positions_import').exclude(report__has_key='employees_import').exclude(report__has_key='timesheets_import').order_by('-created_at').first()
                if not report_run:raise ValidationError('Сначала выполните диагностику текущего подключения.')
                labels=parse_mapping(json.loads(upload.read().decode('utf-8-sig')),report_run.report)
                existing=connection.metadata_labels if (connection.metadata_server,connection.metadata_database)==(connection.server,connection.database) else {}
                connection.metadata_labels={**existing,**labels};connection.metadata_server=connection.server;connection.metadata_database=connection.database
                connection.save(update_fields=['metadata_labels','metadata_server','metadata_database'])
                from apps.audit.models import AuditLog
                AuditLog.objects.create(user=request.user,action='UPDATE',entity_type='accounts.onecconnection',entity_id=str(connection.pk),new_value={'mapped_tables':len(connection.metadata_labels),'company_id':request.user.company_id},comment='Импорт соответствий метаданных 1С')
                messages.success(request,f'Загружено соответствий таблиц: {len(labels)}.')
                return redirect('accounts:one_c')
            except (ValueError,UnicodeError,ValidationError) as exc:mapping_error='; '.join(exc.messages) if isinstance(exc,ValidationError) else 'Не удалось прочитать JSON-файл.'
        elif request.POST.get('action') in {'diagnose','metadata_retry'}:
            run=enqueue(connection,request.user,metadata_only=request.POST.get('action')=='metadata_retry')
            messages.success(request,'Диагностика поставлена в очередь. Фоновый обработчик начнёт её в течение минуты.' if run else 'Диагностика уже ожидает запуска или выполняется.')
            return redirect('accounts:one_c_jobs')
    runs=list(connection.runs.defer('report').order_by('-created_at')[:20])
    latest=connection.runs.filter(status='DONE',server=connection.server,database=connection.database).exclude(report__has_key='positions_import').exclude(report__has_key='employees_import').exclude(report__has_key='timesheets_import').order_by('-created_at').first()
    manual_labels=connection.metadata_labels if (connection.metadata_server,connection.metadata_database)==(connection.server,connection.database) else {}
    from .one_c_catalog import catalogue,TYPES
    from django.core.paginator import Paginator
    query=request.GET.get('q','').strip()[:200]
    kind=request.GET.get('type','')
    if kind not in dict(TYPES):kind=''
    report=latest.report if latest else {}
    labels=dict(report.get('metadata_labels',{}))
    for key,manual in manual_labels.items():
        previous=labels.get(key,{})
        labels[key]={**previous,**manual,'columns':{**previous.get('columns',{}),**manual.get('columns',{})}}
    all_rows,type_counts,total=catalogue(report,labels)
    structures={row['key']:row for row in all_rows}
    rows,_,_=catalogue(report,labels,query,kind)
    page=Paginator(rows,75).get_page(request.GET.get('page'))
    groups=[]
    for row in page:
        row['type_label']=dict(TYPES)[row['type']]
        if not groups or groups[-1]['type']!=row['type']:groups.append({'type':row['type'],'label':row['type_label'],'rows':[]})
        groups[-1]['rows'].append(row)
    for candidate in report.get('candidates',[]):
        structure=structures.get(str(candidate.get('schema','dbo'))+'.'+str(candidate.get('table','')),{})
        candidate['name']=structure.get('name','')
        candidate['columns']=structure.get('columns',[])
    params=request.GET.copy();params.pop('page',None)
    return render(request,'accounts/one_c.html',{'form':form,'connection':connection,'runs':runs,'latest':latest,'pending':any(r.status in {'QUEUED','RUNNING'} for r in runs),'catalogue_groups':groups,'catalogue_page':page,'catalogue_total':total,'catalogue_query':query,'catalogue_type':kind,'type_counts':type_counts,'catalogue_params':params.urlencode(),'mapping_error':mapping_error,'mapped_count':len(labels)})

@login_required
def table_structure(request, schema, table):
    require_roles(request.user,{'ADMIN'})
    from django.http import Http404
    from .one_c_catalog import catalogue
    if request.method not in {'GET','POST'} or request.method=='POST' and request.POST.get('action')!='import_positions':
        from django.http import HttpResponseNotAllowed
        return HttpResponseNotAllowed(['GET','POST'])
    connection=OneCConnection.objects.filter(company=request.user.company).first()
    if not connection:raise Http404('Подключение не настроено.')
    latest=connection.runs.filter(status='DONE',server=connection.server,database=connection.database).exclude(report__has_key='positions_import').exclude(report__has_key='employees_import').exclude(report__has_key='timesheets_import').order_by('-created_at').first()
    if not latest:raise Http404('Нет результата диагностики для этого подключения.')
    labels=dict(latest.report.get('metadata_labels',{}))
    if (connection.metadata_server,connection.metadata_database)==(connection.server,connection.database):
        for key,manual in connection.metadata_labels.items():
            previous=labels.get(key,{})
            labels[key]={**previous,**manual,'columns':{**previous.get('columns',{}),**manual.get('columns',{})}}
    rows,_,_=catalogue(latest.report,labels)
    selected=next((row for row in rows if row['schema']==schema and row['table']==table),None)
    if selected is None:raise Http404('Таблица отсутствует в текущей диагностике.')
    from .one_c_positions import supported
    can_import_positions=supported(selected)
    if request.method=='POST':
        if not can_import_positions or request.POST.get('action')!='import_positions':
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied('Загрузка доступна только для подтверждённого справочника должностей.')
        run=enqueue(connection,request.user,positions=True)
        messages.success(request,'Загрузка должностей поставлена в очередь.' if run else 'Уже выполняется задание 1С. Дождитесь окончания и повторите загрузку.')
        return redirect('accounts:one_c_jobs')
    return render(request,'accounts/one_c_table.html',{'table':selected,'connection':connection,'latest':latest,'can_import_positions':can_import_positions})
