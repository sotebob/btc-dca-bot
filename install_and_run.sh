#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$PROJECT_DIR/.env"
CREDS_FILE="$PROJECT_DIR/bootstrap_credentials.txt"

echo "[1/5] 시스템 패키지 준비"
sudo apt update -y
sudo apt install -y curl ca-certificates openssl

echo "[2/5] Docker/Compose 확인"
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker 설치 중..."
  curl -fsSL https://get.docker.com | sudo sh
fi

if ! sudo docker compose version >/dev/null 2>&1; then
  echo "docker compose plugin 설치 중..."
  sudo apt install -y docker-compose-plugin
fi

echo "[3/5] 환경변수 파일 확인"
if [[ ! -f "$ENV_FILE" ]]; then
  SECRET_KEY="$(openssl rand -hex 32)"
  LOGIN_PASSWORD="$(openssl rand -hex 12)"  # 파이프를 쓰지 않는다 (tr | head 는 pipefail 에서 SIGPIPE 로 죽는다)

  cat >"$ENV_FILE" <<EOF
FLASK_SECRET_KEY=$SECRET_KEY
LOGIN_PASSWORD=$LOGIN_PASSWORD
EOF

  cat >"$CREDS_FILE" <<EOF
초기 로그인 정보
- URL: http://127.0.0.1:5000  (다른 기기에서는 SSH 터널: ssh -L 5000:127.0.0.1:5000 <서버>)
- ID: (입력 없음)
- PASSWORD: $LOGIN_PASSWORD

보안 권장:
1) 첫 로그인 후 /setup에서 비밀번호 변경
2) 이 파일 삭제
EOF

  chmod 600 "$ENV_FILE" "$CREDS_FILE"
  echo "자동 생성 완료: .env / bootstrap_credentials.txt"
else
  echo ".env 이미 존재 -> 기존 값 사용"
fi

echo "[4/5] 컨테이너 빌드/실행"
cd "$PROJECT_DIR"
sudo mkdir -p data logs && sudo chmod 700 data logs  # 예전 설치는 도커가 root 로 만들어 두었을 수 있다
sudo docker compose up -d --build

echo "[5/5] 상태 확인"
sudo docker compose ps

echo
echo "완료."
echo "- 접속: http://127.0.0.1:5000 (이 컴퓨터에서만 열린다 · 다른 기기에서는 ssh -L 5000:127.0.0.1:5000 <서버>)"
if [[ -f "$CREDS_FILE" ]]; then
  echo "- 초기 비밀번호 파일: $CREDS_FILE"
fi
