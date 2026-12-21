from core.catalogue_excel import CatalogueExcelMixin
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.contrib import messages
from django.views.generic import ListView, DetailView, CreateView, UpdateView, DeleteView
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _
from datetime import timedelta
from .models import Project, ConstructionObject, Section
from .forms import ProjectForm, ConstructionObjectForm, SectionForm


from core.mixins import CompanyScopedMixin
from core.permissions import object_scope_is_unrestricted, scope_queryset, role_code

class ProjectListView(CatalogueExcelMixin, CompanyScopedMixin, ListView):
    model = Project
    template_name = 'projects/project_list.html'
    context_object_name = 'projects'
    paginate_by = 20


class ProjectDetailView(CompanyScopedMixin, DetailView):
    model = Project
    template_name = 'projects/project_detail.html'
    context_object_name = 'project'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['construction_objects'] = scope_queryset(self.object.construction_objects.all(), self.request.user)
        return context


class ProjectCreateView(CompanyScopedMixin, CreateView):
    model = Project
    form_class = ProjectForm
    template_name = 'projects/project_form.html'
    success_url = reverse_lazy('projects:project_list')

    def form_valid(self, form):
        form.instance.company = self.get_company()
        messages.success(self.request, _('Проект успешно создан!'))
        return super().form_valid(form)


class ProjectUpdateView(CompanyScopedMixin, UpdateView):
    model = Project
    form_class = ProjectForm
    template_name = 'projects/project_form.html'
    success_url = reverse_lazy('projects:project_list')

    def form_valid(self, form):
        messages.success(self.request, _('Проект успешно обновлен!'))
        return super().form_valid(form)


class ProjectDeleteView(CompanyScopedMixin, DeleteView):
    model = Project
    template_name = 'projects/project_confirm_delete.html'

    def get_queryset(self):
        queryset = super().get_queryset()
        if role_code(self.request.user) == 'PLANNER' and not object_scope_is_unrestricted(self.request.user):
            # Deleting a project would cascade into every object, including hidden ones.
            other_objects = ConstructionObject.objects.filter(company=self.request.user.company).exclude(pk__in=self.request.user.assigned_objects.values('pk'))
            queryset = queryset.exclude(construction_objects__in=other_objects)
        return queryset
    success_url = reverse_lazy('projects:project_list')

    def delete(self, request, *args, **kwargs):
        messages.success(request, _('Проект успешно удален!'))
        return super().delete(request, *args, **kwargs)


class ConstructionObjectListView(CatalogueExcelMixin, CompanyScopedMixin, ListView):
    template_name = 'projects/object_list.html'
    context_object_name = 'construction_objects'
    paginate_by = 20

    def get_queryset(self):
        self.project = get_object_or_404(scope_queryset(Project.objects.all(), self.request.user), pk=self.kwargs['project_pk'])
        return scope_queryset(ConstructionObject.objects.filter(project=self.project), self.request.user)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['project'] = self.project
        return context


class ConstructionObjectCreateView(CompanyScopedMixin, CreateView):
    model = ConstructionObject
    form_class = ConstructionObjectForm
    template_name = 'projects/object_form.html'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        project = get_object_or_404(scope_queryset(Project.objects.all(), self.request.user), pk=self.kwargs['project_pk'])
        kwargs['instance'] = ConstructionObject(company=project.company, project=project)
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['project'] = get_object_or_404(scope_queryset(Project.objects.all(), self.request.user), pk=self.kwargs['project_pk'])
        return context

    def form_valid(self, form):
        project = get_object_or_404(scope_queryset(Project.objects.all(), self.request.user), pk=self.kwargs['project_pk'])
        form.instance.project = project
        form.instance.company = project.company
        messages.success(self.request, _('Объект успешно создан!'))
        return super().form_valid(form)

    def get_success_url(self):
        return reverse_lazy('projects:object_list', kwargs={'project_pk': self.kwargs['project_pk']})


from django.views.generic import UpdateView, CreateView, DeleteView
from django.contrib import messages
from django.urls import reverse_lazy
from django.shortcuts import get_object_or_404

from .models import Section, ConstructionObject
from .forms import SectionForm


class SectionListView(CatalogueExcelMixin, CompanyScopedMixin, ListView):
    """Список разделов строительного объекта."""
    model = Section
    template_name = 'projects/section_list.html'
    context_object_name = 'sections'

    def dispatch(self, request, *args, **kwargs):
        object_id = kwargs.get('pk') or kwargs.get('object_id')
        if not object_id:
            raise Http404("ID объекта не указан")

        self.construction_object = get_object_or_404(
            scope_queryset(ConstructionObject.objects.all(), request.user),
            pk=object_id
        )
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):
        return Section.objects.filter(
            company=self.request.user.company,
            construction_object=self.construction_object
        ).order_by('code')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['construction_object'] = self.construction_object
        context['project_pk'] = self.construction_object.project_id  # ← ДОБАВЛЕНО
        return context

class SectionCreateView(CompanyScopedMixin, CreateView):
    model = Section
    form_class = SectionForm
    template_name = 'projects/section_form.html'

    def dispatch(self, request, *args, **kwargs):
        object_id = kwargs.get('pk') or kwargs.get('object_id')
        self.construction_object = get_object_or_404(
            scope_queryset(ConstructionObject.objects.all(), request.user), pk=object_id
        )
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['instance'] = Section(
            company=self.get_company(),
            construction_object=self.construction_object,
        )
        return kwargs

    def get_success_url(self):
        return reverse_lazy(
            'projects:section_list',
            kwargs={'pk': self.construction_object.pk},
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['construction_object'] = self.construction_object
        context['project_pk'] = self.construction_object.project_id  # ← ДОБАВЛЕНО
        context['title'] = 'Новый раздел'
        return context


class SectionUpdateView(CompanyScopedMixin, UpdateView):
    """Редактирование раздела."""
    model = Section
    pk_url_kwarg = 'section_pk'
    form_class = SectionForm
    template_name = 'projects/section_form.html'

    def get_object(self, queryset=None):
        """Получаем раздел, проверяя принадлежность объекту."""
        section = super().get_object(queryset)
        # Проверяем, что раздел принадлежит нужному объекту
        object_id = self.kwargs.get('pk') or self.kwargs.get('object_id')
        if section.construction_object_id != int(object_id):
            raise Http404("Раздел не принадлежит этому объекту")
        return section

    def form_valid(self, form):
        messages.success(self.request, f'Раздел "{form.instance.name}" обновлён!')
        return super().form_valid(form)

    def get_success_url(self):
        return reverse_lazy(
            'projects:section_list',
            kwargs={'pk': self.object.construction_object_id}
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['construction_object'] = self.object.construction_object
        context['project_pk'] = self.object.construction_object.project_id  # ← ДОБАВЛЕНО
        context['title'] = f'Редактирование раздела "{self.object.name}"'
        return context


class SectionDeleteView(CompanyScopedMixin, DeleteView):
    """Удаление раздела."""
    model = Section
    pk_url_kwarg = 'section_pk'
    template_name = 'projects/section_confirm_delete.html'

    def get_object(self, queryset=None):
        section = super().get_object(queryset)
        object_id = self.kwargs.get('pk') or self.kwargs.get('object_id')
        if section.construction_object_id != int(object_id):
            raise Http404("Раздел не принадлежит этому объекту")
        return section

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['project_pk'] = self.object.construction_object.project_id  # ← ДОБАВЛЕНО
        return context

    def get_success_url(self):
        return reverse_lazy(
            'projects:section_list',
            kwargs={'pk': self.object.construction_object_id}
        )

    def delete(self, request, *args, **kwargs):
        section = self.get_object()
        name = section.name
        messages.success(request, f'Раздел "{name}" удалён!')
        return super().delete(request, *args, **kwargs)


class ConstructionObjectUpdateView(CompanyScopedMixin, UpdateView):
    model = ConstructionObject
    form_class = ConstructionObjectForm
    template_name = 'projects/object_form.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['project'] = self.object.project
        return context

    def get_success_url(self):
        return reverse_lazy('projects:object_list', kwargs={'project_pk': self.object.project_id})

    def form_valid(self, form):
        messages.success(self.request, 'Объект обновлён.')
        return super().form_valid(form)


class ConstructionObjectDeleteView(CompanyScopedMixin, DeleteView):
    model = ConstructionObject
    template_name = 'projects/object_confirm_delete.html'

    def has_dependencies(self):
        return any(
            relation.related_model.objects.filter(**{relation.field.name: self.object}).exists()
            for relation in self.object._meta.related_objects if relation.one_to_many
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['has_dependencies'] = kwargs.get('has_dependencies', self.has_dependencies())
        return context

    def get_success_url(self):
        return reverse_lazy('projects:object_list', kwargs={'project_pk': self.object.project_id})

    def form_valid(self, form):
        from django.db import transaction
        from django.db.models.deletion import ProtectedError
        with transaction.atomic():
            self.object = self.get_queryset().select_for_update().get(pk=self.object.pk)
            if self.has_dependencies():
                return self.render_to_response(self.get_context_data(form=form), status=400)
            try:
                with transaction.atomic():
                    response = super().form_valid(form)
            except ProtectedError:
                return self.render_to_response(self.get_context_data(form=form, has_dependencies=True), status=400)
        messages.success(self.request, 'Объект удалён.')
        return response
