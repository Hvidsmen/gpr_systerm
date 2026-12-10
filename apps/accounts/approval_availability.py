"""Dynamic approval-pool availability based on the completed daily timesheet."""
from datetime import timedelta

from django.utils import timezone


def timesheet_day():
    """The last completed calendar day used for a new approval route."""
    return timezone.localdate() - timedelta(days=1)


def available_approvers(users, company, *, day=None):
    """Keep configured approvers whose linked employee was present in the timesheet.

    Existing companies can link accounts gradually: until a pool contains at least one
    explicit employee link, its legacy behaviour is retained. As soon as links are
    configured for a pool, unlinked and absent users are excluded from new routes.
    """
    people = list(users)
    linked_employee_ids = {
        user.timesheet_employee_id for user in people if user.timesheet_employee_id
    }
    if not linked_employee_ids:
        return people
    from apps.production.dispatch_models import EmployeeActivity
    present = set(EmployeeActivity.objects.filter(
        company=company,
        date=day or timesheet_day(),
        employee_id__in=linked_employee_ids,
    ).values_list('employee_id', flat=True))
    return [user for user in people if user.timesheet_employee_id in present]
