import base64
import json
import unittest

from fastcall.application.pagination import decode_cursor, encode_cursor
from fastcall_core.domain.errors import RobotConfigError


class PaginationTests(unittest.TestCase):
    def setUp(self):
        self.filters = {"resource": "robot_apps", "scope": "tenant:default"}

    def encode_without_after(self, after_marker=None):
        value = {"filters": self.filters}
        if after_marker is not None:
            value["after"] = after_marker
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    def test_round_trip_preserves_filters_and_position(self):
        cursor = encode_cursor(self.filters, ["robot-100"])
        self.assertEqual(decode_cursor(cursor, self.filters), ["robot-100"])

    def test_rejects_non_alphabet_base64(self):
        cursor = encode_cursor(self.filters, ["robot-100"])
        with self.assertRaises(RobotConfigError):
            decode_cursor(cursor + "!!!!", self.filters)

    def test_rejects_missing_empty_and_non_list_positions(self):
        for cursor in (
            self.encode_without_after(),
            self.encode_without_after([]),
            self.encode_without_after("robot-100"),
        ):
            with self.subTest(cursor=cursor), self.assertRaises(RobotConfigError):
                decode_cursor(cursor, self.filters)


if __name__ == "__main__":
    unittest.main()
