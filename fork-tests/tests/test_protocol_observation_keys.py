import unittest

from research_store import protocol_observation_key


class ProtocolObservationKeyTests(unittest.TestCase):
    def test_protocol_is_part_of_observation_identity(self):
        morpho=protocol_observation_key("api","polygon","morpho","market-1")
        aave=protocol_observation_key("api","polygon","aave","market-1")
        self.assertNotEqual(morpho,aave)

    def test_key_is_stable_for_same_observation_identity(self):
        first=protocol_observation_key("api","polygon","morpho","market-1")
        second=protocol_observation_key("api","polygon","morpho","market-1")
        self.assertEqual(first,second)

    def test_product_and_chain_remain_distinguishing_fields(self):
        base=protocol_observation_key("api","polygon","morpho","market-1")
        self.assertNotEqual(base,protocol_observation_key("api","base","morpho","market-1"))
        self.assertNotEqual(base,protocol_observation_key("api","polygon","morpho","market-2"))


if __name__=="__main__":
    unittest.main()
