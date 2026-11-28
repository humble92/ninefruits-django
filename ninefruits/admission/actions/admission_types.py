from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from ninefruits.admission.enums import ApplicationStatus
from ninefruits.admission.models import ADMISSION_TYPE_LOOKUP, AdmissionCycle, Application
from ninefruits.audit.logger import audit
from ninefruits.institution.models import LookupValue
from ninefruits.security.enums import Permission


def resolve_admission_type(cycle: AdmissionCycle, type_id: int | None, *, required: bool = False) -> int | None:
    configured = list(cycle.admission_types.filter(lookup_type__code=ADMISSION_TYPE_LOOKUP))
    if not configured:
        if type_id is not None and not LookupValue.objects.of_type(ADMISSION_TYPE_LOOKUP).filter(pk=type_id).exists():
            raise ValidationError({"admission_type_id": _("Select an admission type allowed for this cycle.")})
        return type_id

    active = {choice.pk for choice in configured if choice.is_active}
    if len(configured) == 1 and active:
        return configured[0].pk
    if (type_id is None and required) or (type_id is not None and type_id not in active):
        raise ValidationError({"admission_type_id": _("Select an admission type allowed for this cycle.")})
    return type_id


class SetApplicationAdmissionType:
    @staticmethod
    def can_change(application: Application) -> bool:
        return application.student_record_id is None and application.status in {
            ApplicationStatus.SUBMITTED,
            ApplicationStatus.UNDER_REVIEW,
            ApplicationStatus.ADMITTED,
            ApplicationStatus.CONFIRMED,
        }

    @transaction.atomic
    def handle(self, application: Application, type_id: int, reason: str, actor: Any) -> None:
        if not application.is_in_scope_of(actor, Permission.APPLICATIONS_REVIEW):
            raise PermissionDenied
        current = Application.objects.select_for_update().get(pk=application.pk)
        if not current.is_in_scope_of(actor, Permission.APPLICATIONS_REVIEW) or not self.can_change(current):
            raise PermissionDenied
        if not reason.strip():
            raise ValidationError({"reason": _("This field is required.")})
        if not current.admission_cycle.staff_admission_types().filter(pk=type_id).exists():
            raise ValidationError({"admission_type_id": _("Select an admission type allowed for this cycle.")})

        previous = current.admission_type_id
        current.admission_type_id = type_id
        current.save(update_fields=["admission_type", "updated_at"])
        audit(
            "application.admission_type_changed",
            current,
            reason=reason,
            properties={"previous_admission_type_id": previous, "admission_type_id": type_id},
            causer=actor,
        )
