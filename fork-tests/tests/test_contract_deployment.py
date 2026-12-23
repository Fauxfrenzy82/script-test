import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from web3 import Web3

import contract_deployment as deployment


class FakeEth:
    chain_id = 137
    gas_price = 50_000_000_000
    account = Web3().eth.account

    @staticmethod
    def get_balance(_address):
        return 10**18


class FakePolygonWeb3:
    eth = FakeEth()


class ContractDeploymentGuardTests(unittest.TestCase):
    def test_extract_deployment_reads_fresh_foundry_broadcast_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder=root/"broadcast"/"DeployKratosMorphoLiquidator.s.sol"/"137"
            folder.mkdir(parents=True)
            address="0x"+"11"*20
            tx_hash="0x"+"22"*32
            (folder/"run-latest.json").write_text(json.dumps({
                "transactions":[{"transactionType":"CREATE",
                    "contractName":"KratosMorphoLiquidator",
                    "contractAddress":address,"hash":tx_hash}]
            }))
            with patch.object(deployment,"ROOT",root):
                actual_address,actual_hash=deployment._extract_deployment("morpho","",time.time()-1)
        self.assertEqual(actual_address,Web3.to_checksum_address(address))
        self.assertEqual(actual_hash,tx_hash)

    def test_only_known_targets_are_accepted(self):
        with self.assertRaises(deployment.DeploymentError):
            deployment.readiness("arbitrary")

    def test_feature_flag_defaults_off(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(deployment._enabled())

    def test_live_deploy_requires_exact_confirmation(self):
        with self.assertRaisesRegex(deployment.DeploymentError, "confirmation phrase"):
            deployment.deploy(None, "morpho", "yes")

    def test_unknown_target_cannot_be_deployed(self):
        with self.assertRaisesRegex(deployment.DeploymentError, "Unsupported"):
            deployment.deploy(None, "arbitrary", "DEPLOY_POLYGON_MAINNET")

    def test_owner_is_derived_from_deployer_key_without_owner_env(self):
        w3 = Web3()
        private_key = "0x" + "0" * 63 + "1"
        account = w3.eth.account.from_key(private_key)
        with patch.dict(os.environ, {"POLYGON_EXECUTION_PRIVATE_KEY": private_key}, clear=True):
            derived = deployment._account_from_key(w3, os.environ["POLYGON_EXECUTION_PRIVATE_KEY"]).address
            self.assertEqual(derived, account.address)
            self.assertNotIn("EXECUTOR_OWNER", os.environ)

    def test_readiness_uses_derived_address_as_owner(self):
        private_key = "0x" + "0" * 63 + "1"
        expected = FakeEth.account.from_key(private_key).address
        with patch.dict(os.environ, {
            "POLYGON_EXECUTION_PRIVATE_KEY": private_key,
            "KRATOS_CONTRACT_DEPLOYMENTS_ENABLED": "true",
            "MORPHO_MAX_GAS_PRICE_WEI": "100000000000",
        }, clear=True), patch.object(deployment, "_web3", return_value=FakePolygonWeb3()), \
            patch.object(deployment, "_estimate_deployment", return_value=(100000,120000,6_000_000_000_000_000)):
            status = deployment.readiness("morpho")
        self.assertTrue(status["ok"])
        self.assertEqual(status["deployer_address"], expected)
        self.assertEqual(status["executor_owner_address"], expected)
        self.assertTrue(status["executor_owner_valid"])
        self.assertNotIn("EXECUTOR_OWNER", os.environ)


    def test_deployment_readiness_enforces_hard_300_gwei_ceiling(self):
        private_key = "0x" + "0" * 63 + "1"
        with patch.dict(os.environ, {
            "POLYGON_EXECUTION_PRIVATE_KEY": private_key,
            "KRATOS_CONTRACT_DEPLOYMENTS_ENABLED": "true",
            "MORPHO_MAX_GAS_PRICE_WEI": "5000000000000",
        }, clear=True), patch.object(deployment, "_web3", return_value=FakePolygonWeb3()), patch.object(
            deployment, "_estimate_deployment", return_value=(100000,120000,6_000_000_000_000_000)
        ), patch.object(FakeEth, "gas_price", 5_000_000_000_000):
            status = deployment.readiness("morpho")
        self.assertFalse(status["ok"])
        self.assertEqual(status["deployment_gas_price_wei"], str(5_000_000_000_000))
        self.assertEqual(status["deployment_gas_price_cap_wei"], "300000000000")
        self.assertIn("Polygon gas price is within deployment cap", status["missing"])

    def test_deployment_artifact_must_be_prebuilt(self):
        self.assertEqual(deployment.TARGETS["morpho"]["artifact"],
                         "out/KratosMorphoLiquidator.sol/KratosMorphoLiquidator.json")

    def test_invalid_private_key_is_blocked_without_leaking_it(self):
        secret = "not-a-valid-private-key"
        with patch.dict(os.environ, {
            "POLYGON_EXECUTION_PRIVATE_KEY": secret,
            "KRATOS_CONTRACT_DEPLOYMENTS_ENABLED": "true",
        }, clear=True), patch.object(deployment, "_web3", return_value=FakePolygonWeb3()):
            status = deployment.readiness("aave")
        self.assertFalse(status["ok"])
        self.assertFalse(status["deployer_key_valid"])
        self.assertIn("valid Polygon private key", status["missing"][0])
        self.assertNotIn(secret, str(status))


if __name__ == "__main__":
    unittest.main()
