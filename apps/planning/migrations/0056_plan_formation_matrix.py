from django.db import migrations, models
import django.db.models.deletion


def seed_rules(apps, schema_editor):
    Company=apps.get_model('accounts','Company')
    Rule=apps.get_model('planning','PlanFormationRule')
    Legacy=apps.get_model('planning','PlanLaborGroupPermission')
    rows=[]
    for company in Company.objects.all():
        for process in ('GPR','SMG'):
            for role in ('MANAGER','SITE_CHIEF'):
                for kind in ('labor','equipment','fuel'):
                    rows.append(Rule(company_id=company.pk,process=process,role_code=role,resource_kind=kind))
            for kind in ('equipment','fuel'):
                rows.append(Rule(company_id=company.pk,process=process,role_code='TECH_HEAD',resource_kind=kind))
            for permission in Legacy.objects.filter(company_id=company.pk):
                rows.append(Rule(company_id=company.pk,process=process,role_code=permission.role_code,
                    resource_kind='labor',group_id=permission.group_id))
    Rule.objects.bulk_create(rows)


class Migration(migrations.Migration):
    dependencies=[('planning','0055_collaborative_plan_formation')]
    operations=[
        migrations.CreateModel(
            name='PlanFormationRule',
            fields=[
                ('id',models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
                ('created_at',models.DateTimeField(auto_now_add=True,db_index=True,verbose_name='created at')),
                ('updated_at',models.DateTimeField(auto_now=True,verbose_name='updated at')),
                ('process',models.CharField(choices=[('GPR','ГПР'),('SMG','СМГ')],max_length=10,verbose_name='Процесс')),
                ('role_code',models.CharField(choices=[('MANAGER','Руководитель проекта'),('SITE_CHIEF','Начальник участка'),('TECH_HEAD','Техническая служба'),('SBO_HEAD','Служба СБО')],max_length=20,verbose_name='Роль портала')),
                ('resource_kind',models.CharField(choices=[('labor','Люди / должности'),('equipment','Техника'),('fuel','ГСМ')],max_length=20,verbose_name='Раздел плана')),
                ('can_add',models.BooleanField(default=True,verbose_name='Добавление')),
                ('can_edit',models.BooleanField(default=True,verbose_name='Изменение')),
                ('can_delete',models.BooleanField(default=True,verbose_name='Удаление')),
                ('changed_by',models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.SET_NULL,related_name='+',to='accounts.user',verbose_name='Изменил')),
                ('company',models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name='%(class)s_set',to='accounts.company',verbose_name='company')),
                ('construction_object',models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.CASCADE,related_name='plan_formation_rules',to='projects.constructionobject',verbose_name='Строительный объект')),
                ('group',models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.CASCADE,related_name='plan_formation_rules',to='resources.brigadegroup',verbose_name='Группа должностей')),
            ],
            options={'ordering':['process','role_code','resource_kind','construction_object_id','group__sort_order','group__name','pk']},
        ),
        migrations.RunPython(seed_rules,migrations.RunPython.noop),
    ]
