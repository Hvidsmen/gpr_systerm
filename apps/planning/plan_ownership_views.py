from django import forms
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from core.permissions import require_roles
from .models import DailySchedule, GlobalPlanVersion
from .plan_ownership import assign, eligible_planners


class PlannerForm(forms.Form):
    planner = forms.ModelChoiceField(queryset=None, label='Ответственный планировщик')

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['planner'].queryset = eligible_planners(owner)
        self.fields['planner'].initial = owner.planner_id
        self.fields['planner'].widget.attrs['class'] = 'form-select'
        self.fields['planner'].help_text = (
            'Сначала показаны планировщики, которым назначен этот объект, затем планировщики '
            'с доступом ко всем объектам компании.'
        )


class PlannerAssign(View):
    model = None
    kind = ''

    def owner(self, request, pk):
        return get_object_or_404(
            self.model.objects.select_related('created_by', 'planner', 'construction_object'),
            pk=pk, company=request.user.company)

    def display(self, request, pk, bound=False):
        require_roles(request.user, {'ADMIN'})
        owner = self.owner(request, pk)
        form = PlannerForm(request.POST if bound else None, owner=owner)
        if bound and form.is_valid():
            owner, changed = assign(request.user, owner, form.cleaned_data['planner'])
            messages.success(request, 'Ответственный планировщик изменён.' + (
                f' Переназначено активных заданий: {changed}.' if changed else ''))
            if self.kind == 'smg':
                return redirect('planning:daily_schedule_detail', pk=owner.pk)
            return redirect('planning:workspace_edit' if owner.workspace_id else 'planning:global_detail', pk=owner.pk)
        return render(request, 'planning/plan_planner_form.html', {
            'form': form, 'owner': owner, 'kind': self.kind,
        })

    def get(self, request, pk):
        return self.display(request, pk)

    def post(self, request, pk):
        return self.display(request, pk, True)


class GprPlannerAssign(PlannerAssign):
    model = GlobalPlanVersion
    kind = 'gpr'


class SmgPlannerAssign(PlannerAssign):
    model = DailySchedule
    kind = 'smg'
