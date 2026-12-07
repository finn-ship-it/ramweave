"""A forwarded ticket must never carry the contributor's reusable write permission."""
import unittest

from contribution_wire import LoanError, MIB, sealed_size
from lender_state import Lender


class PickupRightsTest(unittest.TestCase):
    def test_pickup_is_read_release_only_for_one_lease(self):
        lender = Lender(MIB)
        grant = lender.invite(MIB, 300)["token"]

        def call(op, token, **fields):
            return lender.operate(dict(op=op, token=token, **fields))[0]

        def reserve():
            return call("reserve", grant, plaintext_bytes=4, ttl_seconds=60, pickup=True)

        parcel = reserve()
        pickup, lease = parcel["pickup_token"], parcel["lease"]
        self.assertNotEqual(pickup, grant)
        for op in ("discover", "reserve", "put"):
            with self.assertRaises(LoanError):
                call(op, pickup, lease=lease, plaintext_bytes=4, ttl_seconds=60, index=0)
        blob = bytes(sealed_size(4))
        lender.operate(dict(op="put", token=grant, lease=lease, index=0, length=len(blob)), blob)
        self.assertEqual(lender.operate(dict(op="get", token=pickup, lease=lease, index=0))[1], blob)
        self.assertEqual(call("release", pickup, lease=lease)["status"], "released")
        self.assertEqual(call("release", pickup, lease=lease)["status"], "already_released")
        next_parcel = reserve()
        for lease_id in (lease, next_parcel["lease"]):
            with self.assertRaises(LoanError):
                call("release", pickup, lease=lease_id)
        self.assertEqual(call("release", next_parcel["pickup_token"], lease=next_parcel["lease"])["status"],
                         "released")
