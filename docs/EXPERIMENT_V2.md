# 고정 Relay 기준 비교 실험 v2

## 로컬 기능 확인

프로젝트에서 `python local_demo.py`를 실행하고 `http://127.0.0.1:8000/v2`에 접속합니다.
새 기준 / A0, B=127.0.0.1:5000, M=127.0.0.1:5001을 사용합니다.
‘짧은 예비 측정값’을 누르고, **로컬에서만** 시계 동기화 필수를 끕니다.
부하 적용/해제 확인을 체크하고 실행합니다. 완료 후 결과 보기를 누릅니다.
Windows에서는 편도 표본이 제외될 수 있으며 왕복 시간으로 기능을 확인합니다.
실험 종류를 조건 비교로 바꾸고 방금 기준을 선택하면 Direct만 추가 측정합니다.
지역이나 부하 라벨을 변경하는 것만으로 실제 환경이 바뀌지는 않습니다.

## 저장과 이전 버전

기존 `/` 화면과 `results/` 파일은 유지합니다. 새 화면은 `/v2`입니다.
컨트롤러 기록은 `results-v2/<job UUID>/`에 생성합니다. 각 job의 `data/`에는
실제 송신 서버의 원자료·환경 기록·manifest가 복사됩니다.
`job.json`은 실행 설정/송신 서버/원격 run ID, `comparison.json`은 새 분석입니다.
조건 ZIP에는 기준 데이터도 `baseline/`에 함께 포함됩니다.
원격 결과 수집 실패 시 원격 서버의 원자료는 지우지 않습니다.
기존 4개 실험에는 새 프로그램을 소급 적용하거나 덮어쓰지 않습니다.
기존 `analysis.json`의 Direct p99 분석과 v2의 Relay 기준 분석은 서로 다릅니다.

## AWS 역할과 배포

모든 A0/A1/A2/B/M에 **같은 버전의 전체 Python 파일**을 배포합니다.
`static/`, `configs/`, `docs/`도 함께 업로드합니다. 키 파일은 프로그램 배포물에 넣지 않습니다.
Python 3.9 이상, 표준 라이브러리만 사용합니다.

| 노드 | 배치 | 서비스 실행 명령 (작업 폴더 ~/relay-testbed) |
|---|---|---|
| A0 | 필라델피아 | `python3 main.py ui --workers configs/workers.json` |
| A1 | 버지니아 | `python3 main.py ui` |
| A2 | 보스턴 | `python3 main.py ui` |
| B | 필라델피아 | `python3 main.py receiver --port 5000` |
| M | 필라델피아 | `python3 main.py relay --port 5000 --target-host B_IP --target-port 5000` |

M의 B 주소는 UI의 B 주소와 문자 그대로 동일하게 지정합니다. IP와 DNS 혼용을 피합니다.
기존 systemd 방식대로 각각 서비스로 등록합니다. 컨트롤러·송신 서비스는 root로 실행하지 않습니다.

## A0에서 원격 송신 제어

컨트롤러 URL은 외부 공개하지 않습니다. **A0의 Linux 터미널에서** 아래 터널을 유지합니다.
A0에 전용 제어 SSH 키를 생성하고 공개키만 A1/A2의 ec2-user authorized_keys에 등록하세요.
기존 PC 개인키를 복사할 필요는 없습니다. 먼저 일반 SSH 접속으로 호스트 지문을 확인합니다.
A1/A2 SSH 보안 그룹은 A0의 접속 출발 IP를 허용합니다.

```bash
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -i ~/.ssh/relay-control -L 127.0.0.1:18001:127.0.0.1:8000 ec2-user@A1_IP
```

다른 터미널/서비스에서는 A2용으로 실행합니다.

```bash
ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -i ~/.ssh/relay-control -L 127.0.0.1:18002:127.0.0.1:8000 ec2-user@A2_IP
```

지속 운용 시 두 명령도 User=ec2-user, Restart=always, After=network-online.target인
systemd 서비스로 등록합니다. `configs/workers.example.json`을 `configs/workers.json`으로 복사합니다.
이 파일은 고정된 localhost 주소만 등록하며 UI에서 임의 원격 명령을 실행하지 않습니다.
PC→A0 터널은 이전처럼 `-L 18000:127.0.0.1:8000`으로 열고
`http://127.0.0.1:18000/v2`에 접속합니다.
PC가 꺼져도 A0의 서비스와 A0→A1/A2 터널이 살아 있으면 측정·수집은 계속됩니다.
컨트롤러 재시작 시 이미 기록한 원격 run ID를 감시하며 중복 측정하지 않습니다.
송신 프로세스 자체가 중단되면 해당 실험은 자동 재측정하지 않습니다.

## 본 측정 순서

1. 모든 인위적 요인을 해제한 상태에서 A0 기준 Direct+Relay를 측정합니다.
2. 기본값: 메시지 1024 bytes, 블록당 1000건, 10회차, 기준 5회차,
   준비 50건/블록, 응답 후 100ms, 블록 대기 2초, timeout 10초, TCP_NODELAY 켬.
3. 이후 조건 비교를 선택하고 **같은 기준 ID**를 선택합니다. 설정 불일치는 서버가 거부합니다.
4. 지역 조건은 A1/A2를 실제 송신 서버로 선택합니다. B/M은 고정합니다.
5. CPU·손실·혼잡은 A0 Direct만 측정합니다. 한 번에 한 요인만 바꾸고, 끝나면 해제합니다.
6. 조건별 실행 시각과 순서를 기록하고 독립 실행을 다른 시각에 반복합니다.
   조건들 자체를 자동 무작위 교차 실행하지 않으므로 시간대 효과를 별도로 고려해야 합니다.

지역 효과에는 경로·인프라·큐잉 등이 포함되며 순수 물리적 거리 효과로 해석하지 않습니다.
부하/손실 등의 선택은 기록용입니다. 아래 도구로 실제 설정하고 확인 후 체크합니다.

## CPU 부하 (B)

기존 `load.py`를 사용합니다. 목표 duty와 실제 CPU 사용률은 다릅니다.

```bash
python3 load.py --percent 70 --workers 4 --seconds 3600
```

별도 B 터미널/서비스에서 유지하고 약 1분 후 측정합니다. 종료는 Ctrl+C입니다.
`environment-*.json`의 B CPU 샘플을 확인합니다. 30/50/70% 등은 별도 실행으로 기록합니다.

## 패킷 손실과 혼잡 (Linux B)

`network_condition.py`는 B의 수신 방향에 IFB+netem을 적용합니다.
SSH(22)나 NTP(UDP)는 필터에 포함되지 않습니다. 기존 ingress/clsact나 rlyifb0가 있으면 중단합니다.
필수: Linux iproute2(tc, ip), ifb·netem·flower·mirred 커널 지원, sudo.
Amazon Linux 이미지에 따라 패키지/커널 모듈 추가가 필요할 수 있습니다.
인터페이스는 `ip route`로, SOURCE_IP는 B에서 보이는 A0의 소스 주소로 확인합니다.
퍼블릭 목적지라도 동일 VPC 등의 구성에 따라 관측 소스 주소를 확인해야 합니다.

손실 0.1% 예시 (B에서 실행):

```bash
sudo python3 network_condition.py --interface ens5 --source A0_SOURCE_IP --loss 0.1 --seconds 3600 --log network-condition-loss01.json
```

실행 중 다른 창에서 Direct를 측정하고 완료 후 Ctrl+C로 해제합니다.
독립 확률 패킷 손실 모델이며, 0.1%가 메시지 실패율 0.1%라는 뜻은 아닙니다.
`--loss 0`의 동일 필터/IFB 무손실 대조도 측정하여 장치 도입 효과를 확인하세요.

혼잡은 속도 제한만으로 주장하지 않습니다. 같은 병목 큐를 사용하는 경쟁 트래픽을 추가합니다.
B 보안 그룹의 TCP 5002는 A0 출발 주소에만 허용합니다.

```bash
# B, 별도 터미널
python3 traffic.py sink
# B, 별도 터미널: 측정 5000과 경쟁 5002가 같은 IFB 큐를 공유
sudo python3 network_condition.py --interface ens5 --source A0_SOURCE_IP --rate-mbit 1 --competition --queue-packets 100 --seconds 3600 --log network-condition-queue.json
# A0, 별도 터미널
python3 traffic.py send --host B_IP --seconds 3600 --max-mib 512
```

먼저 속도 제한만 적용한 대조 실행, 다음으로 같은 속도 제한+경쟁 트래픽 실행을 비교합니다.
실제 송수신 바이트, tc backlog/drop, B CPU, TCP 재전송을 확인해야 혼잡 적용을 판단할 수 있습니다.
경쟁 트래픽은 설정 시간 또는 바이트 한도에 도달하면 끝납니다. 본 측정보다 일찍 끝나지 않았는지 확인하세요.
기본 1Mbit/s·100패킷은 기능 검증 출발값이며 실제 환경 대표값으로 주장하지 않습니다.
netem rate는 커널 타이머·오프로딩에 영향을 받습니다. 참고: https://man7.org/linux/man-pages/man8/tc-netem.8.html

도구는 정상 종료/Ctrl+C/SIGTERM에서 자기 ingress/IFB를 해제합니다. SIGKILL/비정상 종료 시
잔존할 수 있으므로 `tc -s qdisc show`, `ip link show rlyifb0`를 확인합니다.
도구 실행 중 다른 프로세스로 ingress 설정을 수정하지 마세요.
잔존 설정이 이 도구의 것임을 확인한 후에만 B에서 `sudo tc qdisc del dev ens5 ingress`,
`sudo ip link del rlyifb0`로 해제합니다. 조건 로그는 결과 ZIP과 함께 별도 보관합니다.
모든 조건은 예비 실험으로 실제 적용·해제와 카운터 변화를 검증한 뒤 본 측정합니다.

## 시계와 실패 처리

chrony tracking/sources 원문과 CPU·/proc/net 통계·tc 통계를 환경 JSON에 기록합니다.
시계 추정치 = |System time| + |Root delay|/2 + |Root dispersion|, 단위 ms.
A와 B의 연결 구간 내 최대 추정치 합계를 `clock_uncertainty_ms`로 기록합니다.
AWS 모드에서 추정치가 없거나 설정 한도(초기 1ms)를 넘으면 해당 연결의 편도 값은 제외합니다.
이 한도는 판별 임계값과 별개이며 1ms가 서브밀리초 효과 검출에 충분하다는 뜻이 아닙니다.
예비 실험에서 오차 추정 규모와 관찰한 지연 차이를 비교하고 본 측정 전에 한도를 고정하세요.
RTT에는 종단 간 시계 오프셋이 직접 들어가지 않지만 다른 의미의 측정값입니다.

통신 실패 후 같은 표본을 대체하지 않습니다. 실패 행을 기록하고 새 연결에서 다음 sequence로 진행합니다.
서버의 이전 세션이 종료될 시간을 기다리며, 연결 설정·복구 대기는 측정값 밖입니다.
재연결 session 번호와 오류를 보존합니다. 실패한 연결의 최종 환경 보고가 없으면 그 연결의
편도 성공 표본도 보수적으로 제외합니다. 역할·버전·동기화 오류는 계속 실행하지 않습니다.
재연결 상한을 넘으면 부분 결과를 남기고 실패 처리합니다. 실패율과 제외율을 반드시 함께 보고하세요.

## 분석

판정은 지연 > T이면 Relay입니다. 기준 Relay의 기준 회차에서 목표 탐지율 99%, 98%를
만족하는 가장 큰 부동소수점 T를 선택합니다. 동률이 있으면 경계값 바로 아래를 사용합니다.
Direct p99/p98가 아닙니다. 기준 데이터·코드 해시와 기준 ID를 보존합니다.
기준 Relay의 평가 회차로 실제 탐지율/FAR, 각 Direct의 평가 회차로 FRR을 계산합니다.
모든 평균·중앙값·ECDF·회차 표도 평가 회차만 사용합니다. 기존 전체 회차 통계와 혼동하지 마세요.
표본 부족·오차·환경 변화를 고려해야 하며 평가 데이터에서 목표 탐지율을 보장하지 않습니다.
FRR은 고정된 단방향 임계값 규칙의 성능입니다. 분포 전체 중첩이나 모든 시간 기반 방법의 한계와 같지 않습니다.


## 상대 시계 점검 (2026-10-11)

v2의 ‘블록 전후 상대 시계 점검’은 기본 활성화됩니다. 실제 송신 worker(A0/A1/A2)가
B의 기존 수신 포트로 별도 TCP 연결하여 블록 전후 각각 20번 시각 네 개를 교환합니다.
Relay 블록에서도 점검 경로는 M을 통하지 않는 A→B입니다. 측정 표본/통계에는 포함되지
않지만 예열 및 환경에 영향을 줄 수 있으므로 비교 실행에서 점검 설정을 동일하게 유지하세요.
점검은 시계를 변경하지 않습니다.

시각은 A 송신 직전 t1, B 수신 완료 t2, B 응답 직전 t3, A 응답 수신 완료 t4입니다.
B−A 오프셋의 조건부 구간은 [t3−t4, t2−t1]입니다. 구간의 중간값은 대칭을 가정하지
않으면 정확한 오프셋으로 해석할 수 없습니다. 각 교환 동안 시계 차이가 안정적이고
타임스탬프가 이벤트를 올바르게 둘러싼다는 가정이 필요합니다. 사용자 공간 타임스탬프와
주파수 보정에 따른 오차가 남습니다. wall/monotonic 차이 0.1ms 초과 및 불가능한 구간은
표시상 무효로 처리하지만, 그 이하라고 정확도를 보증하지 않습니다.

원시 기록은 clock-check-{회차}-{조건}-{before|after}.json에 저장되고 ZIP에 포함됩니다.
comparison.json에는 요약이 포함됩니다. UI는 각 묶음에서 가장 좁은 한 교환을 보여줍니다.
서로 다른 시점의 구간 교집합이나 블록 전체에 대한 보간/오차 보증은 계산하지 않습니다.
네트워크 손실이나 B busy 등 점검 실패는 명시적으로 저장하되 본 측정을 자동 중단하지
않습니다. 취소는 현재 송수신의 최대 3초 대기 후 처리됩니다.

기존 chrony 기반 one_way_valid 판정은 유지하며, 상대 시계 점검을 근거로 편도 표본을
자동 유효화/보정하지 않습니다. FRR 민감도 분석은 별도 분석 단계이며 이번 기능에 포함되지
않습니다. 기존 결과는 변경되지 않습니다. 모든 서버에 동일한 Python 소스를 배포하고
relay-testbed 서비스를 재시작해야 하며, 새 코드로 새 기준 실험을 생성하세요.


## 미보정 편도 분석 모드

v2 화면의 기본 선택은 `uncorrected`입니다. API/기존 화면의 기본은 호환성을 위해
`quality_filtered`로 유지합니다. 기준과 조건 실행의 모드는 같아야 합니다.
`one_way_uncorrected_ms`는 warmup이 아닌 status=ok의 유한 one_way_ms 전체를 사용합니다.
음수, chrony 품질 미통과, 시계 변동 의심 표본도 삭제하지 않습니다. 이는 정확한 실제 지연으로
검증된 값이 아니라 잔여 시계 차이를 포함한 관측값입니다. 원시 CSV의 one_way_valid와
clock_span_error_ms, clock_uncertainty_ms는 변경하지 않습니다. 전송/응답 검증 실패와
빈 값·NaN·무한대는 제외됩니다. 기존 `one_way_ms`는 계속 품질 필터 분석입니다.
두 분석과 RTT가 별도 이름으로 analysis.json, comparison.json/CSV 및 UI에 저장됩니다.
음수 임계값과 음수 ECDF 축을 지원합니다. 원시 타임스탬프 보정은 수행하지 않습니다.
기존 결과는 다시 쓰지 않습니다. 새 코드로 새 기준을 생성해야 합니다.

본 실험은 사용자에게 조건을 브리핑한 뒤 승인받아 시작합니다. 배포와 로컬 기능 테스트는
실험 실행 승인을 대신하지 않습니다.
