# LMS 연동 가이드

- 작성일: 2026-10-24 (Phase 12; 2026-11-29 내장 커넥터 5종 추가. 원본 [LMS 연동 가이드](https://github.com/humble92/ninefruits-laravel/blob/main/docs/lms-integration-guide.md)를 Django·Python 커넥터 기준으로 다시 씀)
- 대상: LMS 연동을 구현할 개발자, 연동을 운영할 시스템 관리자
- 관련: [이식 계획 12절](../porting/porting-plan.md#12-lms-연동과-api), 원본 [ADR 0017](https://github.com/humble92/ninefruits-laravel/blob/main/porting/decisions/0017-lms-integration.md), [ADR 0004-django (API 토큰)](../porting/decisions/0004-django-api-tokens.md), [관리자 매뉴얼 28장](manual/ko/admin/28-lms-integration.md), [운영 명령](manual/ko/operations/commands.md#lms-연동-phase-12)

## 1. 원칙

| 데이터 | 원본 | 흐름 |
|---|---|---|
| 사용자, 개설강좌, 수강 명단 | 학사 시스템 | 학사 → LMS (이벤트 즉시 + 야간 대조) |
| 강의 콘텐츠, 과제, 퀴즈, 원점수 | LMS | LMS 안에 머묾 |
| 최종 점수 | LMS → 학사 **초안** | 교원이 성적 입력 화면에서 불러와 확인 후 저장·제출 |
| 확정 성적 | 학사 시스템 | LMS로 보내지 않음 |

학사 시스템은 특정 LMS에 묶이지 않는다. 플랫폼마다 **드라이버**(어떤 커넥터로 말하는가)와 인증 정보를 두고, 같은 커넥터로 여러 플랫폼(캠퍼스별 Moodle 등)을 운영할 수 있다.

## 2. 만들어진 기반

| 구성 | 위치 |
|---|---|
| 표 `lms_platforms`(드라이버, URL, 암호화된 인증 정보, 옵션), `lms_course_links`(개설강좌 ↔ 플랫폼 강좌), `lms_user_links`(사용자 ↔ 플랫폼 사용자), `lms_sync_logs`(단계별 결과) | 모델 `ninefruits/lms/models.py`. 표·제약·감사 트리거·RLS 정책(`db/sql/policies/lms.sql`)은 원본 DDL 재생(`core/0047`) |
| 커넥터 인터페이스 `LmsConnector`(`typing.Protocol`): `ensure_course`, `ensure_user`, `enroll`, `unenroll`, `members`, `final_scores` | `ninefruits/lms/connectors/base.py` |
| `NullConnector`: 호출 없이 결정적 ID(`course-{개설강좌 id}`, `user-{사용자 id}`)를 돌려준다. 플랫폼 구성원은 항상 비어 있다고 답해 대조가 모두를 다시 추가한다 | `ninefruits/lms/connectors/null.py` |
| `ConnectorRegistry`: 드라이버 → 커넥터. 내장 드라이버는 `null`과 Moodle, Open edX, D2L Brightspace, Blackboard Learn, Canvas(5절). 등록되지 않은 드라이버는 동기화 때 실패로 기록되고 강좌 연결이 "실패"가 된다 | `ninefruits/lms/connectors/registry.py`, `connectors()` |
| 플랫폼 커넥터와 공통 지원(이름·매칭·토큰·오류) | `ninefruits/lms/connectors/{moodle,openedx,brightspace,blackboard,canvas,support}.py` |
| 공개 경로 `GET /lms/{플랫폼 코드}/jwks.json`: D2L Brightspace 플랫폼의 공개키(JWKS). 다른 드라이버는 404 | `ninefruits/lms/views/jwks.py` |
| 이벤트 → Celery 작업(커밋 뒤): `SectionPublished` → `lms.sync_section`, `EnrollmentConfirmed`/`EnrollmentDropped` → `lms.sync_enrollment`, `GradesFinalized` → (보내지 않음). 활성 플랫폼만, 수강 명단은 **수강 명단 동기화**가 켜진 플랫폼만 | `ninefruits/lms/listeners.py`, `tasks.py` |
| Action: `SyncSection`(강좌 + 교원 + 수강생), `SyncEnrollment`, `PullGrades`, `ReconcilePlatform`, `SavePlatform`, `RecordPlatformCallback` | `ninefruits/lms/actions/` |
| 단계 기록 `SyncLogger`: 대기 → 성공/실패/건너뜀. 단계는 savepoint 안에서 돌고, 실패하면 단계의 쓰기만 되돌린 뒤 기록을 "실패"로 남기고 예외를 다시 던진다(작업이 재시도) | `ninefruits/lms/services/sync_logger.py` |
| 명령 `lms_sync {platform}`, `lms_reconcile [platform]`, beat 작업 `lms.reconcile`(매일 02:30) | `ninefruits/lms/management/commands/`, `config/celery.py` |
| 관리 화면 **LMS 연동 > LMS 플랫폼 / 강좌 연결 / 동기화 기록**, 포털 강좌 상세와 담당 강좌의 LMS 링크, 성적 입력의 **LMS 점수 불러오기** | `ninefruits/lms/admin/`, `services/portal.py`, `services/grades.py` |
| API `/api/v1/lms/platforms/...`(플랫폼 조회, 강좌 연결 목록, 동기화 결과 콜백, 점수 전달) | `ninefruits/api/views/lms.py`, 4절 |

## 3. 커넥터 구현 절차

내장 커넥터(5절)가 없는 플랫폼이나 기관 맞춤 커넥터를 만들 때의 절차다. 아래 Moodle 예시는 구조 설명용이다. 실제 Moodle 커넥터는 내장되어 있다(5.2.1).

### 3.1 클래스

`LmsConnector` Protocol의 여섯 메서드를 가진 클래스를 만든다. 상속은 필요 없다(구조적 타입). 커넥터는 **상태를 갖지 않는다**: 메서드마다 플랫폼(`platform.base_url`, `platform.credential("token")`, `platform.options`)을 받는다. HTTP는 프로젝트가 이미 쓰는 httpx로 한다.

```python
# myuniversity/lms/moodle.py
from __future__ import annotations

import httpx

from ninefruits.lms.connectors import PlatformCourse


class MoodleConnector:
    """Moodle 4.x Web Services (REST)."""

    timeout = 30

    def _call(self, platform, function: str, **params) -> object:
        response = httpx.post(
            f"{platform.base_url.rstrip('/')}/webservice/rest/server.php",
            data={
                "wstoken": platform.credential("token"),
                "wsfunction": function,
                "moodlewsrestformat": "json",
                **params,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        body = response.json()
        if isinstance(body, dict) and body.get("exception"):
            raise RuntimeError(f"Moodle {function}: {body.get('message')}")
        return body

    def ensure_course(self, platform, section) -> PlatformCourse:
        ...  # core_course_get_courses_by_field(idnumber=section.pk) 또는 core_course_create_courses
        return {"id": str(course_id), "url": f"{platform.base_url}/course/view.php?id={course_id}"}

    def ensure_user(self, platform, user) -> str: ...
    def enroll(self, platform, course_id: str, user_id: str, role: str) -> None: ...
    def unenroll(self, platform, course_id: str, user_id: str) -> None: ...
    def members(self, platform, course_id: str) -> dict[str, str]: ...
    def final_scores(self, platform, course_id: str) -> dict[str, float]: ...
```

- 역할 인수 `role`은 `"instructor"` 또는 `"student"`(`ninefruits.lms.enums.INSTRUCTOR`, `STUDENT`)다. 플랫폼 역할 ID는 `platform.options`(예: `{"roles": {"instructor": 3, "student": 5}}`)에 둔다. 관리 화면에는 옵션 입력이 없으므로 셸이나 데이터 마이그레이션으로 넣는다.
- 오류는 **예외로 던진다**. `SyncLogger`가 메시지(1,000자)를 실패로 기록하고 Celery 작업이 3회(60초 간격) 재시도한다. 권한 없음처럼 재시도해도 소용없는 오류는 원인이 드러나는 메시지로 던진다.
- 인증 정보는 키 이름을 정해 문서화한다(Moodle: `token`, Open edX: `client_id`, `client_secret`). 값은 `lms_platforms.credentials`에 암호화되어 저장된다(아래 3.3).

### 3.2 식별자와 멱등성

- 학사 측 키는 `sections.id`, `users.id`다. 플랫폼 측 ID는 `lms_course_links.external_course_id`, `lms_user_links.external_user_id`에 저장된다.
- 커넥터는 **같은 입력에 같은 ID**를 돌려주어야 한다. `ensure_course`·`ensure_user`는 먼저 찾고 없을 때만 만든다. 사용자 매칭 키는 기관 이메일(`student_records.institutional_email` 또는 `users.email`)을 권장한다.
- `enroll`을 두 번 불러도 결과가 같아야 한다(이미 등록된 구성원은 그대로).
- `members`는 플랫폼 강좌의 구성원 `{외부 사용자 ID: 역할}`, `final_scores`는 `{외부 사용자 ID: 점수(0~100)}`다.

### 3.3 등록과 설정

드라이버 이름(`lms_platforms.driver`, 32자)과 커넥터를 잇는 방법은 둘이다.

1. 설정 `LMS_CONNECTORS`(배포별, 코드 변경 없음):

   ```python
   # config/settings/production.py 등
   LMS_CONNECTORS = {"moodle": "myuniversity.lms.moodle.MoodleConnector"}
   ```

2. 앱의 `AppConfig.ready()`에서 등록:

   ```python
   from ninefruits.lms.connectors import connectors

   connectors().register("moodle", MoodleConnector)  # 클래스, 팩토리 함수 또는 점 경로
   ```

드라이버 목록(`LmsDriver`: `null`, `moodle`, `openedx`, `brightspace`, `blackboard`, `canvas`)에 없는 드라이버라면 `ninefruits/lms/enums.py`에 값을 추가한다(관리 화면의 선택지). 커넥터가 없는 드라이버는 관리 화면에서 "(아직 구현되지 않음)"으로 표시된다. 내장 드라이버에 같은 이름으로 등록하면 내장 커넥터를 대체한다.

인증 정보는 PII 암호화 키(`PII_ENCRYPTION_KEY`, AES-256-GCM)로 암호화된다. 키를 바꾸면 이전 키(`PII_PREVIOUS_KEYS`)로 계속 읽힌다. `pii_reencrypt`는 인증 정보를 다시 암호화하지 않으므로, 이전 키를 지우기 전에 플랫폼 수정 화면에서 인증 정보를 다시 입력한다.

### 3.4 테스트 더블

실제 플랫폼 없이 커넥터 자리에 가짜를 넣어 검증한다(원본 `app()->bind` 대응).

```python
from ninefruits.lms.connectors import NullConnector, connectors


class ScoringConnector(NullConnector):
    def final_scores(self, platform, course_id):
        return {"user-12": 87.5}


def test_imports_scores(...):
    with connectors().override("null", ScoringConnector()):
        ...
```

HTTP 커넥터 자체는 `respx`(httpx 가짜 응답)로 단위 테스트한다. 연동 흐름 전체의 예는 `tests/lms/test_lms.py`(이벤트, 명령, 대조, 점수 초안, 포털, RLS), API는 `tests/api/test_api.py`다. 실제 플랫폼 시험은 Docker Compose에 시험 인스턴스를 붙여(`compose.override.yaml`) 수동으로 한다.

## 4. 플랫폼이 부르는 API

플랫폼이 비동기로 처리하거나 점수를 밀어 보내는 경우를 위한 콜백이다. `lms.manage` 권한만 가진 서비스 계정을 만들고 토큰을 발급한다([ADR 0004-django](../porting/decisions/0004-django-api-tokens.md)).

```bash
uv run manage.py api_issue_token moodle-sync@example.ac.kr --days=365 --reason="Moodle 콜백" --actor=admin@example.ac.kr
```

| 요청 | 내용 |
|---|---|
| `GET /api/v1/lms/platforms/` , `GET /api/v1/lms/platforms/{code}/` | 플랫폼(코드, 이름, 드라이버, URL, 사용 여부). 인증 정보는 나오지 않는다 |
| `GET /api/v1/lms/platforms/{code}/course-links/?term=2026-FA&status=linked` | 강좌 연결(개설강좌 id·이름, 학기, 플랫폼 강좌 ID·URL, 상태, 마지막 동기화·오류). `?limit=`·`?offset=` |
| `POST /api/v1/lms/platforms/{code}/sync-results/` | 단계 결과: `{"log_id"?, "operation", "status", "message"?, "section_id"?, "external_course_id"?, "external_url"?}`. `operation`은 `course.sync`, `enrollment.add`, `enrollment.remove`, `reconcile`, `status`는 `succeeded`, `failed`, `skipped`. `log_id`가 있으면 대기 중인 기록을 마치고, 없으면 새 기록을 남긴다. 강좌 결과는 강좌 연결을 "연결됨"(플랫폼 ID·URL) 또는 "실패"(메시지)로 바꾼다 |
| `POST /api/v1/lms/platforms/{code}/scores/` | 최종 점수: `{"external_course_id": "...", "scores": {"<외부 사용자 ID>": 87.5}}`(0~100, 한 번에 5,000건까지). 동기화 기록 `grades.delivered`로 남고, 응답은 개설강좌 id, 점수 수, 수강생과 맞은 수. **저장되지 않는다**: 성적 입력의 **LMS 점수 불러오기**가 커넥터의 `final_scores`가 비어 있으면 가장 최근 전달분을 쓴다 |

요청은 `Authorization: Token <token>` 헤더로 보낸다. 토큰별 600회/분 제한(`integration`)이 있다. 스키마는 `/api/schema/`, 관리자는 `/api/docs/`(Swagger UI)에서 볼 수 있다.

## 5. 내장 커넥터와 플랫폼별 설정

`ninefruits/lms/connectors/`에 다섯 플랫폼의 커넥터가 들어 있고 `ConnectorRegistry.DRIVERS`에 등록되어 있다(원본 [ADR 0018](https://github.com/humble92/ninefruits-laravel/blob/main/porting/decisions/0018-lms-connectors.md), [ADR 0005-django](../porting/decisions/0005-django-lms-connectors.md)). `null`(기록만)은 그대로 남아 있다.

| 드라이버 | 커넥터 | 플랫폼 |
|---|---|---|
| `null` | `null.NullConnector` | 없음(기록만) |
| `moodle` | `moodle.MoodleConnector` | Moodle 4.x/5.x |
| `openedx` | `openedx.OpenEdxConnector` | Open edX (Teak 이상) |
| `brightspace` | `brightspace.BrightspaceConnector` | D2L Brightspace |
| `blackboard` | `blackboard.BlackboardConnector` | Blackboard Learn (SaaS) |
| `canvas` | `canvas.CanvasConnector` | Canvas LMS |

공통 부분은 `support.py`에 있다: `CourseProfile`·`UserProfile`(보내는 형태), `credential`·`option`·`flag`·`role`(설정 읽기), `OAuthTokens`(client credentials 토큰 캐시, Django 캐시), `send`(httpx 호출), `LmsConnectorError`. 테스트는 `tests/lms/test_connectors.py`(respx로 플랫폼 API 모의)다. 기관이 커넥터를 바꾸고 싶으면 3.3절의 `LMS_CONNECTORS`로 같은 드라이버 이름에 자기 클래스를 지정한다(내장보다 우선).

**왜 플랫폼마다 따로 구현하나.** 다섯 플랫폼에 공통으로 쓸 수 있는 학사 → LMS 푸시 표준은 없다.

- LTI 1.3 Advantage는 도구를 실행하고 이미 있는 강좌의 명단과 점수를 다룰 뿐이다. 강좌·사용자·등록을 만들지 못한다.
- OneRoster는 학사 시스템이 서버가 되고 LMS가 가져가는 방식이다. D2L과 Blackboard만 기본으로 지원한다.

그래서 각 플랫폼의 REST API로 구현하고, 명명·매칭·토큰·오류 처리를 공통 계층으로 맞췄다.

### 5.1 공통 규칙

#### 5.1.1 식별자와 매칭

| 대상 | 학사 측 값 | 플랫폼에서 찾는 순서 |
|---|---|---|
| 강좌 | 외부 ID `{id_prefix}S{sections.id}`(기본 `NF-S123`), 코드 `{학기 코드}-{과목 코드}-{분반}`, 제목 `{과목명} ({분반})`, 기간 = 학기 세션 시작~종료 | 외부 ID 칸 → (Moodle만) 같은 shortname이면서 다른 시스템의 idnumber가 없는 강좌를 채택 → 새로 만듦 |
| 사용자 | 외부 ID `{id_prefix}U{users.id}`, 이메일 = 가장 최근 학적의 기관 이메일 또는 로그인 이메일(소문자), 사용자명 = 이메일(옵션 `username=external_id`면 외부 ID), 이름 = 로마자 이름 | 외부 ID 칸 → 이메일 또는 로그인 ID → 새로 만듦 |

- 커넥터는 같은 입력에 같은 ID를 돌려준다(멱등). 플랫폼 측 ID는 `lms_course_links.external_course_id`, `lms_user_links.external_user_id`에 저장된다.
- 새 계정의 비밀번호는 무작위 값이거나(Blackboard, Open edX), 플랫폼이 만든다(Moodle 수동 인증), 아니면 없다(SSO 인증). 로그인은 기관 SSO에 맡기는 것을 전제로 한다.
- 계약 역할은 `instructor`, `student` 두 가지다. 플랫폼 역할은 옵션 `role_instructor`, `role_student`로 바꿀 수 있다. 명단(`members`)은 반대로 계약 역할로 읽는다.

#### 5.1.2 공통 옵션

플랫폼 화면의 **옵션**에 한 줄에 `키=값`으로 넣는다. 역할은 평면 키(`role_student`)로 쓴다. 중첩 JSON의 `roles.student`도 읽는다.

| 키 | 기본값 | 뜻 |
|---|---|---|
| `id_prefix` | `NF-` | 외부 ID 접두사. 한 플랫폼을 여러 학사 시스템이 함께 쓸 때 바꾼다. **운영 중에는 바꾸지 않는다**(이미 만든 강좌를 못 찾는다) |
| `locale` | 앱 기본 로케일 | 강좌 제목 언어 |
| `username` | `email` | `external_id`면 사용자명을 외부 ID로 |
| `timeout` | `30` | HTTP 제한 시간(초) |
| `role_instructor`, `role_student` | 드라이버별 | 플랫폼 역할 ID 또는 이름 |

예/아니요 옵션은 `false`, `0`, `no`, `off`를 거짓으로 읽는다. 키가 없거나 값이 비어 있으면 기본값을 쓴다.

#### 5.1.3 오류와 재시도

- 오류는 `LmsConnectorError`으로 던진다. 메시지는 `[드라이버] 단계 failed: HTTP 상태 + 플랫폼 오류 문구` 형식이다. 설정 오류는 `[moodle] Credential [token] is missing.`처럼 키 이름을 담는다.
- `SyncLogger`가 실패로 기록하고 Celery 작업이 3회 재시도한다. 설정 오류는 재시도해도 같으므로 동기화 기록의 메시지를 보고 고친다.
- OAuth 토큰은 만료 60초 전까지 캐시한다. 401이면 토큰을 지우고 다음 재시도가 새로 받는다.

### 5.2 플랫폼별 설정

각 플랫폼에서 **연동 전용 서비스 계정**을 만들고 필요한 최소 권한만 준다. 실제 인스턴스에서 5.2.6 점검 목록을 확인한 뒤 **사용**을 켠다.

#### 5.2.1 Moodle (`moodle`, 4.x/5.x)

- 플랫폼 준비:
  - 사이트 관리 > 서버 > 웹 서비스에서 REST 프로토콜을 켠다.
  - 외부 서비스를 하나 만들어 아래 함수를 넣고, 서비스 계정에 토큰을 발급한다.
  - 함수: `core_course_get_courses_by_field`, `core_course_create_courses`, `core_user_get_users_by_field`, `core_user_create_users`, `enrol_manual_enrol_users`, `enrol_manual_unenrol_users`, `core_enrol_get_enrolled_users`, `gradereport_user_get_grade_items`.
  - 점수 읽기에는 `moodle/grade:viewall` 권한이 필요하다.
- 기본 URL: 사이트 주소(예: `https://moodle.example.ac.kr`). 인증 정보: `token`.
- 옵션:
  - `category_id`(기본 1): 새 강좌의 범주.
  - `role_instructor`(기본 3 editingteacher), `role_student`(기본 5 student).
  - `user_auth`(기본 `manual`): `oidc`, `saml2`, `oauth2` 등 SSO 인증이면 비밀번호 없이 만든다. `manual`이면 Moodle이 비밀번호를 만들어 메일로 보낸다.
  - `course_visible`(기본 true).
- 동작:
  - 강좌는 `idnumber`로 찾는다.
  - 등록·해제는 강좌의 수동 등록(manual) 방식으로 한다. 강좌에 수동 등록 방식이 켜져 있어야 한다.
  - 최종 점수는 강좌 총점이다. `graderaw`를 `grademin`~`grademax`에서 0~100으로 바꾼다.
  - Moodle은 오류도 HTTP 200으로 답하므로 `exception` 본문을 오류로 바꾼다.
  - 같은 이메일 계정이 여럿이면 첫 번째를 쓴다(`allowaccountssameemail`을 끈 상태를 권장).

#### 5.2.2 Open edX (`openedx`, Teak 이상)

- 플랫폼 준비:
  - LMS 관리(`/admin/oauth2_provider/application/`)에서 client credentials 애플리케이션을 만든다.
  - 사용자는 **전역 staff**(`is_staff`)인 서비스 계정이어야 한다. Studio 강좌 실행 API와 등록 목록 API가 staff를 요구한다.
- 기본 URL: LMS 주소. 인증 정보: `client_id`, `client_secret`.
- 옵션:
  - `org`(필수): 강좌 키의 기관.
  - `studio_url`(필수): CMS 주소.
  - `learning_url`: 학습 MFE 주소. 있으면 강좌 링크를 `{learning_url}/learning/course/{key}/home`으로 만든다.
  - `enrollment_mode`(기본 `audit`).
  - `create_users`(기본 true).
- 동작:
  - 강좌 키는 `course-v1:{org}+{과목 코드}+{학기 코드}_{분반}`이다. 허용되지 않는 문자는 `_`로 바꾼다.
  - 사용자는 이메일로 찾고 username을 외부 ID로 쓴다. 없으면 등록 API(`/api/user/v1/account/registration/`)로 만든다. 이때 username은 `{이메일 앞부분}_{사용자 id}`다.
  - 등록 API는 `ALLOW_PUBLIC_ACCOUNT_CREATION`과 사이트 필수 항목을 따르고 횟수 제한이 있다. SSO 자동 가입을 쓰는 곳은 `create_users=false`로 두고, 사용자가 한 번 로그인한 뒤 대조로 추가한다.
  - 교원은 등록 뒤 Studio 강좌 팀에 `instructor`로 **추가만** 한다. 팀에서 빼는 것은 Studio에서 한다. API의 전체 교체는 다른 팀원까지 지우기 때문이다.
  - 해제는 등록을 비활성화한다. 등록 모드는 `enrollment_mode`와 같아야 한다.
  - 최종 점수는 `/api/grades/v1/courses/{key}/`의 `percent`(0~1)×100이다.

#### 5.2.3 D2L Brightspace (`brightspace`)

- 인증: OAuth 2.0 client credentials와 **비밀키 JWT assertion**(RS256)이다. Brightspace의 서버 간 인증은 클라이언트 비밀값 없이 이 방식만 쓴다.
- 플랫폼 준비:
  1. RSA 키를 만든다: `openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out d2l.pem`.
  2. 학사 시스템에 플랫폼을 먼저 저장한다. 인증 정보는 `client_id`(임시 값), `private_key`(PEM 전체. 관리 화면의 한 줄 입력에 붙여 넣어도 줄바꿈을 복원한다), `key_id`(선택)이다.
  3. Brightspace **Manage Extensibility**에서 OAuth 2.0 앱을 client credentials로 등록한다.
     - JWKS URL: `https://{학사 시스템 주소}/lms/{플랫폼 코드}/jwks.json`.
     - 서비스 사용자를 묶고, 그 사용자에게 강좌 생성·사용자 생성·등록·성적 읽기 권한을 준다.
     - 받은 클라이언트 ID로 `client_id`를 바꾼다.
- 기본 URL: Brightspace 주소. 옵션:
  - `course_template_id`(필수): 강좌가 속할 강좌 템플릿.
  - `user_role_id`(필수): 새 사용자의 조직 역할.
  - `role_instructor`, `role_student`(필수): 강좌 역할 ID. 기관마다 다르므로 `/d2l/api/lp/{v}/roles/`로 확인한다.
  - `semester_id`: 학기 조직 단위. 없으면 붙이지 않는다.
  - `org_unit_type_id`(기본 3, 강좌 개설).
  - `lp_version`(기본 `1.50`), `le_version`(기본 `1.82`. 성적 경로는 1.82 이상).
  - `scope`(기본 `core:*:*`. 줄인다면 강좌·사용자·등록·`grades:gradevalues:read`를 포함).
  - `token_url`(기본 `https://auth.brightspace.com/core/connect/token`).
- 동작:
  - 강좌는 정확한 코드(`exactOrgUnitCode`)로 찾는다. 코드는 50자 이하이고 금지 문자는 `_`로 바꾼다.
  - 사용자는 `OrgDefinedId`로 찾고, 없으면 사용자명(이메일)으로 찾는다.
  - 같은 사용자를 다시 등록하면 역할이 바뀐다.
  - 최종 점수는 `/grades/final/values/`의 PointsNumerator/PointsDenominator다.
- 키 교체: 새 키를 `private_key`에 넣는다. 그러면 `key_id`가 바뀐다(직접 지정했다면 함께 바꾼다). JWKS는 5분 캐시되므로 Brightspace가 새 키를 읽을 때까지 잠시 실패할 수 있다.

#### 5.2.4 Blackboard Learn (`blackboard`)

- 플랫폼 준비:
  - Anthology 개발자 포털에 애플리케이션을 등록한다(키·비밀값·애플리케이션 ID).
  - Learn 관리 > REST API 통합에 애플리케이션 ID를 추가하고, 연동 사용자와 권한(강좌·사용자·등록 관리, 성적부 읽기)을 준다.
- 기본 URL: Learn 주소. 인증 정보: `key`, `secret`.
- 옵션:
  - `data_source_id`(예: `externalId:SIS.NINEFRUITS`): 학사 시스템이 만든 데이터를 표시한다. 미리 만들어 둔다.
  - `term_id`.
  - `course_available`(기본 true).
  - `role_instructor`(기본 `Instructor`), `role_student`(기본 `Student`).
- 동작:
  - 강좌와 사용자는 `externalId:`로 찾는다. 사용자는 없으면 `userName:`(이메일)으로 찾는다.
  - 새 사용자에게는 API가 요구하는 무작위 비밀번호를 준다.
  - 등록은 PUT으로 하고, 이미 있으면(409) PATCH로 역할을 바꾼다.
  - 최종 점수는 외부 성적 칸(`externalGrade`, 기본 전체 점수 칸)의 `displayGrade.score`/`score.possible`이다.
  - 강좌 링크는 플랫폼이 주는 `externalAccessUrl`이다.

#### 5.2.5 Canvas LMS (`canvas`)

- 플랫폼 준비: 서비스 계정을 계정 관리자로 두고 액세스 토큰을 발급한다. 계정 설정 > 승인된 통합 또는 개발자 키에서 한다. SIS ID를 쓰므로 SIS 관리 권한이 필요하다.
- 기본 URL: Canvas 주소. 인증 정보: `token`.
- 옵션:
  - `account_id`(기본 1): 새 강좌·사용자를 만들 계정 또는 하위 계정.
  - `publish_courses`(기본 false): 만들 때 게시.
  - `authentication_provider_id`: SAML 등 새 사용자 로그인 방식.
  - `unenroll_task`(기본 `conclude`: 점수 보존, `delete`: 삭제).
  - `role_instructor`(기본 `TeacherEnrollment`), `role_student`(기본 `StudentEnrollment`).
- 동작:
  - 강좌는 `sis_course_id:`로, 사용자는 `sis_user_id:`로 찾는다. 사용자는 없으면 `sis_login_id:`(이메일)로 찾는다.
  - 새 사용자는 확인 메일 없이 만든다.
  - 명단은 활성·초대 상태의 등록이고, 페이지는 `Link` 헤더로 넘긴다. 한 사람이 여러 등록을 가지면 교원 역할이 우선한다.
  - 최종 점수는 등록의 `override_score`(최종 성적 재정의)이고, 없으면 `final_score`(퍼센트)다.

#### 5.2.6 운영 전 점검 목록 (플랫폼마다)

1. 테스트 인스턴스에 플랫폼을 만들고 **사용**은 끈 채로 둔다.
2. `uv run manage.py lms_sync {코드} --term={학기} --dry-run`으로 대상 강좌 수를 본다.
3. 강좌 하나에서 **강좌 연결 > 다시 동기화**를 하고 플랫폼에서 강좌, 교원, 수강생을 확인한다.
4. 수강 취소 한 건을 처리하고 해제를 확인한다.
5. `uv run manage.py lms_reconcile {코드} --dry-run`으로 차이가 없는지 본다.
6. 플랫폼에서 점수를 넣고 성적 입력의 **LMS 점수 불러오기**로 값을 확인한다.
7. 문제없으면 **사용**을 켠다.

#### 1EdTech OneRoster (참고)

- OneRoster는 명단 교환 표준이다. 학사 시스템이 OneRoster 서버(제공자)가 되고 LMS가 주기적으로 가져간다.
- D2L(IPSIS)과 Blackboard는 기본으로 지원한다. 대량 명단을 다룰 때는 이 방식이 다음 단계 후보다. 이번 범위에는 넣지 않았다([ADR 0005-django](../porting/decisions/0005-django-lms-connectors.md)).

## 6. 운영

- 즉시 반영: 강좌 공개, 수강 확정, 수강 취소·철회 시 Celery 작업(`lms.sync_section`, `lms.sync_enrollment`, 3회 재시도). 실패는 **동기화 기록**에서 보고 **강좌 연결 > 다시 동기화**로 재시도한다. Flower에서 작업 상태를 본다.
- 야간 대조: `lms.reconcile`(beat, 02:30) = `lms_reconcile`. 플랫폼 명단과 학사 명단을 비교해 빠진 구성원을 추가하고 남은 구성원을 제거한다. 차이는 `reconcile` 기록의 `payload`(`missing`, `extra`)에 남는다. 대조 범위는 끝나지 않은 학기의 공개 강좌.
- 학기 시작 전 전체 밀어넣기: `uv run manage.py lms_sync {platform} --term={학기} --actor=...`(먼저 `--dry-run`).
- 인증 정보 교체: 플랫폼 수정 화면에서 새 값 입력(비워 두면 유지). 데이터 변경 기록에는 값이 남지 않는다(비밀 칼럼). 캐시된 OAuth 토큰은 새 값으로 바로 바뀐다.
- 옵션: 플랫폼 수정 화면의 **옵션**에 한 줄에 `키=값`으로 쓴다(5.1.2, 5.2). 인증 정보와 달리 비밀이 아니므로 다시 보여 준다.
- 플랫폼 비활성화: 이벤트·대조가 멈춘다. 연결과 기록은 남는다.

## 7. 아직 없는 것

- LTI 1.3 실행.
- 통합 로그인(IdP).
- OneRoster 제공자.
- 점수 자동 저장(초안 불러오기까지만).
- 콘텐츠·과제 연동(LMS 고유).
- 강좌 취소 시 플랫폼 강좌 정리.
- Open edX 강좌 팀 역할 제거.
- API 토큰 관리 화면(명령과 API로 관리).
