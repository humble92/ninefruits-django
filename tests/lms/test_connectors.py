"""The platform connectors against mocked REST APIs (original
``tests/Feature/Lms/ConnectorsTest.php``): what each sends for a section and a user, how existing
courses and accounts are adopted, roster and score mapping, the errors the sync log shows, and the
Brightspace JWKS."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.cache import cache
from django.test import Client

from ninefruits.lms.actions import SyncSection
from ninefruits.lms.connectors import LmsConnectorError, NullConnector, connectors
from ninefruits.lms.connectors.blackboard import BlackboardConnector
from ninefruits.lms.connectors.brightspace import BrightspaceConnector
from ninefruits.lms.connectors.canvas import CanvasConnector
from ninefruits.lms.connectors.moodle import MoodleConnector
from ninefruits.lms.connectors.openedx import OpenEdxConnector
from ninefruits.lms.enums import LinkStatus, LmsDriver
from ninefruits.lms.models import LmsCourseLink, LmsPlatform, LmsUserLink

from .conftest import Lms

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(lms: Lms) -> Lms:
    cache.clear()
    lms.term.code = "2026-2"
    lms.term.save()
    lms.section.section_code = "01"
    lms.section.save()
    lms.record.institutional_email = "Kim.Student@Univ.Test"
    lms.record.save()
    return lms


def platform(
    driver: str, credentials: dict[str, str], options: dict[str, Any] | None = None, base: str = "https://lms.test"
) -> LmsPlatform:
    return LmsPlatform.objects.create(
        code=driver.upper(),
        name={"en": driver, "ko": driver, "zh-hans": driver},
        driver=driver,
        base_url=base,
        credentials=credentials,
        options=options or {},
        is_active=True,
        should_pull_grades=True,
    )


def form(request: httpx.Request) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(request.content.decode()).items()}


def body(request: httpx.Request) -> Any:
    return json.loads(request.content or b"null")


def sent(route: respx.Route | respx.Router, check: Any) -> bool:
    return any(check(call.request) for call in route.calls)


def test_every_driver_has_a_connector_and_the_records_only_one_stays(setup: Lms) -> None:
    registry = connectors()
    assert all(registry.is_implemented(driver) for driver in LmsDriver.values)
    assert isinstance(registry.for_platform(setup.platform), NullConnector)
    assert isinstance(registry.for_platform(platform("canvas", {})), CanvasConnector)


def test_options_as_the_admin_form_stores_them(setup: Lms) -> None:
    from ninefruits.lms.connectors import support

    moodle = platform(
        "moodle",
        {},
        {
            "role_student": "6",
            "roles": {"instructor": 4},
            "course_visible": "false",
            "create_users": "yes",
            "publish_courses": "",
            "course_available": "  ",
        },
    )
    assert support.role(moodle, "student", {"student": 5}) == "6"
    assert support.role(moodle, "instructor", {}) == "4"
    assert support.flag(moodle, "course_visible", True) is False
    assert support.flag(moodle, "create_users", False) is True
    assert support.flag(moodle, "missing", True) is True
    assert support.flag(moodle, "publish_courses", False) is False
    assert support.flag(moodle, "course_available", False) is False


@respx.mock
def test_missing_credentials_fail_before_any_call(setup: Lms) -> None:
    with pytest.raises(LmsConnectorError, match=r"\[moodle\] Credential \[token\] is missing\."):
        MoodleConnector().ensure_user(platform("moodle", {}), setup.student)
    assert not respx.calls


def moodle_answer(request: httpx.Request) -> httpx.Response:
    data = form(request)
    function = data["wsfunction"]
    answers: dict[str, Any] = {
        "core_course_get_courses_by_field": {
            "courses": [{"id": 99, "idnumber": "OTHER"}] if data.get("field") == "shortname" else []
        },
        "core_course_create_courses": [{"id": 42, "shortname": "x"}],
        "core_user_get_users_by_field": [{"id": 7}] if data.get("field") == "email" else [],
        "enrol_manual_enrol_users": None,
        "enrol_manual_unenrol_users": None,
        "core_enrol_get_enrolled_users": [
            {"id": 7, "roles": [{"roleid": 5, "shortname": "student"}]},
            {"id": 8, "roles": [{"roleid": 5, "shortname": "student"}, {"roleid": 3, "shortname": "editingteacher"}]},
        ],
        "gradereport_user_get_grade_items": {
            "usergrades": [
                {
                    "userid": 7,
                    "gradeitems": [
                        {"itemtype": "mod", "graderaw": 3},
                        {"itemtype": "course", "graderaw": 45, "grademin": 0, "grademax": 50},
                    ],
                },
                {"userid": 8, "gradeitems": [{"itemtype": "course", "graderaw": None, "grademin": 0, "grademax": 100}]},
            ]
        },
    }
    return httpx.Response(200, json=answers[function])


@respx.mock
def test_moodle(setup: Lms) -> None:
    route = respx.post("https://lms.test/webservice/rest/server.php").mock(side_effect=moodle_answer)
    moodle = platform("moodle", {"token": "ws-token"}, {"category_id": 4})
    connector = MoodleConnector()

    # A course with the same shortname owned by another system is not adopted.
    assert connector.ensure_course(moodle, setup.section) == {
        "id": "42",
        "url": "https://lms.test/course/view.php?id=42",
    }
    # The account with the institutional email already exists.
    assert connector.ensure_user(moodle, setup.student) == "7"
    connector.enroll(moodle, "42", "7", "student")
    connector.unenroll(moodle, "42", "7")
    assert connector.members(moodle, "42") == {"7": "student", "8": "instructor"}
    assert connector.final_scores(moodle, "42") == {"7": 90.0}

    code = f"2026-2-{setup.section.course.code}-01"
    assert sent(
        route,
        lambda r: (
            form(r)["wsfunction"] == "core_course_create_courses"
            and form(r)["wstoken"] == "ws-token"
            and form(r)["courses[0][shortname]"] == code
            and form(r)["courses[0][idnumber]"] == f"NF-S{setup.section.pk}"
            and form(r)["courses[0][categoryid]"] == "4"
        ),
    )
    assert sent(route, lambda r: form(r).get("field") == "email" and form(r)["values[0]"] == "kim.student@univ.test")
    assert sent(
        route, lambda r: form(r)["wsfunction"] == "enrol_manual_enrol_users" and form(r)["enrolments[0][roleid]"] == "5"
    )


@respx.mock
def test_moodle_creates_accounts_and_reports_web_service_errors(setup: Lms) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        function = form(request)["wsfunction"]
        if function == "core_user_get_users_by_field":
            return httpx.Response(200, json=[])
        if function == "core_user_create_users":
            return httpx.Response(200, json=[{"id": 11, "username": "x"}])
        return httpx.Response(
            200,
            json={
                "exception": "webservice_access_exception",
                "errorcode": "accessexception",
                "message": "Access control exception",
            },
        )

    route = respx.post("https://lms.test/webservice/rest/server.php").mock(side_effect=answer)
    moodle = platform("moodle", {"token": "t"}, {"user_auth": "oidc"})
    assert MoodleConnector().ensure_user(moodle, setup.student) == "11"
    with pytest.raises(
        LmsConnectorError, match="core_enrol_get_enrolled_users failed: accessexception: Access control exception"
    ):
        MoodleConnector().members(moodle, "1")
    assert sent(
        route,
        lambda r: (
            form(r)["wsfunction"] == "core_user_create_users"
            and form(r)["users[0][auth]"] == "oidc"
            and "users[0][createpassword]" not in form(r)
            and form(r)["users[0][idnumber]"] == f"NF-U{setup.student.pk}"
        ),
    )


@respx.mock
def test_blackboard(setup: Lms) -> None:
    api = "https://bb.test/learn/api/public"
    token = respx.post(f"{api}/v1/oauth2/token").mock(
        return_value=httpx.Response(200, json={"access_token": "bb-token", "expires_in": 3600})
    )
    respx.get(url__regex=rf"{api}/v3/courses/externalId:.*").mock(
        return_value=httpx.Response(404, json={"status": 404})
    )
    create = respx.post(f"{api}/v3/courses").mock(
        return_value=httpx.Response(
            201, json={"id": "_12_1", "externalAccessUrl": "https://bb.test/ultra/courses/_12_1/cl/outline"}
        )
    )
    respx.get(url__regex=rf"{api}/v1/users/externalId.*").mock(return_value=httpx.Response(404, json={}))
    respx.get(url__regex=rf"{api}/v1/users/userName.*").mock(return_value=httpx.Response(200, json={"id": "_5_1"}))
    membership = f"{api}/v1/courses/_12_1/users/_5_1"
    respx.put(membership).mock(return_value=httpx.Response(409, json={"status": 409}))
    patch = respx.patch(membership).mock(return_value=httpx.Response(200, json={}))
    respx.delete(membership).mock(return_value=httpx.Response(204))

    def members(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("offset") == "1":
            return httpx.Response(200, json={"results": [{"userId": "_6_1", "courseRoleId": "Instructor"}]})
        return httpx.Response(
            200,
            json={
                "results": [{"userId": "_5_1", "courseRoleId": "Student"}],
                "paging": {"nextPage": "/learn/api/public/v1/courses/_12_1/users?offset=1&limit=1"},
            },
        )

    respx.get(f"{api}/v1/courses/_12_1/users").mock(side_effect=members)
    respx.get(f"{api}/v2/courses/_12_1/gradebook/columns").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {"id": "_1_1", "externalGrade": False},
                    {"id": "_2_1", "externalGrade": True, "score": {"possible": 200}},
                ]
            },
        )
    )
    respx.get(f"{api}/v2/courses/_12_1/gradebook/columns/_2_1/users").mock(
        return_value=httpx.Response(
            200,
            json={"results": [{"userId": "_5_1", "score": 120, "displayGrade": {"score": 150}}, {"userId": "_6_1"}]},
        )
    )
    bb = platform(
        "blackboard",
        {"key": "app-key", "secret": "app-secret"},
        {"data_source_id": "externalId:SIS"},
        "https://bb.test",
    )
    connector = BlackboardConnector()

    assert connector.ensure_course(bb, setup.section) == {
        "id": "_12_1",
        "url": "https://bb.test/ultra/courses/_12_1/cl/outline",
    }
    assert connector.ensure_user(bb, setup.student) == "_5_1"
    # The membership exists already: it is updated instead.
    connector.enroll(bb, "_12_1", "_5_1", "instructor")
    connector.unenroll(bb, "_12_1", "_5_1")
    assert connector.members(bb, "_12_1") == {"_5_1": "student", "_6_1": "instructor"}
    assert connector.final_scores(bb, "_12_1") == {"_5_1": 75.0}

    # One token for all calls (cached), sent as basic authentication.
    assert token.call_count == 1
    assert token.calls[0].request.headers["Authorization"].startswith("Basic ")
    assert body(create.calls[0].request)["externalId"] == f"NF-S{setup.section.pk}"
    assert create.calls[0].request.headers["Authorization"] == "Bearer bb-token"
    assert body(patch.calls[0].request)["courseRoleId"] == "Instructor"


@respx.mock
def test_open_edx(setup: Lms) -> None:
    key = f"course-v1:UNIV+{setup.section.course.code}+2026-2_01"
    username = f"kim_student_{setup.student.pk}"
    respx.post("https://edx.test/oauth2/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "edx-jwt", "expires_in": 3600})
    )
    run = respx.get(f"https://studio.edx.test/api/v1/course_runs/{key}/")
    run.side_effect = [
        httpx.Response(404, json={}),
        httpx.Response(200, json={"team": [{"user": "lee", "role": "instructor"}]}),
    ]
    create = respx.post("https://studio.edx.test/api/v1/course_runs/").mock(
        return_value=httpx.Response(201, json={"id": key})
    )
    team = respx.patch(f"https://studio.edx.test/api/v1/course_runs/{key}/").mock(
        return_value=httpx.Response(200, json={})
    )
    respx.get("https://edx.test/api/user/v1/accounts").mock(return_value=httpx.Response(200, json=[]))
    register = respx.post("https://edx.test/api/user/v1/account/registration/").mock(
        return_value=httpx.Response(200, json={"success": True})
    )
    enrollment = respx.post("https://edx.test/api/enrollment/v1/enrollment").mock(
        return_value=httpx.Response(200, json={})
    )

    def enrollments(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("cursor") == "abc":
            return httpx.Response(
                200,
                json={
                    "next": None,
                    "results": [{"user": "lee", "is_active": True}, {"user": "gone", "is_active": False}],
                },
            )
        return httpx.Response(
            200,
            json={
                "next": "https://edx.test/api/enrollment/v1/enrollments/?course_id=x&cursor=abc",
                "results": [{"user": username, "is_active": True}],
            },
        )

    respx.get("https://edx.test/api/enrollment/v1/enrollments/").mock(side_effect=enrollments)
    respx.get(f"https://edx.test/api/grades/v1/courses/{key}/").mock(
        return_value=httpx.Response(
            200,
            json={
                "next": None,
                "results": [{"username": "lee", "percent": None}, {"username": "kim", "percent": 0.873}],
            },
        )
    )
    edx = platform(
        "openedx",
        {"client_id": "cid", "client_secret": "cs"},
        {"org": "UNIV", "studio_url": "https://studio.edx.test"},
        "https://edx.test",
    )
    connector = OpenEdxConnector()

    assert connector.ensure_course(edx, setup.section) == {"id": key, "url": f"https://edx.test/courses/{key}/"}
    assert connector.ensure_user(edx, setup.student) == username
    connector.enroll(edx, key, "lee", "instructor")
    connector.unenroll(edx, key, username)
    assert connector.members(edx, key) == {username: "student", "lee": "instructor"}
    assert connector.final_scores(edx, key) == {"kim": 87.3}

    created = body(create.calls[0].request)
    assert (created["org"], created["run"]) == ("UNIV", "2026-2_01")
    assert create.calls[0].request.headers["Authorization"] == "JWT edx-jwt"
    assert body(team.calls[0].request) == {"team": [{"user": "lee", "role": "instructor"}]}
    assert body(enrollment.calls[-1].request) == {
        "user": username,
        "mode": "audit",
        "is_active": False,
        "course_details": {"course_id": key},
    }
    assert form(register.calls[0].request)["email"] == "kim.student@univ.test"


@respx.mock
def test_brightspace_signs_assertions_and_publishes_the_public_key(setup: Lms) -> None:
    pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        .decode()
    )
    d2l = platform(
        "brightspace",
        # Pasted on one line, as the admin form's key=value line takes it.
        {"client_id": "d2l-client", "private_key": pem.replace("\n", " "), "key_id": "k1"},
        {"course_template_id": 6606, "user_role_id": 110, "role_instructor": 109, "role_student": 110},
        "https://d2l.test",
    )
    response = Client().get("/lms/BRIGHTSPACE/jwks.json")
    assert response.status_code == 200
    keys = response.json()
    assert keys["keys"][0]["kid"] == "k1"
    assert Client().get("/lms/NOPE/jwks.json").status_code == 404

    lp = "https://d2l.test/d2l/api/lp/1.50"
    token = respx.post("https://auth.brightspace.com/core/connect/token").mock(
        return_value=httpx.Response(200, json={"access_token": "d2l-token", "expires_in": 3600})
    )
    respx.get(f"{lp}/orgstructure/").mock(
        return_value=httpx.Response(200, json={"PagingInfo": {"Bookmark": None, "HasMoreItems": False}, "Items": []})
    )
    course = respx.post(f"{lp}/courses/").mock(return_value=httpx.Response(200, json={"Identifier": 8123}))
    respx.get(f"{lp}/users/").mock(return_value=httpx.Response(404, json=[]))
    user = respx.post(f"{lp}/users/").mock(return_value=httpx.Response(200, json={"UserId": 345}))
    enroll = respx.post(f"{lp}/enrollments/").mock(return_value=httpx.Response(200, json={}))
    respx.delete(f"{lp}/enrollments/orgUnits/8123/users/345").mock(return_value=httpx.Response(200, json={}))

    def members(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("bookmark") is None:
            return httpx.Response(
                200,
                json={
                    "PagingInfo": {"Bookmark": "345", "HasMoreItems": True},
                    "Items": [{"User": {"Identifier": "345"}, "Role": {"Id": 110}}],
                },
            )
        return httpx.Response(
            200,
            json={
                "PagingInfo": {"Bookmark": None, "HasMoreItems": False},
                "Items": [{"User": {"Identifier": "400"}, "Role": {"Id": 109}}],
            },
        )

    respx.get(f"{lp}/enrollments/orgUnits/8123/users/").mock(side_effect=members)
    respx.get("https://d2l.test/d2l/api/le/1.82/8123/grades/final/values/").mock(
        return_value=httpx.Response(
            200,
            json={
                "Next": None,
                "Objects": [
                    {"User": {"Identifier": "345"}, "GradeValue": {"PointsNumerator": 41, "PointsDenominator": 50}},
                    {"User": {"Identifier": "400"}, "GradeValue": None},
                ],
            },
        )
    )
    connector = BrightspaceConnector()

    assert connector.ensure_course(d2l, setup.section) == {"id": "8123", "url": "https://d2l.test/d2l/home/8123"}
    assert connector.ensure_user(d2l, setup.student) == "345"
    connector.enroll(d2l, "8123", "345", "student")
    connector.unenroll(d2l, "8123", "345")
    assert connector.members(d2l, "8123") == {"345": "student", "400": "instructor"}
    assert connector.final_scores(d2l, "8123") == {"345": 82.0}

    grant = form(token.calls[0].request)
    public = jwt.PyJWK(keys["keys"][0]).key
    claims = jwt.decode(
        grant["client_assertion"],
        public,
        algorithms=["RS256"],
        audience="https://auth.brightspace.com/core/connect/token",
    )
    assert (claims["iss"], grant["grant_type"]) == ("d2l-client", "client_credentials")
    assert body(course.calls[0].request)["Code"] == f"2026-2-{setup.section.course.code}-01"
    assert body(user.calls[0].request)["OrgDefinedId"] == f"NF-U{setup.student.pk}"
    assert body(enroll.calls[0].request)["RoleId"] == 110

    # Course role ids are org-specific: there is no default.
    d2l.options = {}
    d2l.save()
    with pytest.raises(LmsConnectorError, match=r"Option \[role_student\] is missing\."):
        connector.enroll(d2l, "1", "2", "student")


@respx.mock
def test_canvas(setup: Lms) -> None:
    api = "https://canvas.test/api/v1"
    respx.get(url__regex=rf"{api}/courses/sis_course_id:.*").mock(
        return_value=httpx.Response(404, json={"errors": [{"message": "not found"}]})
    )
    course = respx.post(f"{api}/accounts/3/courses").mock(return_value=httpx.Response(200, json={"id": 501}))
    respx.get(url__regex=rf"{api}/users/sis_(user|login)_id:.*").mock(return_value=httpx.Response(404, json={}))
    user = respx.post(f"{api}/accounts/3/users").mock(return_value=httpx.Response(200, json={"id": 77}))
    enroll = respx.post(f"{api}/courses/501/enrollments").mock(return_value=httpx.Response(200, json={"id": 9001}))
    conclude = respx.delete(url__regex=rf"{api}/courses/501/enrollments/9001.*").mock(
        return_value=httpx.Response(200, json={})
    )

    following = f"{api}/courses/501/enrollments?page=2&per_page=100"

    def enrollments(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if params.get("user_id"):
            return httpx.Response(200, json=[{"id": 9001, "user_id": 77, "type": "StudentEnrollment"}])
        if params.get("page") == "2":
            return httpx.Response(
                200,
                json=[
                    {"id": 9003, "user_id": 80, "type": "TeacherEnrollment"},
                    {"id": 9004, "user_id": 80, "type": "StudentEnrollment"},
                ],
            )
        return httpx.Response(
            200,
            json=[
                {"id": 9001, "user_id": 77, "type": "StudentEnrollment", "grades": {"final_score": 81.5}},
                {
                    "id": 9002,
                    "user_id": 78,
                    "type": "StudentEnrollment",
                    "grades": {"final_score": 70, "override_score": 90},
                },
            ],
            headers={"Link": f'<{following}>; rel="next", <{api}/courses/501/enrollments?page=1>; rel="first"'},
        )

    respx.get(f"{api}/courses/501/enrollments").mock(side_effect=enrollments)
    canvas = platform(
        "canvas",
        {"token": "canvas-token"},
        {"account_id": 3, "authentication_provider_id": "saml"},
        "https://canvas.test",
    )
    connector = CanvasConnector()

    assert connector.ensure_course(canvas, setup.section) == {"id": "501", "url": "https://canvas.test/courses/501"}
    assert connector.ensure_user(canvas, setup.student) == "77"
    connector.enroll(canvas, "501", "77", "student")
    connector.unenroll(canvas, "501", "77")
    assert connector.members(canvas, "501") == {"77": "student", "78": "student", "80": "instructor"}
    assert connector.final_scores(canvas, "501") == {"77": 81.5, "78": 90.0}

    assert body(course.calls[0].request)["course"]["sis_course_id"] == f"NF-S{setup.section.pk}"
    assert course.calls[0].request.headers["Authorization"] == "Bearer canvas-token"
    pseudonym = body(user.calls[0].request)["pseudonym"]
    assert (pseudonym["unique_id"], pseudonym["authentication_provider_id"]) == ("kim.student@univ.test", "saml")
    assert body(enroll.calls[0].request)["enrollment"]["type"] == "StudentEnrollment"
    # Concluded, not deleted: the grades stay on the platform.
    assert conclude.calls[0].request.url.params["task"] == "conclude"


@respx.mock
def test_a_section_links_through_the_registry_with_a_real_driver(setup: Lms) -> None:
    section_id = setup.section.pk
    respx.post("https://lms.test/webservice/rest/server.php").mock(
        side_effect=lambda request: httpx.Response(
            200,
            json={"courses": [{"id": 5, "idnumber": f"NF-S{section_id}"}]}
            if form(request)["wsfunction"] == "core_course_get_courses_by_field"
            else None,
        )
    )
    moodle = platform("moodle", {"token": "t"})
    moodle.should_sync_enrollments = False
    moodle.save()
    SyncSection()(moodle, setup.section)
    link = LmsCourseLink.objects.get(section=setup.section, platform=moodle)
    assert (link.status, link.external_course_id) == (LinkStatus.LINKED, "5")
    assert not LmsUserLink.objects.filter(platform=moodle).exists()
