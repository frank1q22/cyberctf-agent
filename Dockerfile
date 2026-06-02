FROM ghcr.io/astral-sh/uv:python3.13-trixie

COPY ./frank1q22/pyproject.toml /frank1q22/pyproject.toml
COPY ./frank1q22/uv.lock /frank1q22/uv.lock
WORKDIR /frank1q22
RUN uv sync --no-install-project -i https://mirrors.aliyun.com/pypi/simple/

COPY ./frank1q22 /frank1q22
RUN uv sync -i https://mirrors.aliyun.com/pypi/simple/

ENV TZ=Asia/Shanghai
