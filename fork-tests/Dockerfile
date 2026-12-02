# Used by Render (cron job) to run the same forge fork tests on a schedule.
FROM ghcr.io/foundry-rs/foundry:latest

WORKDIR /app
COPY . .

# vendor forge-std if the repo doesn't have it as a submodule
RUN [ -d lib/forge-std ] || git clone --depth 1 https://github.com/foundry-rs/forge-std lib/forge-std
RUN mkdir -p logs

ENV FOUNDRY_PROFILE=ci
ENTRYPOINT ["/bin/sh", "-c"]
CMD ["forge test --match-path 'test/LiquityLiquidate.t.sol' -vvvv; if [ -n \"$BEEFY_STRATEGY\" ]; then forge test --match-path 'test/BeefyHarvest.t.sol' -vvvv; fi"]
