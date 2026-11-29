# 0005-django. 내장 LMS 커넥터: Moodle, Open edX, D2L Brightspace, Blackboard Learn, Canvas

- 상태: 채택 (2026-11-29)
- 관련: 원본 [ADR 0018](https://github.com/humble92/ninefruits-laravel/blob/main/porting/decisions/0018-lms-connectors.md)·[0017](https://github.com/humble92/ninefruits-laravel/blob/main/porting/decisions/0017-lms-integration.md), [LMS 연동 가이드 5절](../../docs/lms-integration-guide.md#5-내장-커넥터와-플랫폼별-설정), [관리자 매뉴얼 28장](../../docs/manual/ko/admin/28-lms-integration.md)

## 배경

원본은 실제 커넥터 5종을 추가했다(ADR 0018). 공통 푸시 프로토콜이 없다는 조사 결론, 식별자 규칙, 인증 방식, 점수 환산, 해제 방식은 원본과 같다. 이 문서는 Django 쪽 결정만 적는다.

## 결정

- **내장 등록.** 커넥터는 `ninefruits/lms/connectors/{moodle,openedx,brightspace,blackboard,canvas}.py`에 둔다. `ConnectorRegistry.DRIVERS`에 점 경로로 등록한다. `null`은 그대로 둔다.
  - `LMS_CONNECTORS` 설정과 `register()`는 지금처럼 내장보다 우선한다. 기관이 같은 드라이버 이름에 자기 클래스를 지정해 대체할 수 있다.
  - `LmsDriver`에 `brightspace`, `blackboard`, `canvas`를 추가했다. 선택지 변경은 상태 전용 마이그레이션 `lms/0002`다. 스키마는 바꾸지 않는다(`driver`는 32자 문자열).
- **HTTP는 httpx.** 모든 호출은 `support.client(platform)`로 만든 `httpx.Client`를 거친다.
  - 테스트는 `respx`로 플랫폼 API를 모의한다(`tests/lms/test_connectors.py`). 모듈 변수 `support.transport`로 `MockTransport`를 넣을 수도 있다.
  - 제한 시간은 옵션 `timeout`(기본 30초)이다.
- **토큰 캐시는 Django 캐시**(운영 Redis, 테스트 locmem)다. 키는 `lms:{platform id}:token:{url과 인증 정보의 sha256}`이고, 만료 60초 전까지 쓴다. 401을 받으면 지운다.
- **D2L JWT**:
  - 서명은 PyJWT(RS256, `kid`)로, 키 처리는 `cryptography`로 한다.
  - 공개키는 `GET /lms/{code}/jwks.json`으로 내보낸다(`PlatformJwksView`). 로그인이 필요 없고, IP당 분당 60회로 제한한다(원본 `throttle:60,1`). 응답은 5분 캐시한다.
  - 플랫폼 표에는 RLS가 없다(설정 표). 그래서 `visible_to` 없이 코드와 드라이버로만 찾고, 공개키 외에는 아무것도 내보내지 않는다.
- **관리 화면의 옵션.** 플랫폼 화면에 **옵션** 입력을 추가했다. 형식은 인증 정보와 같은 `키=값` 줄이다. 옵션은 비밀이 아니므로 수정 화면에 다시 보여 준다.
  - 값은 문자열로 저장한다. 예/아니요는 `support.flag`가 `false`, `0`, `no`, `off`를 거짓으로 읽는다.
  - 역할은 평면 키 `role_instructor`, `role_student`로 쓴다. 원본 Filament 폼이 점이 든 키를 하위 경로로 나누기 때문에 맞춘 것이다. 중첩 JSON의 `roles.student`도 읽는다.
- **오류.** `LmsConnectorError`(RuntimeError)를 던진다. 메시지 형식은 원본과 같다(`[driver] step failed: HTTP 404 ...`, `[moodle] Credential [token] is missing.`). 동기화 기록과 **다시 동기화** 화면은 이 메시지를 그대로 보여 준다.

## 결과

- 원본 테스트(`ConnectorsTest.php`)와 같은 시나리오를 `tests/lms/test_connectors.py`에서 검증한다. 실제 인스턴스 검증은 운영 전에 가이드 5.2.6 점검 목록으로 한다.
- 기존 `tests/lms/test_lms.py`에서 "커넥터 없는 드라이버" 시나리오는 "인증 정보·필수 옵션이 없는 실제 드라이버"로 바꿨다. 실패 기록과 연결 "실패" 상태는 그대로다.
