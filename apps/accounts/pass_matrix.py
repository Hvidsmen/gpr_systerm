from django import forms
from django.db import transaction

from .approval_assignments import eligible_users
from .models import PassTaskMatrix, User


class PassMatrixForm(forms.Form):
    mode = forms.ChoiceField(choices=[
        ('all', 'Все сотрудники СЭБ'),
        ('selected', 'Только выбранные сотрудники СЭБ'),
    ], widget=forms.RadioSelect, label='Кто получает задания')
    executors = forms.ModelMultipleChoiceField(
        queryset=User.objects.none(), required=False, label='Исполнители',
        widget=forms.SelectMultiple(attrs={'class': 'form-select', 'data-placeholder': 'Выберите сотрудников СЭБ'}),
        error_messages={'invalid_choice': 'Выберите действующих сотрудников СЭБ своей компании.'})

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.matrix = PassTaskMatrix.objects.filter(company=user.company).select_related('changed_by').first()
        people = eligible_users(user.company, {'SECURITY_HEAD'})
        self.fields['executors'].queryset = people
        self.fields['executors'].label_from_instance = lambda person: f'{person.full_name} ({person.username})'
        self.initial['mode'] = 'selected' if self.matrix and self.matrix.restricted else 'all'
        if self.matrix:
            self.initial['executors'] = list(self.matrix.executors.values_list('pk', flat=True))

    def clean(self):
        data = super().clean()
        if 'executors' in data:
            if data.get('mode') == 'selected' and not data['executors']:
                self.add_error('executors', 'Выберите хотя бы одного сотрудника СЭБ.')
            elif data.get('mode') == 'all' and data['executors']:
                self.add_error('mode', 'Для назначения сотрудников отметьте «Только выбранные сотрудники СЭБ».')
        return data

    @transaction.atomic
    def save(self):
        matrix, _ = PassTaskMatrix.objects.update_or_create(
            company=self.user.company,
            defaults={'restricted': self.cleaned_data['mode'] == 'selected', 'changed_by': self.user})
        matrix.executors.set(self.cleaned_data['executors'])
