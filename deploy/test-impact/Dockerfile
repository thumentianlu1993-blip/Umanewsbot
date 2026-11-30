FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
# Ubuntu 最小镜像尚无 CA 包；系统 CA 仅以 BuildKit 临时挂载用于首次安装。
# 官方源、Ubuntu 签名 keyring、安装集合不变；安装后使用镜像自己的 ca-certificates。
RUN --mount=type=secret,id=ci_system_ca,required=true \
    sed -i -e 's|http://archive.ubuntu.com/ubuntu|https://archive.ubuntu.com/ubuntu|g' \
           -e 's|http://security.ubuntu.com/ubuntu|https://security.ubuntu.com/ubuntu|g' \
           -e 's|http://ports.ubuntu.com/ubuntu-ports|https://ports.ubuntu.com/ubuntu-ports|g' /etc/apt/sources.list.d/ubuntu.sources && \
    apt-get -o Acquire::https::CAInfo=/run/secrets/ci_system_ca -o Acquire::https::Verify-Peer=true -o Acquire::https::Verify-Host=true update && \
    apt-get -o Acquire::https::CAInfo=/run/secrets/ci_system_ca -o Acquire::https::Verify-Peer=true -o Acquire::https::Verify-Host=true install -y --no-install-recommends python3 python3.12 python3.12-venv postgresql-16 postgresql-client-16 curl ca-certificates git ruby docker.io docker-compose-v2 && \
    rm -rf /var/lib/apt/lists/*
RUN python3.12 -m venv /venv
COPY requirements.txt /tmp/requirements.txt
RUN /venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt
RUN useradd --uid 10001 --create-home tester
ENV PATH=/venv/bin:/usr/lib/postgresql/16/bin:/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["/bin/bash", "/source/deploy/test-impact/entrypoint.sh"]
