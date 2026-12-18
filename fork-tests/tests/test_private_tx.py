import os
import unittest
from unittest.mock import patch
from private_tx import private_submission_status

class PrivateTransactionGuardTests(unittest.TestCase):
    def test_missing_private_endpoint_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(private_submission_status()["ok"])
            self.assertFalse(private_submission_status()["configured"])

if __name__=="__main__":
    unittest.main()
