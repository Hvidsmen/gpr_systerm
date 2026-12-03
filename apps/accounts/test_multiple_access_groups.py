from django.test import TestCase

from apps.projects.models import ConstructionObject, Project
from core.permissions import require_roles, role_codes
from .access_groups import map_directory_group
from .forms import CompanyUserAccessForm
from .models import AccessGroup, Company, Role, User


class MultipleAccessGroupsTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(name='Несколько групп')
        self.manager = Role.objects.get(code='MANAGER')
        self.security = Role.objects.get(code='SECURITY_HEAD')
        project = Project.objects.create(company=self.company, name='Проект multi')
        self.first_object = ConstructionObject.objects.create(company=self.company, project=project, name='Объект 1')
        self.second_object = ConstructionObject.objects.create(company=self.company, project=project, name='Объект 2')
        self.first = AccessGroup.objects.create(company=self.company, name='Руководители multi', role=self.manager, ad_group_dn='CN=Managers,DC=test')
        self.second = AccessGroup.objects.create(company=self.company, name='СБ multi', role=self.security, ad_group_dn='CN=Security,DC=test')
        self.first.assigned_objects.add(self.first_object)
        self.second.assigned_objects.add(self.second_object)
        self.user = User.objects.create_user(username='multi-user', company=self.company)

    def test_roles_and_objects_are_united_and_recalculated(self):
        self.user.access_groups.set([self.first, self.second])
        self.user.refresh_from_db()
        self.assertEqual(role_codes(self.user), {'MANAGER', 'SECURITY_HEAD'})
        self.assertSetEqual(set(self.user.assigned_objects.all()), {self.first_object, self.second_object})
        require_roles(self.user, {'SECURITY_HEAD'})

        self.user.access_groups.remove(self.first)
        self.user.refresh_from_db()
        self.assertEqual(role_codes(self.user), {'SECURITY_HEAD'})
        self.assertSetEqual(set(self.user.assigned_objects.all()), {self.second_object})

    def test_ad_membership_can_map_several_groups(self):
        map_directory_group(self.user, {'group_dns': [self.first.ad_group_dn, self.second.ad_group_dn]})
        self.user.refresh_from_db()
        self.assertSetEqual(set(self.user.access_groups.all()), {self.first, self.second})
        self.assertTrue(self.user.access_group_from_ad)

    def test_user_form_saves_several_groups(self):
        form = CompanyUserAccessForm({
            'first_name': 'Иван',
            'last_name': 'Иванов',
            'access_groups': [self.first.pk, self.second.pk],
            'is_active': 'on',
        }, company=self.company, instance=self.user)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.user.refresh_from_db()
        self.assertSetEqual(set(self.user.access_groups.all()), {self.first, self.second})
