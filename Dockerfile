FROM python:3.12-slim

# 시스템 빌드 도구 설치 (cryptography 설치 시 필수)
# 기존 RUN 명령어를 아래 내용으로 대체하세요
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libssl-dev \
    libffi-dev \
    ca-certificates \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/*

#로그 출력 최적화
ENV PYTHONUNBUFFERED=1
# 컨테이너 안에서는 모든 주소에 붙고, 밖으로는 docker-compose 가 127.0.0.1 에만 연다
ENV APP_HOST=0.0.0.0

WORKDIR /app

# pip 업그레이드 및 패키지 설치
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/data /app/logs && chmod 700 /app/data

EXPOSE 5000
CMD ["python", "app.py"]
