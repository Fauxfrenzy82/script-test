FROM ghcr.io/foundry-rs/foundry:latest

WORKDIR /app
COPY . .

USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv python3-pip \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
RUN pip install --no-cache-dir "psycopg[binary]>=3.2,<4" "boto3>=1.35,<2" "web3>=7,<8" "websocket-client>=1.8,<2"

RUN [ -d lib/forge-std ] || git clone --depth 1 https://github.com/foundry-rs/forge-std lib/forge-std
RUN python3 -m py_compile runner.py wallet_keys.py research_store.py collectors.py market_discovery.py opportunity_engine.py advanced_research.py reward_intelligence.py reward_execution.py contract_deployment.py chain_registry.py gas_intelligence.py capital_intelligence.py storage_archive.py archive_existing.py opportunity_simulation.py permissionless_harvest.py continuous_scanner.py morpho_liquidation.py morpho_execution.py morpho_opportunity_planner.py morpho_event_indexer.py aave_liquidation.py aave_execution.py arbitrage_execution.py private_tx.py wallet_diagnostic.py polygon_rpc.py execution_policy.py security_utils.py strategy_admin.py
RUN python3 -m unittest discover -s tests -v
RUN FOUNDRY_PROFILE=ci forge build
RUN mkdir -p logs

ENV FOUNDRY_PROFILE=ci
ENV PYTHONUNBUFFERED=1
ENV PORT=10000
ENV ACTIVE_CHAIN=polygon
ENV RUN_INTERVAL_SECONDS=21600
EXPOSE 10000
ENTRYPOINT ["python3", "runner.py"]
