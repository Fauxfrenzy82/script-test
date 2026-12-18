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


if __name__ == "__main__":
    unittest.main()
