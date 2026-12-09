# AWS 실행 가이드

## 1. AWS 준비

A/B/M의 OS·인스턴스 유형·Python 버전을 통일합니다. 동일 리전 실험은 같은 AZ의 서로 다른 EC2에서 시작합니다. 기본 VPC의 퍼블릭 서브넷, 인터넷 게이트웨이 경로, 공인 IPv4가 필요합니다. 본 실험은 CPU 크레딧 영향이 없는 유형을 우선 검토하고 T 계열이면 크레딧 상태를 별도 기록하세요.

이 문서는 **모든 경로에서 공인 IPv4로 접속**하는 초기 설계 기준입니다. 동일 리전만 사설 IP를 사용하는 식으로 조건을 섞지 않습니다. 사설 IP 조건은 별도 실행으로 명시하세요.

보안 그룹:

| 대상 | 인바운드 |
|---|---|
| A | TCP22: 실험자 및 팀원 공인 IP/32 |
| B | TCP22: 실험자 IP/32, TCP5000: A/M 공인 IP/32 |
| M | TCP22: 실험자 IP/32, TCP5000: A 공인 IP/32 |

아웃바운드는 기본 허용을 유지합니다. A의 UI 8000번은 공개하지 않습니다. 서버 중지/시작 후 공인 IP가 바뀌면 TCP 소스 규칙, M의 대상, A의 입력 주소를 갱신하세요. 실험자 네트워크가 바뀌면 SSH 소스도 갱신합니다.

## 2. 소스 업로드

아래 `B_PUBLIC_IP`, `M_PUBLIC_IP`, `A_PUBLIC_IP`와 키 경로를 실제 값으로 바꾸세요. 키는 원격 서버에 복사하지 않습니다. 예시는 Amazon Linux의 ec2-user 기준입니다.

PC PowerShell에서 프로젝트로 이동합니다.

```powershell
cd "C:\path\rtt-relay-testbed"
ssh -i "C:\path\key.pem" ec2-user@A_PUBLIC_IP "mkdir -p ~/relay-testbed"
scp -i "C:\path\key.pem" *.py requirements.txt README.md ec2-user@A_PUBLIC_IP:~/relay-testbed/
scp -i "C:\path\key.pem" -r static configs docs ec2-user@A_PUBLIC_IP:~/relay-testbed/
```

같은 명령의 주소와 키를 B, M에 맞춰 두 번 더 실행합니다. 키 페어가 다르면 각 서버에 맞는 키를 사용하세요. 모든 서버에 전체 소스를 올려도 실행 역할은 명령으로 구분됩니다.

## 3. 환경과 시계 확인

각 서버의 SSH 터미널에서:

```bash
cd ~/relay-testbed
python3 --version
chronyc sources -v
chronyc tracking
```

Python 3.9 이상이어야 합니다. 세 서버에 동일한 OS 제공 Python 버전을 사용하세요. Python pip 패키지는 필요하지 않습니다.

chrony가 AWS 로컬 시간 소스를 선택하고 Leap status가 Normal인지 확인합니다. 설정만으로 시계가 정확히 일치하지는 않습니다. 세 서버 동기화 실패 시 UI의 필수 옵션을 끄고 본 측정을 강행하지 마세요.

AWS 문서: https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configure-ec2-ntp.html

## 4. B와 M 실행

B 터미널:

```bash
cd ~/relay-testbed
python3 main.py receiver --host 0.0.0.0 --port 5000
```

M 터미널:

```bash
cd ~/relay-testbed
python3 main.py relay --host 0.0.0.0 --port 5000 --target-host B_PUBLIC_IP --target-port 5000
```

각 터미널을 유지합니다. 장시간 작업 시 tmux 등 세션 유지 도구를 이용할 수 있지만 이 프로젝트가 자동 설치하지는 않습니다. 기존 프로세스가 있으면 중복 실행하지 마세요. B·M은 브라우저 페이지를 제공하지 않습니다.

## 5. A 운영 화면과 SSH 터널

PC PowerShell에서 A에 접속할 때 포트 전달 옵션을 넣습니다.

```powershell
ssh -i "C:\path\key.pem" -L 8000:127.0.0.1:8000 ec2-user@A_PUBLIC_IP
```

접속된 A 터미널에서:

```bash
cd ~/relay-testbed
python3 main.py ui --host 127.0.0.1 --port 8000
```

PC 브라우저에서 **http://127.0.0.1:8000/**에 접속하면 자동 연결됩니다. 주소는 내 PC처럼 보이지만 SSH 터널을 통해 A 화면에 접속한 것입니다. 터미널을 닫으면 터널도 끊깁니다.

PC의 8000번을 다른 프로그램이 사용 중이면 SSH의 왼쪽 포트만 변경합니다.

```powershell
ssh -i "C:\path\key.pem" -L 18000:127.0.0.1:8000 ec2-user@A_PUBLIC_IP
```

이 경우 브라우저는 http://127.0.0.1:18000/ 입니다. A 실행 포트는 여전히 8000입니다.

## 6. 팀원 사용

팀원의 SSH 공개 키를 허용한 계정에 등록하고, SSH 소스에 팀원 IP를 추가합니다. IAM 콘솔 암호는 SSH 키를 대체하지 않습니다. A가 이미 실행 중이면 팀원은 다음처럼 **터널만** 열고 웹 화면에 접속합니다.

```powershell
ssh -N -i "C:\path\teammate-key.pem" -L 8000:127.0.0.1:8000 ec2-user@A_PUBLIC_IP
```

동일 A UI에서 한 번에 한 실행만 허용합니다. 실행자는 사전에 조율하세요. 동료가 다른 로컬 A 프로그램이나 CLI를 동시에 돌리지 않도록 합니다.

## 7. 실험 및 회수

UI에서 B/M 공인 IP, 각 포트 5000을 입력하고 예비 측정을 합니다. B/M 로그가 다른 버전이면 모두 동일 코드로 재배포하세요. 결과 ZIP은 A가 받은 원자료와 환경 기록입니다. B/M의 자체 수신 CSV는 각 서버의 `~/relay-testbed/results/<run-id>/`에 있습니다.

서버별 기록을 별도 회수할 때:

```powershell
scp -i "C:\path\key.pem" -r ec2-user@B_PUBLIC_IP:~/relay-testbed/results/RUN_ID .\results-from-b
```

UI 중지 또는 완료를 확인한 뒤 서버 프로그램을 Ctrl+C로 종료합니다. 비용 절약을 위해 사용하지 않는 EC2를 중지하고 EBS 등 잔존 자원 비용도 확인하세요. 실행 전후 서버 IP·동기화 상태를 다시 확인합니다.

## 문제 해결

- SSH timeout: 현재 실험자 IP, 서버 공인 IP, 보안 그룹, 퍼블릭 서브넷 경로 확인.
- TCP5000 timeout: B/M 프로그램 실행 여부, A/M 공인 IP 허용, M 대상 B 주소 확인.
- Connection refused: 주소/포트의 수신 프로그램이 실행 중인지 확인.
- Server busy: 기존 연결 종료를 기다리거나 이전 실험을 정상 중지. 포트를 바꿔 동시에 실험하지 마세요.
- 동기화 확인 실패: 결과 폴더 environment JSON의 local/remote_start에서 chrony 상태 확인.
- UI 연결 실패: SSH -L 터널 유지, 로컬 포트 충돌 확인.
- AWS에서 UI를 직접 공인 HTTP로 열지 않습니다. 데이터는 SSH 암호화 터널로 전달합니다.
