"""Dynamic approval-pool availability based on the imported ZUP timesheet."""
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
    from .one_c_timesheets import attendance_state
    state = attendance_state(company, day or timesheet_day(), linked_employee_ids)
    # Never exclude approvers when the 1C import did not confirm full coverage
    # for the checked day. A failed or delayed exchange must not stop approvals.
    if not state['loaded']:
        return people
    return [user for user in people if user.timesheet_employee_id in state['present']]
