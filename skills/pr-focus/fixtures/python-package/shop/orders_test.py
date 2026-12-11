import unittest

import orders


class CancelOrder(unittest.TestCase):
    def test_a_missing_order_is_refused(self):
        with self.assertRaises(KeyError):
            orders.cancel_order("missing")
