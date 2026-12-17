"""Equipment categories for GPR, model variants for daily SMG."""
from django.db.models import Q
from .models import EquipmentType

def gpr_types(queryset, obj=None):
    """Return active root records explicitly available for planning.

    A catalogue review can remain attached after an administrator reactivates
    a record.  The catalogue UI promises that an active root is available in
    GPR and SMG, so an old review status must not silently hide it from plan
    selectors.
    """
    if not getattr(obj, "is_external", False):
        queryset = queryset.filter(is_external=False)
    return queryset.filter(parent__isnull=True, is_active=True)

def smg_types(queryset):
    # Existing catalogues without variants remain usable.
    return queryset.filter(Q(parent__isnull=False)|Q(model_variants__isnull=True)).distinct()
