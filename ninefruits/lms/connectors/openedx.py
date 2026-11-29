"""The ``openedx`` driver (original ``OpenEdxConnector``): Open edX (Teak and later) LMS and Studio
REST APIs.

Base URL is the LMS root. Credentials ``client_id`` and ``client_secret`` of a client credentials
OAuth application whose user is global staff. Options: ``org`` (required, the course key
organization), ``studio_url`` (required, the CMS root), ``learning_url`` (the learning MFE root, for
course links), ``enrollment_mode`` (default ``audit``), ``create_users`` (default true), plus the common
ones. The course key is ``course-v1:{org}+{course code}+{term code}_{section code}``; users are
matched by email and identified by username. Instructors are enrolled and added to the course team
(a partial update adds and never removes)."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, Any

from . import support
from .base import PlatformCourse
from .support import INSTRUCTOR, STUDENT, CourseProfile, LmsConnectorError, OAuthTokens, UserProfile

if TYPE_CHECKING:
    import httpx

    from ninefruits.lms.models import LmsPlatform
    from ninefruits.offering.models import Section
    from ninefruits.security.models import User

DRIVER = "openedx"


def key_part(value: str) -> str:
    """Course key parts allow letters, digits and ``_ - .``."""
    return re.sub(r"[^A-Za-z0-9_.\-]+", "_", value).strip("_")


def username_for(profile: UserProfile, user: User) -> str:
    """2 to 30 characters of letters, digits, ``_`` and ``-``: the email's local part and the user id."""
    local = re.sub(r"[^A-Za-z0-9_\-]+", "_", profile.username.split("@", 1)[0]).strip("_-") or "user"
    suffix = f"_{user.pk}"
    return local[: 30 - len(suffix)] + suffix


def _iso(day: Any, end: bool = False) -> str | None:
    if day is None:
        return None
    return datetime.combine(day, time.max.replace(microsecond=0) if end else time.min, tzinfo=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


class OpenEdxConnector:
    def ensure_course(self, platform: LmsPlatform, section: Section) -> PlatformCourse:
        course = CourseProfile.of(platform, section)
        org = key_part(support.required_option(platform, "org"))
        number = key_part(course.course_code)
        run = key_part(f"{course.term_code}_{course.section_code}")
        key = f"course-v1:{org}+{number}+{run}"
        studio = self._studio(platform)
        if (
            self._send(
                platform, "GET", f"{studio}/api/v1/course_runs/{key}/", "course run lookup", allow=(404,)
            ).status_code
            == 404
        ):
            schedule = {
                k: v for k, v in {"start": _iso(course.starts_on), "end": _iso(course.ends_on, end=True)}.items() if v
            }
            self._send(
                platform,
                "POST",
                f"{studio}/api/v1/course_runs/",
                "course run create",
                {
                    "org": org,
                    "number": number,
                    "run": run,
                    "title": course.title,
                    "pacing_type": "instructor_paced",
                    "schedule": schedule,
                    "team": [],
                },
            )
        learning = support.option(platform, "learning_url")
        url = (
            f"{str(learning).rstrip('/')}/learning/course/{key}/home"
            if learning
            else f"{support.base_url(platform)}/courses/{key}/"
        )
        return {"id": key, "url": url}

    def ensure_user(self, platform: LmsPlatform, user: User) -> str:
        profile = UserProfile.of(platform, user)
        base = support.base_url(platform)
        found = support.json_of(
            self._send(
                platform,
                "GET",
                f"{base}/api/user/v1/accounts",
                "account lookup",
                {"email": profile.email},
                allow=(404,),
            )
        )
        username = (
            (found[0].get("username") if found else None) if isinstance(found, list) else (found or {}).get("username")
        )
        if username:
            return str(username)
        if not support.flag(platform, "create_users", True):
            raise LmsConnectorError.platform(
                DRIVER, "account lookup", "no account with the user's email; create_users is off"
            )
        username = username_for(profile, user)
        with support.client(platform) as http:
            response = http.post(
                f"{base}/api/user/v1/account/registration/",
                data={
                    "email": profile.email,
                    "name": f"{profile.given_name} {profile.family_name}".strip(),
                    "username": username,
                    # Never told to anyone: people sign in through the institution's SSO or reset it.
                    "password": secrets.token_urlsafe(24),
                    "honor_code": "true",
                    "terms_of_service": "true",
                },
                headers={"Accept": "application/json"},
            )
        if response.is_error:
            raise LmsConnectorError.request(DRIVER, "account registration", response, response.text[:300])
        return username

    def enroll(self, platform: LmsPlatform, course_id: str, user_id: str, role: str) -> None:
        self._enrollment(platform, course_id, user_id, active=True)
        if role == INSTRUCTOR:
            # A partial update adds to the team and keeps the existing members.
            self._send(
                platform,
                "PATCH",
                f"{self._studio(platform)}/api/v1/course_runs/{course_id}/",
                "course team update",
                {"team": [{"user": user_id, "role": "instructor"}]},
            )

    def unenroll(self, platform: LmsPlatform, course_id: str, user_id: str) -> None:
        self._enrollment(platform, course_id, user_id, active=False)

    def members(self, platform: LmsPlatform, course_id: str) -> dict[str, str]:
        run = (
            support.json_of(
                self._send(
                    platform, "GET", f"{self._studio(platform)}/api/v1/course_runs/{course_id}/", "course run lookup"
                )
            )
            or {}
        )
        team = {member.get("user") for member in run.get("team") or [] if member.get("role") in ("instructor", "staff")}
        members: dict[str, str] = {}
        url = f"{support.base_url(platform)}/api/enrollment/v1/enrollments/"
        for enrollment in self._pages(platform, url, {"course_id": course_id}, "enrollment list"):
            if enrollment.get("is_active", True) and enrollment.get("user"):
                members[str(enrollment["user"])] = INSTRUCTOR if enrollment["user"] in team else STUDENT
        return members

    def final_scores(self, platform: LmsPlatform, course_id: str) -> dict[str, float]:
        scores: dict[str, float] = {}
        for grade in self._pages(
            platform, f"{support.base_url(platform)}/api/grades/v1/courses/{course_id}/", {}, "course grades"
        ):
            percent = grade.get("percent")
            if grade.get("username") and isinstance(percent, int | float) and not isinstance(percent, bool):
                scores[str(grade["username"])] = round(float(percent) * 100, 2)
        return scores

    def _studio(self, platform: LmsPlatform) -> str:
        return support.required_option(platform, "studio_url").rstrip("/")

    def _enrollment(self, platform: LmsPlatform, course_id: str, username: str, *, active: bool) -> None:
        self._send(
            platform,
            "POST",
            f"{support.base_url(platform)}/api/enrollment/v1/enrollment",
            "enrollment" if active else "unenrollment",
            {
                "user": username,
                "mode": str(support.option(platform, "enrollment_mode", "audit")),
                "is_active": active,
                "course_details": {"course_id": course_id},
            },
        )

    def _pages(self, platform: LmsPlatform, url: str, query: dict[str, Any], step: str) -> list[dict[str, Any]]:
        """Every result of a paged list (``next`` is an absolute URL, or null on the last page)."""
        results: list[dict[str, Any]] = []
        response = self._send(platform, "GET", url, step, {"page_size": 100, **query})
        while True:
            body = support.json_of(response)
            if isinstance(body, list):
                return [*results, *body]
            body = body or {}
            results.extend(body.get("results") or [])
            if not body.get("next"):
                return results
            response = self._send(platform, "GET", body["next"], step)

    def _send(
        self,
        platform: LmsPlatform,
        method: str,
        url: str,
        step: str,
        data: dict[str, Any] | None = None,
        allow: tuple[int, ...] = (),
    ) -> httpx.Response:
        token_url = f"{support.base_url(platform)}/oauth2/access_token"
        token = OAuthTokens.client_credentials(
            platform,
            token_url,
            {
                "client_id": support.credential(platform, "client_id"),
                "client_secret": support.credential(platform, "client_secret"),
                "token_type": "jwt",
            },
        )
        return support.send(
            platform, method, url, step, token=token, scheme="JWT", data=data, allow=allow, token_url=token_url
        )
