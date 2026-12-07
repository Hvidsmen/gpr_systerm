"""Registry of the email templates that are active in outgoing mail."""

TEMPLATES=(
    {
        'code':'TASK','name':'Новое задание','category':'Задания',
        'description':'Уведомление исполнителю о новом или повторно отправленном задании.',
        'subject_example':'Новое задание: {{ название задания }}',
        'text_template':'planning/email/task.txt','html_template':'planning/email/task.html',
    },
    {
        'code':'APPROVAL','name':'Согласование','category':'Согласование',
        'description':'Письмо назначенному согласующему. Содержимое меняется в зависимости от процесса и этапа.',
        'subject_example':'Согласование: {{ название задания }}',
        'text_template':'accounts/email/approval.txt','html_template':'accounts/email/approval.html',
    },
    {
        'code':'MOVEMENT_APPROVAL','name':'Проверка заявок перевахты','category':'Согласование',
        'description':'Вариант действующего шаблона согласования для проверки заявок специалистом перевахты.',
        'subject_example':'Проверить заявки перевахты: {{ название задания }}',
        'text_template':'accounts/email/approval.txt','html_template':'accounts/email/approval.html',
    },
    {
        'code':'OBSERVER','name':'Наблюдение за согласованием','category':'Согласование',
        'description':'Информационное письмо общему наблюдателю без необходимости принимать решение.',
        'subject_example':'Наблюдение за согласованием: {{ название задания }}',
        'text_template':'accounts/email/approval_observer.txt','html_template':'accounts/email/approval_observer.html',
    },
    {
        'code':'INVITATION','name':'Приглашение в портал','category':'Приглашения',
        'description':'Первичное приглашение пользователя с адресом портала и логином Windows.',
        'subject_example':'Приглашение в портал «ЯДС ОС»',
        'text_template':'accounts/email/invitation.txt','html_template':'accounts/email/invitation.html',
    },
    {
        'code':'TRAINING_INVITATION','name':'Приглашение в учебную копию','category':'Приглашения',
        'description':'Приглашение участника в выбранную учебную группу.',
        'subject_example':'Приглашение в учебную копию «{{ название группы }}»',
        'text_template':'accounts/email/training_invitation.txt','html_template':'accounts/email/training_invitation.html',
    },
)
_BY_CODE={template['code']:template for template in TEMPLATES}


def definition(code):
    return _BY_CODE[code]


def subject(code,*,title='',group_name='',staging=False):
    prefix='[ТЕСТ] ' if staging else ''
    values={
        'TASK':'Новое задание: '+title,
        'APPROVAL':'Согласование: '+title,
        'MOVEMENT_APPROVAL':'Проверить заявки перевахты: '+title,
        'OBSERVER':'Наблюдение за согласованием: '+title,
        'INVITATION':'Приглашение в портал «ЯДС ОС»',
        'TRAINING_INVITATION':f'Приглашение в учебную копию «{group_name}»',
    }
    return (prefix+values[code])[:255]
