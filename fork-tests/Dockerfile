FROM ghcr.io/foundry-rs/foundry:latest

WORKDIR /app
COPY . .

# The upstream Foundry image runs as an unprivileged user; switch to root only
# for installing the small Python HTTP runtime used by Render's web-service port.
USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

# Vendor forge-std when it is not included as a git submodule.
RUN [ -d lib/forge-std ] || git clone --depth 1 https://github.com/foundry-rs/forge-std lib/forge-std
RUN mkdir -p logs

ENV FOUNDRY_PROFILE=ci
ENV PORT=10000
EXPOSE 10000
ENTRYPOINT ["python3", "runner.py"]
