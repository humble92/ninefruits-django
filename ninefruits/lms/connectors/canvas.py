"""The ``canvas`` driver (original ``CanvasConnector``): Canvas LMS (Instructure) REST API.

Credential ``token`` (an access token of an admin account with SIS permissions). Options:
``account_id`` (default 1, the root account; a sub-account for new courses), ``publish_courses``
(default false), ``authentication_provider_id`` (logins of new users, e.g. SAML), ``unenroll_task``
(``conclude``, the default, keeps the grades; or ``delete``), ``role_instructor``/``role_student``
(enrollment types, default ``TeacherEnrollment``/``StudentEnrollment``), plus the common ones.
Courses and users are addressed by SIS id; existing accounts are adopted by login id. Scores are
the enrollment's grade override when set, else its final score (percent)."""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from . import support
from .base import PlatformCourse
from .support import INSTRUCTOR, STUDENT, CourseProfile, UserProfile

if TYPE_CHECKING:
    import httpx

    from ninefruits.lms.models import LmsPlatform
    from ninefruits.offering.models import Section
    from ninefruits.security.models import User

DRIVER = "canvas"
ROLES: dict[str, int | str] = {INSTRUCTOR: "TeacherEnrollment", STUDENT: "StudentEnrollment"}


def _q(value: str) -> str:
    return quote(value, safe="")


def _iso(day: Any, end: bool = False) -> str | None:
    if day is None:
        return None
    return datetime.combine(day, time.max.replace(microsecond=0) if end else time.min, tzinfo=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


class CanvasConnector:
    def ensure_course(self, platform: LmsPlatform, section: Section) -> PlatformCourse:
        course = CourseProfile.of(platform, section)
        response = self._send(
            platform, "GET", f"/courses/sis_course_id:{_q(course.external_id)}", "course lookup", allow=(404,)
        )
        if response.status_code == 404:
            fields = {
                "name": course.title,
                "course_code": course.code,
                "sis_course_id": course.external_id,
                "start_at": _iso(course.starts_on),
                "end_at": _iso(course.ends_on, end=True),
            }
            response = self._send(
                platform,
                "POST",
                f"/accounts/{self._account(platform)}/courses",
                "course create",
                {
                    "course": {key: value for key, value in fields.items() if value},
                    "offer": support.flag(platform, "publish_courses", False),
                    "enroll_me": False,
                },
            )
        course_id = str((support.json_of(response) or {}).get("id"))
        return {"id": course_id, "url": f"{support.base_url(platform)}/courses/{course_id}"}

    def ensure_user(self, platform: LmsPlatform, user: User) -> str:
        profile = UserProfile.of(platform, user)
        for prefix, value in (("sis_user_id", profile.external_id), ("sis_login_id", profile.username)):
            response = self._send(platform, "GET", f"/users/{prefix}:{_q(value)}", "user lookup", allow=(404,))
            if response.is_success:
                return str((support.json_of(response) or {}).get("id"))
        pseudonym: dict[str, Any] = {
            "unique_id": profile.username,
            "sis_user_id": profile.external_id,
            "send_confirmation": False,
        }
        provider = support.option(platform, "authentication_provider_id")
        if provider is not None:
            pseudonym["authentication_provider_id"] = provider
        created = self._send(
            platform,
            "POST",
            f"/accounts/{self._account(platform)}/users",
            "user create",
            {
                "user": {
                    "name": f"{profile.given_name} {profile.family_name}".strip(),
                    "sortable_name": f"{profile.family_name}, {profile.given_name}",
                    "skip_registration": True,
                },
                "pseudonym": pseudonym,
                "communication_channel": {"type": "email", "address": profile.email, "skip_confirmation": True},
            },
        )
        return str((support.json_of(created) or {}).get("id"))

    def enroll(self, platform: LmsPlatform, course_id: str, user_id: str, role: str) -> None:
        self._send(
            platform,
            "POST",
            f"/courses/{_q(course_id)}/enrollments",
            "enrollment",
            {
                "enrollment": {
                    "user_id": user_id,
                    "type": support.role(platform, role, ROLES),
                    "enrollment_state": "active",
                    "notify": False,
                }
            },
        )

    def unenroll(self, platform: LmsPlatform, course_id: str, user_id: str) -> None:
        task = "delete" if support.option(platform, "unenroll_task", "conclude") == "delete" else "conclude"
        for enrollment in self._enrollments(platform, course_id, {"user_id": user_id}):
            self._request(
                platform,
                "DELETE",
                f"{self._api(platform)}/courses/{_q(course_id)}/enrollments/{enrollment['id']}?task={task}",
                "unenrollment",
                allow=(404,),
            )

    def members(self, platform: LmsPlatform, course_id: str) -> dict[str, str]:
        members: dict[str, str] = {}
        for enrollment in self._enrollments(platform, course_id):
            key = str(enrollment["user_id"])
            # One user can hold several enrollments (sections, roles): instructor wins.
            role = support.contract_role(platform, str(enrollment.get("type") or ""), ROLES)
            members[key] = INSTRUCTOR if members.get(key) == INSTRUCTOR else role
        return members

    def final_scores(self, platform: LmsPlatform, course_id: str) -> dict[str, float]:
        scores: dict[str, float] = {}
        for enrollment in self._enrollments(platform, course_id, {"type[]": str(ROLES[STUDENT])}):
            grades = enrollment.get("grades") or {}
            score = grades.get("override_score")
            score = grades.get("final_score") if score is None else score
            if isinstance(score, int | float) and not isinstance(score, bool):
                scores[str(enrollment["user_id"])] = round(float(score), 2)
        return scores

    def _enrollments(
        self, platform: LmsPlatform, course_id: str, filters: dict[str, str] | None = None
    ) -> list[dict[str, Any]]:
        """Active and invited enrollments, every page (``Link: <...>; rel="next"``)."""
        query = urlencode({"per_page": 100, **(filters or {})}) + "&state[]=active&state[]=invited"
        url: str | None = f"{self._api(platform)}/courses/{_q(course_id)}/enrollments?{query}"
        results: list[dict[str, Any]] = []
        while url:
            response = self._request(platform, "GET", url, "enrollment list")
            results.extend(support.json_of(response) or [])
            url = response.links.get("next", {}).get("url")
        return results

    def _account(self, platform: LmsPlatform) -> str:
        return _q(str(support.option(platform, "account_id", 1)))

    def _api(self, platform: LmsPlatform) -> str:
        return f"{support.base_url(platform)}/api/v1"

    def _send(
        self,
        platform: LmsPlatform,
        method: str,
        path: str,
        step: str,
        data: dict[str, Any] | None = None,
        allow: tuple[int, ...] = (),
    ) -> httpx.Response:
        return self._request(platform, method, f"{self._api(platform)}{path}", step, data, allow)

    def _request(
        self,
        platform: LmsPlatform,
        method: str,
        url: str,
        step: str,
        data: dict[str, Any] | None = None,
        allow: tuple[int, ...] = (),
    ) -> httpx.Response:
        return support.send(
            platform, method, url, step, token=support.credential(platform, "token"), data=data, allow=allow
        )
