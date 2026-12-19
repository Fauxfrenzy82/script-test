import unittest
from pathlib import Path


class FoundryDeploymentKeyFormatTests(unittest.TestCase):
    def test_morpho_deployment_script_reads_hex_private_key_as_bytes32(self):
        script = (Path(__file__).resolve().parents[1] / "script" /
                  "DeployKratosMorphoLiquidator.s.sol").read_text()
        self.assertIn('vm.envBytes32("DEPLOYER_PRIVATE_KEY")', script)
        self.assertNotIn('vm.envUint("DEPLOYER_PRIVATE_KEY")', script)


if __name__ == "__main__":
    unittest.main()
