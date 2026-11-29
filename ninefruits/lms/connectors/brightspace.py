"""The ``brightspace`` driver (original ``BrightspaceConnector``): D2L Brightspace Valence REST API.

Server-to-server authentication is OAuth 2.0 client credentials with a private key JWT assertion
(no client secret). Credentials ``client_id``, ``private_key`` (RSA, PEM) and optionally ``key_id``;
the app's JWKS URL is ``{app}/lms/{platform code}/jwks.json`` (:func:`jwks`). Options:
``course_template_id`` and ``user_role_id`` (required, org-specific), ``role_instructor``/
``role_student`` (required course role ids), ``semester_id``, ``org_unit_type_id`` (default 3,
course offering), ``lp_version`` (1.50), ``le_version`` (1.82), ``scope`` (default ``core:*:*``),
``token_url``, plus the common ones. Course offerings are found by their exact code, users by
OrgDefinedId then user name."""

from __future__ import annotations

import base64
import hashlib
import re
import time as clock
import uuid
from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from . import support
from .base import PlatformCourse
from .support import CourseProfile, LmsConnectorError, OAuthTokens, UserProfile

if TYPE_CHECKING:
    import httpx

    from ninefruits.lms.models import LmsPlatform
    from ninefruits.offering.models import Section
    from ninefruits.security.models import User

DRIVER = "brightspace"
TOKEN_URL = "https://auth.brightspace.com/core/connect/token"  # noqa: S105 (an endpoint, not a secret)


def pem(value: str) -> str:
    """The admin form takes one ``key=value`` line per value: a PEM pasted on one line (spaces or
    ``\\n`` for the line breaks) is rebuilt with its 64 character lines."""
    value = value.replace("\\n", "\n").strip()
    match = re.search(r"-----BEGIN ([A-Z ]+)-----(.*?)-----END \1-----", value, re.S)
    if match is None:
        return value
    body = re.sub(r"\s+", "", match.group(2))
    lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
    return f"-----BEGIN {match.group(1)}-----\n{lines}\n-----END {match.group(1)}-----\n"


def _private_key(platform: LmsPlatform) -> RSAPrivateKey:
    try:
        key = serialization.load_pem_private_key(
            pem(support.credential(platform, "private_key")).encode(), password=None
        )
    except ValueError as error:
        raise LmsConnectorError.configuration(
            DRIVER, "Credential [private_key] is not a valid PEM private key."
        ) from error
    if not isinstance(key, RSAPrivateKey):
        raise LmsConnectorError.configuration(DRIVER, "Credential [private_key] is not an RSA key.")
    return key


def key_id(platform: LmsPlatform) -> str:
    """``key_id`` when set, otherwise derived from the public key so a new key gets a new id."""
    configured = (platform.credentials or {}).get("key_id")
    if isinstance(configured, str) and configured:
        return configured
    public = (
        _private_key(platform)
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )
    return hashlib.sha256(public).hexdigest()[:16]


def assertion(platform: LmsPlatform, token_url: str) -> str:
    client_id = support.credential(platform, "client_id")
    now = int(clock.time())
    claims = {
        "iss": client_id,
        "sub": client_id,
        "aud": token_url,
        "iat": now,
        "exp": now + 300,
        "jti": str(uuid.uuid4()),
    }
    return jwt.encode(claims, _private_key(platform), algorithm="RS256", headers={"kid": key_id(platform)})


def _b64(number: int) -> str:
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def jwks(platform: LmsPlatform) -> dict[str, list[dict[str, str]]] | None:
    """The public key as a JSON Web Key Set, or ``None`` when the platform has no usable key."""
    try:
        numbers = _private_key(platform).public_key().public_numbers()
    except LmsConnectorError:
        return None
    return {
        "keys": [
            {
                "kty": "RSA",
                "use": "sig",
                "alg": "RS256",
                "kid": key_id(platform),
                "n": _b64(numbers.n),
                "e": _b64(numbers.e),
            }
        ]
    }


def _iso(day: Any, end: bool = False) -> str | None:
    if day is None:
        return None
    return datetime.combine(day, time.max.replace(microsecond=0) if end else time.min, tzinfo=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


class BrightspaceConnector:
    def ensure_course(self, platform: LmsPlatform, section: Section) -> PlatformCourse:
        course = CourseProfile.of(platform, section)
        # Codes allow 50 characters and none of \:*?"<>|'#,%&.
        code = re.sub(r"[\\:*?\"<>|'#,%&\s]+", "_", course.code)[:50]
        found = (
            support.json_of(
                self._send(
                    platform,
                    "GET",
                    self._lp(platform, "/orgstructure/"),
                    "course lookup",
                    {"exactOrgUnitCode": code, "orgUnitType": str(support.option(platform, "org_unit_type_id", 3))},
                )
            )
            or {}
        )
        items = found.get("Items") or []
        if items:
            org_unit = items[0]["Identifier"]
        else:
            semester = support.option(platform, "semester_id")
            created = self._send(
                platform,
                "POST",
                self._lp(platform, "/courses/"),
                "course create",
                {
                    "Name": course.title[:128],
                    "Code": code,
                    "Path": "",
                    "CourseTemplateId": int(support.required_option(platform, "course_template_id")),
                    "SemesterId": None if semester is None else int(semester),
                    "StartDate": _iso(course.starts_on),
                    "EndDate": _iso(course.ends_on, end=True),
                    "LocaleId": None,
                    "ForceLocale": False,
                    "ShowAddressBook": False,
                    "Description": {"Content": "", "Type": "Text"},
                    "CanSelfRegister": False,
                },
            )
            org_unit = (support.json_of(created) or {}).get("Identifier")
        return {"id": str(org_unit), "url": f"{support.base_url(platform)}/d2l/home/{org_unit}"}

    def ensure_user(self, platform: LmsPlatform, user: User) -> str:
        profile = UserProfile.of(platform, user)
        users = self._lp(platform, "/users/")
        by_id = self._send(platform, "GET", users, "user lookup", {"orgDefinedId": profile.external_id}, allow=(404,))
        found = support.json_of(by_id) if by_id.is_success else None
        if isinstance(found, list) and found and found[0].get("UserId") is not None:
            return str(found[0]["UserId"])
        by_name = self._send(platform, "GET", users, "user lookup", {"userName": profile.username}, allow=(404,))
        found = support.json_of(by_name) if by_name.is_success else None
        if isinstance(found, dict) and found.get("UserId") is not None:
            return str(found["UserId"])
        created = self._send(
            platform,
            "POST",
            users,
            "user create",
            {
                "OrgDefinedId": profile.external_id,
                "FirstName": profile.given_name,
                "MiddleName": "",
                "LastName": profile.family_name,
                "ExternalEmail": profile.email,
                "UserName": profile.username,
                "RoleId": int(support.required_option(platform, "user_role_id")),
                "IsActive": True,
                "SendCreationEmail": False,
            },
        )
        return str((support.json_of(created) or {}).get("UserId"))

    def enroll(self, platform: LmsPlatform, course_id: str, user_id: str, role: str) -> None:
        # Enrolling again replaces the role; Brightspace keeps one enrollment per user and org unit.
        self._send(
            platform,
            "POST",
            self._lp(platform, "/enrollments/"),
            "enrollment",
            {"OrgUnitId": int(course_id), "UserId": int(user_id), "RoleId": int(support.role(platform, role, {}))},
        )

    def unenroll(self, platform: LmsPlatform, course_id: str, user_id: str) -> None:
        self._send(
            platform,
            "DELETE",
            self._lp(platform, f"/enrollments/orgUnits/{course_id}/users/{user_id}"),
            "unenrollment",
            allow=(404,),
        )

    def members(self, platform: LmsPlatform, course_id: str) -> dict[str, str]:
        members: dict[str, str] = {}
        bookmark: str | None = None
        while True:
            query = {"bookmark": bookmark} if bookmark else None
            page = (
                support.json_of(
                    self._send(
                        platform,
                        "GET",
                        self._lp(platform, f"/enrollments/orgUnits/{course_id}/users/"),
                        "enrollment list",
                        query,
                    )
                )
                or {}
            )
            for item in page.get("Items") or []:
                members[str(item["User"]["Identifier"])] = support.contract_role(
                    platform, str((item.get("Role") or {}).get("Id", "")), {}
                )
            paging = page.get("PagingInfo") or {}
            bookmark = paging.get("Bookmark") if paging.get("HasMoreItems") else None
            if not bookmark:
                return members

    def final_scores(self, platform: LmsPlatform, course_id: str) -> dict[str, float]:
        scores: dict[str, float] = {}
        version = support.option(platform, "le_version", "1.82")
        url: str | None = f"{support.base_url(platform)}/d2l/api/le/{version}/{course_id}/grades/final/values/"
        while url:
            page = support.json_of(self._send(platform, "GET", url, "final grades")) or {}
            for value in page.get("Objects") or []:
                grade = value.get("GradeValue") or {}
                numerator, denominator = grade.get("PointsNumerator"), grade.get("PointsDenominator")
                if isinstance(numerator, int | float) and isinstance(denominator, int | float) and denominator > 0:
                    scores[str(value["User"]["Identifier"])] = round(float(numerator) / float(denominator) * 100, 2)
            url = page.get("Next") or None
        return scores

    def _lp(self, platform: LmsPlatform, path: str) -> str:
        return f"{support.base_url(platform)}/d2l/api/lp/{support.option(platform, 'lp_version', '1.50')}{path}"

    def _send(
        self,
        platform: LmsPlatform,
        method: str,
        url: str,
        step: str,
        data: dict[str, Any] | None = None,
        allow: tuple[int, ...] = (),
    ) -> httpx.Response:
        token_url = str(support.option(platform, "token_url", TOKEN_URL))
        token = OAuthTokens.client_credentials(
            platform,
            token_url,
            {
                "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                "client_assertion": assertion(platform, token_url),
                "scope": str(support.option(platform, "scope", "core:*:*")),
            },
        )
        return support.send(platform, method, url, step, token=token, data=data, allow=allow, token_url=token_url)
