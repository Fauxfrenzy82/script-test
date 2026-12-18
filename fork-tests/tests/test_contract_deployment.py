import os
import unittest
from unittest.mock import patch

import contract_deployment as deployment


class ContractDeploymentGuardTests(unittest.TestCase):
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
        from web3 import Web3
        w3=Web3()
        private_key="0x"+"0"*63+"1"
        account=w3.eth.account.from_key(private_key)
        with patch.dict(os.environ, {"POLYGON_EXECUTION_PRIVATE_KEY":private_key}, clear=True):
            derived=deployment._account_from_key(w3,os.environ["POLYGON_EXECUTION_PRIVATE_KEY"]).address
            self.assertEqual(derived, account.address)
            self.assertNotIn("EXECUTOR_OWNER", os.environ)


if __name__ == "__main__":
    unittest.main()
