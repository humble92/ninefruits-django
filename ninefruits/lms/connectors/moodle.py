"""The ``moodle`` driver (original ``MoodleConnector``): Moodle 4.x/5.x REST web services.

Credential ``token`` (a web service token whose service allows the functions used here). Options:
``category_id`` (default 1), ``role_instructor``/``role_student`` (role ids, default 3
editingteacher / 5 student), ``user_auth`` (default ``manual``), ``course_visible`` (default true),
plus the common ones (:mod:`ninefruits.lms.connectors.support`). Courses are found by ``idnumber``
(then adopted by ``shortname`` when no other system owns it), users by ``idnumber`` then email."""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import TYPE_CHECKING, Any

from . import support
from .base import PlatformCourse
from .support import INSTRUCTOR, STUDENT, CourseProfile, LmsConnectorError, UserProfile

if TYPE_CHECKING:
    from ninefruits.lms.models import LmsPlatform
    from ninefruits.offering.models import Section
    from ninefruits.security.models import User

DRIVER = "moodle"
ROLES: dict[str, int | str] = {INSTRUCTOR: 3, STUDENT: 5}


def form(parameters: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """PHP style form encoding: ``courses[0][fullname]=...``."""
    flat: dict[str, str] = {}
    for key, value in parameters.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            flat.update(form(value, name))
        elif isinstance(value, list):
            flat.update(form({str(index): item for index, item in enumerate(value)}, name))
        elif value is not None:
            flat[name] = str(int(value)) if isinstance(value, bool) else str(value)
    return flat


def _timestamp(day: Any, end: bool = False) -> int | None:
    if day is None:
        return None
    return int(datetime.combine(day, time.max if end else time.min, tzinfo=UTC).timestamp())


class MoodleConnector:
    def ensure_course(self, platform: LmsPlatform, section: Section) -> PlatformCourse:
        course = CourseProfile.of(platform, section)
        found = self._find_course(platform, "idnumber", course.external_id) or self._find_course(
            platform, "shortname", course.code, unclaimed=True
        )
        if found is not None:
            return self._course(platform, str(found["id"]))
        created = self._call(
            platform,
            "core_course_create_courses",
            {
                "courses": [
                    {
                        "fullname": course.title,
                        "shortname": course.code,
                        "idnumber": course.external_id,
                        "categoryid": int(support.option(platform, "category_id", 1)),
                        "startdate": _timestamp(course.starts_on),
                        "enddate": _timestamp(course.ends_on, end=True),
                        "visible": 1 if support.flag(platform, "course_visible", True) else 0,
                    }
                ]
            },
        )
        if not isinstance(created, list) or not created or "id" not in created[0]:
            raise LmsConnectorError.platform(DRIVER, "core_course_create_courses", "no course id returned")
        return self._course(platform, str(created[0]["id"]))

    def ensure_user(self, platform: LmsPlatform, user: User) -> str:
        profile = UserProfile.of(platform, user)
        for field, value in (("idnumber", profile.external_id), ("email", profile.email)):
            found = self._call(platform, "core_user_get_users_by_field", {"field": field, "values": [value]})
            if isinstance(found, list) and found and "id" in found[0]:
                return str(found[0]["id"])
        auth = str(support.option(platform, "user_auth", "manual"))
        created = self._call(
            platform,
            "core_user_create_users",
            {
                "users": [
                    {
                        "username": profile.username.lower(),
                        "auth": auth,
                        # Manual accounts get a generated password mailed by Moodle; SSO accounts need none.
                        "createpassword": 1 if auth == "manual" else None,
                        "firstname": profile.given_name,
                        "lastname": profile.family_name,
                        "email": profile.email,
                        "idnumber": profile.external_id,
                    }
                ]
            },
        )
        if not isinstance(created, list) or not created or "id" not in created[0]:
            raise LmsConnectorError.platform(DRIVER, "core_user_create_users", "no user id returned")
        return str(created[0]["id"])

    def enroll(self, platform: LmsPlatform, course_id: str, user_id: str, role: str) -> None:
        self._call(
            platform,
            "enrol_manual_enrol_users",
            {
                "enrolments": [
                    {
                        "roleid": int(support.role(platform, role, ROLES)),
                        "userid": int(user_id),
                        "courseid": int(course_id),
                    }
                ]
            },
        )

    def unenroll(self, platform: LmsPlatform, course_id: str, user_id: str) -> None:
        self._call(
            platform,
            "enrol_manual_unenrol_users",
            {"enrolments": [{"userid": int(user_id), "courseid": int(course_id)}]},
        )

    def members(self, platform: LmsPlatform, course_id: str) -> dict[str, str]:
        users = self._call(
            platform,
            "core_enrol_get_enrolled_users",
            {"courseid": int(course_id), "options": [{"name": "userfields", "value": "id,roles"}]},
        )
        members: dict[str, str] = {}
        for member in users if isinstance(users, list) else []:
            roles = [
                INSTRUCTOR
                if role.get("shortname") in ("editingteacher", "teacher")
                else support.contract_role(platform, str(role.get("roleid")), ROLES)
                for role in member.get("roles") or []
            ]
            members[str(member["id"])] = INSTRUCTOR if INSTRUCTOR in roles else (roles[0] if roles else STUDENT)
        return members

    def final_scores(self, platform: LmsPlatform, course_id: str) -> dict[str, float]:
        report = self._call(platform, "gradereport_user_get_grade_items", {"courseid": int(course_id)})
        scores: dict[str, float] = {}
        for grades in (report or {}).get("usergrades") or []:
            for item in grades.get("gradeitems") or []:
                raw = item.get("graderaw")
                if item.get("itemtype") != "course" or not isinstance(raw, int | float) or isinstance(raw, bool):
                    continue
                low = float(item.get("grademin") or 0)
                spread = float(item.get("grademax") if item.get("grademax") is not None else 100) - low
                if spread > 0:
                    scores[str(grades["userid"])] = round((float(raw) - low) / spread * 100, 2)
        return scores

    def _course(self, platform: LmsPlatform, course_id: str) -> PlatformCourse:
        return {"id": course_id, "url": f"{support.base_url(platform)}/course/view.php?id={course_id}"}

    def _find_course(
        self, platform: LmsPlatform, field: str, value: str, unclaimed: bool = False
    ) -> dict[str, Any] | None:
        found = self._call(platform, "core_course_get_courses_by_field", {"field": field, "value": value})
        for course in (found or {}).get("courses") or []:
            # A course found by shortname is adopted only when it carries no other system's idnumber.
            if not unclaimed or not course.get("idnumber"):
                return dict(course)
        return None

    def _call(self, platform: LmsPlatform, function: str, parameters: dict[str, Any]) -> Any:
        """One web service call. Moodle answers errors with HTTP 200 and an ``exception`` body."""
        data = {
            "wstoken": support.credential(platform, "token"),
            "wsfunction": function,
            "moodlewsrestformat": "json",
            **form(parameters),
        }
        with support.client(platform) as http:
            response = http.post(
                f"{support.base_url(platform)}/webservice/rest/server.php",
                data=data,
                headers={"Accept": "application/json"},
            )
        if response.is_error:
            raise LmsConnectorError.request(DRIVER, function, response)
        body = support.json_of(response)
        if isinstance(body, dict) and "exception" in body:
            detail = ": ".join(str(part) for part in (body.get("errorcode"), body.get("message")) if part)
            raise LmsConnectorError.platform(DRIVER, function, detail)
        return body
