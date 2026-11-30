"""What the platform connectors share (original ``App\\Domain\\Lms\\Connectors\\Support``, ADR
0005-django-lms-connectors): the error type, the platform's credentials and options, how a section
and a user are described to every platform, OAuth 2.0 client credentials tokens and the HTTP call.

Common options (``platform.options``): ``id_prefix`` (default ``NF-``; course external ids are
``{prefix}S{section id}``, user ids ``{prefix}U{user id}``), ``locale`` (course titles), ``username``
(``email`` or ``external_id``), ``timeout`` (seconds, default 30), ``role_instructor`` /
``role_student`` (platform role per contract role)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

import httpx
from django.conf import settings
from django.core.cache import cache

if TYPE_CHECKING:
    from ninefruits.lms.models import LmsPlatform
    from ninefruits.offering.models import Section
    from ninefruits.security.models import User

#: Tests replace it with an ``httpx.MockTransport`` or use ``respx``.
transport: httpx.BaseTransport | None = None

INSTRUCTOR = "instructor"
STUDENT = "student"


class LmsConnectorError(RuntimeError):
    """A platform call that failed or a platform not configured for its driver. The message names
    the driver and the step and carries the platform's own error text (never the credentials)."""

    @classmethod
    def configuration(cls, driver: str, message: str) -> LmsConnectorError:
        return cls(f"[{driver}] {message}")

    @classmethod
    def request(cls, driver: str, step: str, response: httpx.Response, detail: str | None = None) -> LmsConnectorError:
        detail = _detail(response) if detail is None else detail
        return cls(f"[{driver}] {step} failed: HTTP {response.status_code}" + (f" {detail}" if detail else ""))

    @classmethod
    def platform(cls, driver: str, step: str, detail: str) -> LmsConnectorError:
        return cls(f"[{driver}] {step} failed: {detail}")


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ("message", "detail", "error_description", "developer_message", "error", "Message"):
            value = body.get(key)
            if isinstance(value, str | int | float) and not isinstance(value, bool):
                return str(value)[:300]
    return re.sub(r"<[^>]+>", "", response.text).strip()[:300]


def driver_of(platform: LmsPlatform) -> str:
    return str(platform.driver)


def credential(platform: LmsPlatform, key: str) -> str:
    value = (platform.credentials or {}).get(key)
    if not isinstance(value, str) or not value.strip():
        raise LmsConnectorError.configuration(driver_of(platform), f"Credential [{key}] is missing.")
    return value.strip()


def option(platform: LmsPlatform, key: str, default: Any = None) -> Any:
    """``options`` value by key (a flat key, or a dotted path into nested dicts); empty values give
    the default."""
    options: Any = platform.options or {}
    if key in options:
        value = options[key]
        return default if value is None or value == "" else value
    value = options
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            return default
        value = value[part]
    return default if value is None or value == "" else value


def flag(platform: LmsPlatform, key: str, default: bool) -> bool:
    """A yes/no option: the admin form stores text, so ``false``, ``0``, ``no`` and ``off`` are false.
    A missing or blank value gives the default."""
    value = option(platform, key, default)
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        return default
    return text not in ("false", "0", "no", "off")


def required_option(platform: LmsPlatform, key: str) -> str:
    value = option(platform, key)
    if value is None or isinstance(value, dict | list) or str(value) == "":
        raise LmsConnectorError.configuration(driver_of(platform), f"Option [{key}] is missing.")
    return str(value)


def base_url(platform: LmsPlatform) -> str:
    base = (platform.base_url or "").strip().rstrip("/")
    if not base:
        raise LmsConnectorError.configuration(driver_of(platform), "Base URL is missing.")
    return base


def _configured_role(platform: LmsPlatform, contract_role: str, default: Any) -> Any:
    return option(platform, f"role_{contract_role}", option(platform, f"roles.{contract_role}", default))


def role(platform: LmsPlatform, contract_role: str, defaults: dict[str, int | str]) -> str:
    """Platform role for ``instructor``/``student``: ``options.role_{role}`` (the admin form's flat
    key), ``options.roles.{role}`` (nested JSON), else the driver default."""
    value = _configured_role(platform, contract_role, defaults.get(contract_role))
    if value is None:
        raise LmsConnectorError.configuration(driver_of(platform), f"Option [role_{contract_role}] is missing.")
    return str(value)


def contract_role(platform: LmsPlatform, platform_role: str, defaults: dict[str, int | str]) -> str:
    """The reverse of :func:`role`; any other platform role is reported as is."""
    for name in (INSTRUCTOR, STUDENT):
        if str(_configured_role(platform, name, defaults.get(name, ""))) == platform_role:
            return name
    return platform_role


def id_prefix(platform: LmsPlatform) -> str:
    return str(option(platform, "id_prefix", "NF-"))


def locale(platform: LmsPlatform) -> str:
    return str(option(platform, "locale", settings.LANGUAGE_CODE))


def timeout(platform: LmsPlatform) -> float:
    return float(option(platform, "timeout", 30))


@dataclass(frozen=True)
class CourseProfile:
    """What every connector sends for a section: the stable external id (the idempotency key), the
    code ``{term}-{course}-{section}``, the title in the platform locale and the session dates."""

    external_id: str
    code: str
    title: str
    term_code: str
    course_code: str
    section_code: str
    starts_on: date | None
    ends_on: date | None

    @classmethod
    def of(cls, platform: LmsPlatform, section: Section) -> CourseProfile:
        titles: dict[str, str] = dict(getattr(section.version.title, "translations", None) or {})
        language = locale(platform)
        title = (
            titles.get(language)
            or titles.get(language.split("-")[0])
            or titles.get("en")
            or str(section.version.title or section.course.code)
        )
        session = section.session
        return cls(
            external_id=f"{id_prefix(platform)}S{section.pk}",
            code=f"{section.term.code}-{section.course.code}-{section.section_code}",
            title=f"{title} ({section.section_code})",
            term_code=section.term.code,
            course_code=section.course.code,
            section_code=section.section_code,
            starts_on=getattr(session, "start_date", None) or section.term.start_date,
            ends_on=getattr(session, "end_date", None) or section.term.end_date,
        )


@dataclass(frozen=True)
class UserProfile:
    """What every connector sends for a user: the stable external id, the email that adopts an
    account already on the platform (a student's latest institutional email, else the sign-in
    email), a username and the romanized name."""

    external_id: str
    email: str
    username: str
    given_name: str
    family_name: str

    @classmethod
    def of(cls, platform: LmsPlatform, user: User) -> UserProfile:
        person = getattr(user, "person", None) if user.person_id else None
        external_id = f"{id_prefix(platform)}U{user.pk}"
        if person is not None:
            record = (
                person.student_records.exclude(institutional_email__isnull=True)
                .exclude(institutional_email="")
                .order_by("-admission_date")
                .first()
            )
            email = (record.institutional_email if record is not None else None) or user.email
            given, family = (person.given_name or "").strip(), (person.family_name or "").strip()
        else:
            email = user.email
            parts = user.display_name().strip().split(None, 1)
            given, family = (parts[0] if parts else ""), (parts[1] if len(parts) > 1 else "")
        email = email.strip().lower()
        return cls(
            external_id=external_id,
            email=email,
            username=external_id.lower() if option(platform, "username", "email") == "external_id" else email,
            # Every platform requires both names; a single-name person repeats it.
            given_name=given or family or email,
            family_name=family or given or email,
        )


def client(platform: LmsPlatform) -> httpx.Client:
    return httpx.Client(timeout=timeout(platform), transport=transport)


class OAuthTokens:
    """OAuth 2.0 client credentials tokens (Open edX, Blackboard Learn, D2L Brightspace), cached per
    platform until shortly before they expire. The key changes with the credentials; a 401 forgets
    the token and the task retry fetches a new one."""

    @staticmethod
    def _key(platform: LmsPlatform, url: str) -> str:
        digest = hashlib.sha256(f"{url}|{json.dumps(platform.credentials, sort_keys=True)}".encode()).hexdigest()
        return f"lms:{platform.pk}:token:{digest}"

    @classmethod
    def client_credentials(
        cls, platform: LmsPlatform, url: str, form: dict[str, str], basic: tuple[str, str] | None = None
    ) -> str:
        key = cls._key(platform, url)
        cached = cache.get(key)
        if isinstance(cached, str) and cached:
            return cached
        with client(platform) as http:
            response = http.post(
                url,
                data={"grant_type": "client_credentials", **form},
                auth=httpx.BasicAuth(*basic) if basic is not None else httpx.USE_CLIENT_DEFAULT,
                headers={"Accept": "application/json"},
            )
        try:
            body = response.json()
        except ValueError:
            body = None
        token = body.get("access_token") if isinstance(body, dict) else None
        if response.is_error or not isinstance(token, str) or not token:
            raise LmsConnectorError.request(driver_of(platform), "OAuth token", response)
        cache.set(key, token, max(60, int(body.get("expires_in") or 3600) - 60))
        return token

    @classmethod
    def forget(cls, platform: LmsPlatform, url: str) -> None:
        cache.delete(cls._key(platform, url))


def send(
    platform: LmsPlatform,
    method: str,
    url: str,
    step: str,
    *,
    token: str | None = None,
    scheme: str = "Bearer",
    data: dict[str, Any] | None = None,
    allow: tuple[int, ...] = (),
    token_url: str | None = None,
) -> httpx.Response:
    """One JSON call (a query string for GET). Statuses in ``allow`` are answers, not failures."""
    headers = {"Accept": "application/json"}
    if token is not None:
        headers["Authorization"] = f"{scheme} {token}"
    with client(platform) as http:
        if method == "GET":
            response = http.request(method, url, params=data or None, headers=headers)
        else:
            response = (
                http.request(method, url, json=data, headers=headers)
                if data is not None
                else http.request(method, url, headers=headers)
            )
    if response.status_code == 401 and token_url is not None:
        OAuthTokens.forget(platform, token_url)
    if response.is_error and response.status_code not in allow:
        raise LmsConnectorError.request(driver_of(platform), step, response)
    return response


def json_of(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None
