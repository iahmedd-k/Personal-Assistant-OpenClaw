FROM node:22-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Karachi

RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3 python3-pip python3-venv tzdata ca-certificates \
    && ln -snf /usr/share/zoneinfo/${TZ} /etc/localtime \
    && echo "${TZ}" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY package.json ./
RUN npm install --omit=dev --no-audit --no-fund

COPY requirements.txt ./
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY main.py run.py ./

RUN mkdir -p /app/data \
    && chown -R node:node /app /opt/venv

ENV PATH=/opt/venv/bin:$PATH

USER node
EXPOSE 8080

CMD ["sh", "-c", "umask 0007 && exec python run.py"]
