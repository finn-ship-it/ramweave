import unittest
from unittest.mock import patch

from private_transport import TransportUnavailable, borrower_source


class BorrowerRouteTest(unittest.TestCase):
    def test_loopback_tour_needs_no_vpn(self):
        with patch("private_transport._local_status", side_effect=AssertionError):
            self.assertIsNone(borrower_source("127.0.0.1"))

    @patch("private_transport.platform.system", return_value="Darwin")
    @patch("private_transport._local_status", return_value=("100.64.0.7", "tailscale"))
    def test_dial_only_from_interface_owning_our_assigned_address(self, status, platform):
        with patch("private_transport._command", side_effect=["interface: utun3", " inet 100.64.0.7 --> peer"]):
            self.assertEqual(borrower_source("100.64.0.8"), ("100.64.0.7", 0))
        with patch("private_transport._command", side_effect=["interface: en0", " inet 192.168.1.2 netmask mask"]):
            with self.assertRaises(TransportUnavailable):
                borrower_source("100.64.0.8")
