import unittest
from unittest.mock import MagicMock, patch

from polygon_rpc import live_polygon_fee_data


class PolygonLiveGasTests(unittest.TestCase):
    @patch("polygon_rpc.requests.get")
    def test_prefers_live_polygon_gas_station_fee_quote(self, get):
        response = MagicMock()
        response.json.return_value = {
            "standard": {"maxFee": 42.5, "maxPriorityFee": 30},
            "blockNumber": 123456,
        }
        get.return_value = response
        w3 = MagicMock()

        fee = live_polygon_fee_data(w3)

        self.assertEqual(fee["source"], "polygon_gas_station_v2")
        self.assertEqual(fee["gas_price_wei"], 42_500_000_000)
        self.assertEqual(fee["max_priority_fee_per_gas"], 30_000_000_000)
        self.assertEqual(fee["tx_params"]["type"], 2)
        w3.eth.fee_history.assert_not_called()

    @patch("polygon_rpc.requests.get", side_effect=TimeoutError("offline"))
    def test_falls_back_to_live_rpc_fee_history(self, _get):
        w3 = MagicMock()
        w3.eth.fee_history.return_value = {
            "baseFeePerGas": [100, 120],
            "reward": [[20], [30]],
        }
        w3.eth.block_number = 987
        fee = live_polygon_fee_data(w3)

        self.assertEqual(fee["source"], "polygon_rpc_eth_feeHistory")
        self.assertEqual(fee["gas_price_wei"], 265)
        self.assertEqual(fee["tx_params"]["maxFeePerGas"], 265)

    @patch("polygon_rpc.requests.get", side_effect=TimeoutError("offline"))
    def test_last_resort_is_live_eth_gas_price_not_a_constant(self, _get):
        w3 = MagicMock()
        w3.eth.fee_history.side_effect = RuntimeError("unsupported")
        w3.eth.gas_price = 777
        w3.eth.block_number = 999

        fee = live_polygon_fee_data(w3)

        self.assertEqual(fee["source"], "polygon_rpc_eth_gasPrice")
        self.assertEqual(fee["gas_price_wei"], 777)
        self.assertEqual(fee["tx_params"], {"gasPrice": 777})


if __name__ == "__main__":
    unittest.main()
