FROM ghcr.io/foundry-rs/foundry:latest

WORKDIR /app
COPY . .

USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip \
    && pip3 install --break-system-packages --no-cache-dir "psycopg[binary]>=3.2,<4" \
    && rm -rf /var/lib/apt/lists/*

RUN [ -d lib/forge-std ] || git clone --depth 1 https://github.com/foundry-rs/forge-std lib/forge-std
RUN python3 -m unittest discover -s tests -v
RUN forge build
RUN mkdir -p logs

ENV FOUNDRY_PROFILE=ci
ENV PYTHONUNBUFFERED=1
ENV PORT=10000
ENV RUN_INTERVAL_SECONDS=21600
EXPOSE 10000
ENTRYPOINT ["python3", "runner.py"]
