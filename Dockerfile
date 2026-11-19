FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    iproute2 \
    ethtool \
    iperf3 \
    iputils-ping \
    procps \
    haproxy \
    tcpdump \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    fastapi==0.115.6 \
    uvicorn==0.34.0 \
    aiohttp==3.11.11 \
    numpy==2.2.2

WORKDIR /app
