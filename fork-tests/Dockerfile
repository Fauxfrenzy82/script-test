FROM ghcr.io/foundry-rs/foundry:latest

WORKDIR /app
COPY . .

# Python hosts the HTTP health/status/log endpoints required by Render web services.
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

# Vendor forge-std when it is not included as a git submodule.
RUN [ -d lib/forge-std ] || git clone --depth 1 https://github.com/foundry-rs/forge-std lib/forge-std
RUN mkdir -p logs

ENV FOUNDRY_PROFILE=ci
ENV PORT=10000
EXPOSE 10000
CMD ["python3", "runner.py"]
