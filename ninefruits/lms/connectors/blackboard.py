"""The ``blackboard`` driver (original ``BlackboardConnector``): Blackboard Learn public REST API.

Credentials ``key`` and ``secret`` of an application registered on the Anthology developer portal
and added as a REST API integration in Learn. Options: ``data_source_id`` (e.g.
``externalId:SIS.NINEFRUITS``), ``term_id``, ``course_available`` (default true),
``role_instructor``/``role_student`` (course role ids, default ``Instructor``/``Student``), plus the
common ones. Courses and users are addressed by ``externalId:``; existing accounts are adopted by
user name. The final score is the gradebook's external grade column (``displayGrade``)."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from . import support
from .base import PlatformCourse
from .support import INSTRUCTOR, STUDENT, CourseProfile, OAuthTokens, UserProfile

if TYPE_CHECKING:
    import httpx

    from ninefruits.lms.models import LmsPlatform
    from ninefruits.offering.models import Section
    from ninefruits.security.models import User

DRIVER = "blackboard"
ROLES: dict[str, int | str] = {INSTRUCTOR: "Instructor", STUDENT: "Student"}
API = "/learn/api/public"


def _q(value: str) -> str:
    return quote(value, safe="")


def _compact(data: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if value is not None}


class BlackboardConnector:
    def ensure_course(self, platform: LmsPlatform, section: Section) -> PlatformCourse:
        course = CourseProfile.of(platform, section)
        response = self._send(
            platform, "GET", f"/v3/courses/externalId:{_q(course.external_id)}", "course lookup", allow=(404,)
        )
        if response.status_code == 404:
            available = support.flag(platform, "course_available", True)
            response = self._send(
                platform,
                "POST",
                "/v3/courses",
                "course create",
                _compact(
                    {
                        "externalId": course.external_id,
                        "courseId": course.code[:100],
                        "name": course.title[:333],
                        "dataSourceId": support.option(platform, "data_source_id"),
                        "termId": support.option(platform, "term_id"),
                        "availability": {"available": "Yes" if available else "No"},
                    }
                ),
            )
        body = support.json_of(response) or {}
        course_id = str(body.get("id"))
        return {
            "id": course_id,
            "url": body.get("externalAccessUrl") or f"{support.base_url(platform)}/ultra/courses/{course_id}/outline",
        }

    def ensure_user(self, platform: LmsPlatform, user: User) -> str:
        profile = UserProfile.of(platform, user)
        for prefix, value in (("externalId", profile.external_id), ("userName", profile.username)):
            response = self._send(platform, "GET", f"/v1/users/{prefix}:{_q(value)}", "user lookup", allow=(404,))
            if response.is_success:
                return str((support.json_of(response) or {}).get("id"))
        response = self._send(
            platform,
            "POST",
            "/v1/users",
            "user create",
            _compact(
                {
                    "externalId": profile.external_id,
                    "userName": profile.username,
                    # Required by the API; people sign in through the institution's SSO or reset it.
                    "password": secrets.token_urlsafe(24),
                    "dataSourceId": support.option(platform, "data_source_id"),
                    "name": {"given": profile.given_name, "family": profile.family_name},
                    "contact": {"email": profile.email},
                    "availability": {"available": "Yes"},
                }
            ),
        )
        return str((support.json_of(response) or {}).get("id"))

    def enroll(self, platform: LmsPlatform, course_id: str, user_id: str, role: str) -> None:
        path = f"/v1/courses/{_q(course_id)}/users/{_q(user_id)}"
        body = _compact(
            {
                "courseRoleId": support.role(platform, role, ROLES),
                "dataSourceId": support.option(platform, "data_source_id"),
                "availability": {"available": "Yes"},
            }
        )
        # PUT creates the membership; an existing one (409) is updated to the role.
        if self._send(platform, "PUT", path, "membership create", body, allow=(409,)).status_code == 409:
            body.pop("dataSourceId", None)
            self._send(platform, "PATCH", path, "membership update", body)

    def unenroll(self, platform: LmsPlatform, course_id: str, user_id: str) -> None:
        self._send(
            platform, "DELETE", f"/v1/courses/{_q(course_id)}/users/{_q(user_id)}", "membership delete", allow=(404,)
        )

    def members(self, platform: LmsPlatform, course_id: str) -> dict[str, str]:
        return {
            str(membership["userId"]): support.contract_role(platform, str(membership.get("courseRoleId")), ROLES)
            for membership in self._pages(
                platform, f"/v1/courses/{_q(course_id)}/users", {"fields": "userId,courseRoleId"}, "membership list"
            )
        }

    def final_scores(self, platform: LmsPlatform, course_id: str) -> dict[str, float]:
        columns = f"/v2/courses/{_q(course_id)}/gradebook/columns"
        column = next(
            (
                c
                for c in self._pages(platform, columns, {"fields": "id,externalGrade,score"}, "gradebook columns")
                if c.get("externalGrade") is True
            ),
            None,
        )
        if column is None:
            return {}
        possible = float((column.get("score") or {}).get("possible") or 0)
        scores: dict[str, float] = {}
        # displayGrade is what the gradebook shows (an override included); the top-level score is only the override.
        for grade in self._pages(
            platform, f"{columns}/{_q(str(column['id']))}/users", {"fields": "userId,displayGrade"}, "gradebook grades"
        ):
            score = (grade.get("displayGrade") or {}).get("score")
            if isinstance(score, int | float) and not isinstance(score, bool) and possible > 0:
                scores[str(grade["userId"])] = round(float(score) / possible * 100, 2)
        return scores

    def _pages(self, platform: LmsPlatform, path: str, query: dict[str, Any], step: str) -> list[dict[str, Any]]:
        """Every result of a paged list (``paging.nextPage`` is a path with its query)."""
        results: list[dict[str, Any]] = []
        response = self._send(platform, "GET", path, step, {"limit": 200, **query})
        while True:
            body = support.json_of(response) or {}
            results.extend(body.get("results") or [])
            following = (body.get("paging") or {}).get("nextPage")
            if not following:
                return results
            response = self._send(platform, "GET", following.split(API, 1)[-1], step)

    def _send(
        self,
        platform: LmsPlatform,
        method: str,
        path: str,
        step: str,
        data: dict[str, Any] | None = None,
        allow: tuple[int, ...] = (),
    ) -> httpx.Response:
        base = support.base_url(platform)
        token_url = f"{base}{API}/v1/oauth2/token"
        token = OAuthTokens.client_credentials(
            platform, token_url, {}, basic=(support.credential(platform, "key"), support.credential(platform, "secret"))
        )
        return support.send(
            platform, method, f"{base}{API}{path}", step, token=token, data=data, allow=allow, token_url=token_url
        )
