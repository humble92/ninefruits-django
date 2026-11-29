from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from decimal import Decimal, InvalidOperation
from pathlib import PurePath
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from ninefruits.audit.logger import audit
from ninefruits.media.models import Media
from ninefruits.media.services import (
    SNIFF_BYTES,
    MediaError,
    add_media,
    delete_media,
    remove_media_files,
    sniff_mime_type,
)
from ninefruits.offering.models import Section, Syllabus

TEXT_PARTS = ("overview", "objectives", "materials", "policies")


def _required(name: str) -> str:
    return _("The %(attribute)s field is required.") % {"attribute": name.replace("_", " ")}


def _validate(language: str, content: Mapping[str, Any]) -> dict[str, Any]:
    """The original's validation rules, keyed like Laravel (``weekly_plan.0.week``)."""
    errors: dict[str, str] = {}
    language = (language or "").strip()
    if not language:
        errors["language"] = _required("language")
    elif len(language) > 16:
        errors["language"] = _("The %(attribute)s field must not be greater than %(max)s characters.") % {
            "attribute": "language",
            "max": 16,
        }
    data: dict[str, Any] = {}
    for part in TEXT_PARTS:
        value = content.get(part)
        if value in (None, ""):
            data[part] = None
            continue
        if not isinstance(value, str):
            errors[part] = _("The %(attribute)s field must be a string.") % {"attribute": part}
        elif len(value) > 5000:
            errors[part] = _("The %(attribute)s field must not be greater than %(max)s characters.") % {
                "attribute": part,
                "max": 5000,
            }
        data[part] = value

    assessment = list(content.get("assessment") or [])
    if len(assessment) > 20:
        errors["assessment"] = _("The %(attribute)s field must not have more than %(max)s items.") % {
            "attribute": "assessment",
            "max": 20,
        }
    items = []
    for index, row in enumerate(assessment):
        item = str((row or {}).get("item") or "").strip()
        weight: Any = (row or {}).get("weight")
        if not item:
            errors[f"assessment.{index}.item"] = _required(f"assessment.{index}.item")
        elif len(item) > 255:
            errors[f"assessment.{index}.item"] = _(
                "The %(attribute)s field must not be greater than %(max)s characters."
            ) % {"attribute": f"assessment.{index}.item", "max": 255}
        if weight in ("", None):
            weight = None
        else:
            try:
                number = Decimal(str(weight))
            except InvalidOperation:
                number = None
            if number is None or not Decimal(0) <= number <= Decimal(100):
                errors[f"assessment.{index}.weight"] = _(
                    "The %(attribute)s field must be between %(min)s and %(max)s."
                ) % {"attribute": f"assessment.{index}.weight", "min": 0, "max": 100}
            else:
                weight = int(number) if number == number.to_integral_value() else float(number)
        items.append({"item": item, "weight": weight})

    weekly = list(content.get("weekly_plan") or [])
    if len(weekly) > 30:
        errors["weekly_plan"] = _("The %(attribute)s field must not have more than %(max)s items.") % {
            "attribute": "weekly_plan",
            "max": 30,
        }
    weeks = []
    for index, row in enumerate(weekly):
        topic = str((row or {}).get("topic") or "").strip()
        raw_week = (row or {}).get("week")
        try:
            week = int(str(raw_week))
        except TypeError, ValueError:
            week = None
            errors[f"weekly_plan.{index}.week"] = _("The %(attribute)s field must be an integer.") % {
                "attribute": f"weekly_plan.{index}.week"
            }
        if week is not None and not 1 <= week <= 30:
            errors[f"weekly_plan.{index}.week"] = _("The %(attribute)s field must be between %(min)s and %(max)s.") % {
                "attribute": f"weekly_plan.{index}.week",
                "min": 1,
                "max": 30,
            }
        if not topic:
            errors[f"weekly_plan.{index}.topic"] = _required(f"weekly_plan.{index}.topic")
        elif len(topic) > 500:
            errors[f"weekly_plan.{index}.topic"] = _(
                "The %(attribute)s field must not be greater than %(max)s characters."
            ) % {"attribute": f"weekly_plan.{index}.topic", "max": 500}
        weeks.append({"week": week, "topic": topic})

    if errors:
        raise ValidationError(errors)
    return {"language": language, **data, "assessment": items, "weekly_plan": weeks}


def _validate_attachment(attachment: UploadedFile[bytes] | None, remove: bool) -> None:
    if attachment is None:
        return
    extension = PurePath(attachment.name or "").suffix.lower()
    if remove or attachment.size is None or attachment.size > Syllabus.ATTACHMENT_MAX_BYTES:
        raise _invalid_attachment()
    attachment.seek(0)
    mime = sniff_mime_type(attachment.read(SNIFF_BYTES))
    attachment.seek(0)
    if Syllabus.ATTACHMENT_TYPES.get(extension) != mime:
        raise _invalid_attachment()


def _invalid_attachment() -> ValidationError:
    return ValidationError(
        {"attachment": _("Choose a valid PDF or Word (.docx) file up to 10 MB, or remove the current file separately.")}
    )


class UpdateSyllabus:
    """The section's instructors (or staff who manage the section) write the syllabus and
    publish it for students. Changes after publishing stay published."""

    def __call__(
        self,
        section: Section,
        language: str,
        content: Mapping[str, Any],
        user: Any,
        publish: bool | None = None,
        *,
        attachment: UploadedFile[bytes] | None = None,
        remove_attachment: bool = False,
    ) -> Syllabus:
        if not section.is_taught_by(user) and not section.is_manageable_by(user):
            raise PermissionDenied
        data = _validate(language, content)
        _validate_attachment(attachment, remove_attachment)
        added: Media | None = None
        try:
            with transaction.atomic():
                # Serialize edits even when the section has no syllabus yet.
                Section.objects.select_for_update().get(pk=section.pk)
                syllabus = Syllabus.objects.filter(section_id=section.pk).first() or Syllabus(section=section)
                syllabus.language = data.pop("language")
                syllabus.content = data
                syllabus.updated_by_id = user.pk
                if publish is not None:
                    syllabus.published_at = (
                        (syllabus.published_at or timezone.now().replace(microsecond=0)) if publish else None
                    )
                syllabus.save()

                if attachment is not None or remove_attachment:
                    previous = list(syllabus.get_media(Syllabus.ATTACHMENT_COLLECTION))
                    previous_ids = [media.pk for media in previous]
                    if attachment is not None:
                        added = add_media(syllabus, attachment, Syllabus.ATTACHMENT_COLLECTION)
                    for media in previous:
                        delete_media(media, after_commit=True)
                    if added is not None or previous:
                        audit(
                            "syllabus.attachment_changed",
                            syllabus,
                            properties={"previous_media_ids": previous_ids, "media_id": added.pk if added else None},
                            causer=user,
                        )
        except MediaError as error:
            raise _invalid_attachment() from error
        except Exception:
            if added is not None:
                with suppress(OSError):
                    remove_media_files(added)
            raise
        return syllabus
