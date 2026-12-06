# Python 공통 호스트

상태: 실험 구현. Python 3.9 이상이며 Native runtime 인증과는 별도다.

`clients/python/xsm_host.py`는 stdio client 위에서 참여 수명, 수신 알림,
실제 native 수락 뒤 보고, 질문 표시와 원 작업 재호출을 처리한다.
`XsmHost.open(runtime=..., profile=..., conversation=..., cwd=...)`로 열고
`call(operation, arguments)`, `update(state)`, `close()`를 사용한다.

기본은 pull-only다. `deliver` callback이 없으면 events를 구독/광고하지 않는다.
Native 수신기를 연결할 때는 async `deliver(packet, options)`를 제공한다.
이는 실제 native 입력 수락을 확인한 뒤 반환해야 한다. 단순 작업 예약은 그
근거가 아니다. False를 반환하거나 일반 예외를 내면 claim을 release하고 자동 전달을
중지한다. 이후 `natural_boundary()`가 원본을 다시 확인한다. ACK는 자동으로
보내지 않는다. options에는 wake, cancelled Event, lease_seconds가 있다.

`XsmHost.open(..., on_available=callback)`은 `deliver` 없이도 events를 구독해, 서버가 알리는
`events/available`을 callback에 넘긴다. 호스트가 유휴 알림을 직접 처리하는 바인딩(MCP 브리지)이 쓴다.
`deliver`가 `xsm_host.QUEUED`를 반환하면 호스트는 `admitted`가 아니라 토큰 없는 `queued`만 보고한다.
주입은 했지만 모델이 받았다는 증거를 읽을 수 없을 때의 정직한 보고다. 이 둘은 Python 헬퍼에만 있다.

MCP 서버와 명령 훅으로만 확장되는 호스트(Devin, agy)를 위해 `clients/python/xsm_mcp_host.py`의 `Bridge`가
MCP 도구 서버, 세션별 `XsmHost`, 훅과 만나는 유닉스 소켓을 한 프로세스에 둔다.
`clients/python/xsm_hook_client.py`는 훅 쪽(표준 라이브러리만, 비콘으로 브리지를 찾는다)이다.
브리지는 호스트 프로세스의 직계 자식이어야 한다. [Devin](devin.md)·[agy](agy.md) 문서에 쓰임이 있다.

`inbox_batch_size=2`처럼 지정하면 자동 수신 한 번에 반환할 메시지·notice 수를
제한한다. 범위는 1–100이며, 생략하면 기존처럼 건수 제한 없이 읽는다.
원문을 인수한 가득 찬 배치는 새 알림 없이 이어 읽는다. Notice만 반환돼 인수가
없는 경우에는 반복하지 않는다. `natural_boundary()`는 설정된 배치 하나를 읽는다.
이 설정은 바이트 예산이나 native queue의 용량 재시도를 대신하지 않는다.

`inbox_max_bytes`는 UTF-8 렌더 본문의 배치 목표다(1–1048576). 첫 항목 자체가
크면 자르지 않고 단독으로 받는다. `batch_limited`와 `next_after`를 이용해
이어 읽으며, notice만 있는 앞 배치도 cursor를 전진시켜 뒤 원문에 도달한다.
예산을 지원하지 않는 서버는 연결 준비 단계에서 거부한다. Native 경계에서
성공한 제한 배치의 나머지도 백그라운드로 넘긴다.

Native callback은 확실한 일시 거부에 `RetryAdmission(message, delay_seconds)`를
사용할 수 있다. 자동 수신 루프는 claim을 먼저 반환하고 기본 0.25초 뒤 새
token으로 다시 인수한다. 지연은 0초 초과 60초 이하다. 종료·연결 실패는 대기를
취소하며, 일반 오류나 권한 거부는 재시도하지 않는다. 이전 알림이 일반 메시지
알림이었더라도 재인수한 것이 FYI뿐이면 wake하지 않는다. Wake metadata가 없으면
임의로 active로 간주하지 않는다. 직접 호출한 `natural_boundary()`의 거부는
호출자에게 전달하면서 백그라운드 재시도를 예약한다. 예약 중 종료하면 초기
지연도 취소되며, 실제 수락 전에는 admitted를 보고하지 않는다.

UI는 async `present(event, cancelled)`를 제공한 경우에만 광고한다. 반환값의
키는 displayed, source_id, action, answer이다. 실제 native callback만 연결한다.
답 저장 뒤 원래 작업을 동일 인자로 재호출해 적용하며, UI 출력이나 전송 성공을
승인으로 취급하지 않는다. 취소는 대기자를 끝내며 이미 보낸 일반 작업을
rollback한다는 뜻이 아니다.

## Native 작업 경계 사이의 질문 보류

`await host.call(operation, arguments, wait_for_decision=False)`는 실제 UI 답을
기다려야 하는 경우 `waiting-for-user`와 decision_id/question_id를 바로 반환한다.
이것은 Python coordinator의 옵션이며 operation arguments나 wire capability가
아니다. Boolean만 허용한다. 기본값 True의 기존 대기/원 작업 재호출은 유지한다.
`present`가 없거나 서버가 UI를 지원하지 않으면 이 옵션으로 권한을 우회할 수 없다.

보류 중에도 기존 `present(event, cancelled)`가 실제 native 질문과 답을 처리한다.
SDK는 질문마다 외부 UI hold 하나를 유지하므로 일반 대기자가 취소됐다는 이유로
그 표시를 없애지 않는다. 답을 받으면 서버에 저장하지만 False 경로의 원 작업은
자동 재실행하지 않는다. 호스트가 같은 작업과 인자를 다시 호출해야 적용한다.
반환된 pending 객체나 모델이 인용한 답은 사용자 승인 증거가 아니다.

`await host.abandon_deferred(question_id)`는 이 호스트의 외부 UI hold를 해제한다.
알 수 없는 ID는 거부하고 이미 해제한 hold는 False를 반환한다. 다른 일반 대기자가
있으면 표시를 유지한다. 대기자가 없으면 표시만 포기하며 거부·철회·업무 취소나
rollback을 만들지 않는다. 이미 저장한 사용자 답도 되돌리지 않는다. 해제 호출의
대기자가 취소돼도 시작한 정리는 마무리하며 `close()`도 관련 작업을 회수한다.

이 API는 native UI 관측을 후속 작업 경계에서 처리하는 binding을 위한 공통 수명
지원이다. Hermes의 후속 opt-in bridge는 별도 binding이며 실제 사용자 UI 검증은
남아 있다. 이 SDK 옵션만으로 native UI 지원 완료를 선언하지 않는다.

`await host.wait_decision(question_id)`는 이 호스트의 실제 UI 응답 저장 영수증을
기다린다. 원 작업을 재호출하거나 효과를 적용하지 않으며, 대기 호출 취소도
공유 UI 결과 Future를 취소하지 않는다. 알 수 없는 질문 ID는 거부한다.
Native 관측 callback이 답 저장을 확인한 뒤 제어를 돌려줄 때 사용한다.

질문 응답을 연결하는 동안 다른 대기자가 취소해도 아직 RPC를 마무리하는
대기자를 잃지 않도록 응답 등록과 취소 판단을 직렬화한다. 일반 작업 자체를
합치지 않으므로 같은 전송을 두 번 요청한 것을 한 번으로 바꾸지 않는다.
마지막 대기자의 취소는 표시를 포기하며 거부나 철회로 기록하지 않는다.
질문 Future도 실제 취소 상태로 끝낸다. CancelledError를 일반 예외처럼 저장해
Python 3.14의 shield가 오류로 보고하던 경로를 수정했다. 서버의 질문은 답이
없는 pending 상태를 유지하며, 같은 질문의 다른 대기자가 있으면 취소하지 않는다.

검사는 실제 protocol subprocess에서 UI 응답/재호출, 동시 대기와 취소,
수락 실패/회복, FYI, 명시적 ACK, peer 종료, snapshot SDK namespace 분리를
포함한다. 실제 native UI와 모델 응답은 각 binding에서 별도로 검증한다.

수신 실패 뒤 `inbox.release`도 실패한 경우, Python과 Node SDK는 원래 native
거부·RetryAdmission·취소 오류를 호출자에게 유지한다. 해제 실패는 별도 진단
callback으로 보고한다. 해제를 성공했다고 기록하거나 ACK를 만들지 않으며,
정본 원문과 기존 claim의 lease/세대 복구 규칙은 유지한다. 이 오류 경로는
실패한 작업을 자동 재실행하지 않는다.

초기화의 claimLeaseSeconds는 유한한 양수 숫자여야 한다. Boolean·숫자 문자열·
NaN/무한대는 허용하지 않는다. Python도 native 수치로 유한하게 표현할 수 없는
큰 정수는 거부한다. 필요한 capability는 배열에 있어야 한다.

Host 초기화가 실패하거나 취소되면 client 정리를 시도한다. 정리 실패는 진단
callback으로 분리하고 원래 실패/취소는 유지한다. 이 동작은 close가 실패했는데도
모든 자원을 회수했다고 보증하는 것이 아니다. 이 경우 실제 프로세스 상태와
정본 참여·lease 복구 규칙으로 확인해야 한다.

## 등록 응답 기한

`XsmHost.open(setup_timeout=10.0)`은 initialize가 끝난 뒤
session.open·operations/list·events.subscribe에 총 10초를 준다. Node의
대응 옵션은 `setupTimeout: 10000`이며 ms 단위다. 유한한 양수만 허용한다
(Node timer 최대 2147483647ms). 각 RPC마다 예산을 새로 주지 않는다.
초과하면 `TransportError`로 실패하고 backend를 닫아 회수하며 수신 pump를
시작하지 않는다. Initialize 자체에는 별도의 기본 10초 기한이 있다.
이 설정은 이후 operation 호출이나 사람이 질문에 응답할 시간을 제한하지 않는다.
