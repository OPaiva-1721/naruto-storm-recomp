import tomllib
import unittest

from recompkit.tomlwrite import dumps


class TomlWriteTests(unittest.TestCase):
    def test_round_trip_nested(self):
        data = {
            "schema": 1,
            "name": "demo",
            "elf": {"sha256": "abc", "size": 123, "truncated": True},
            "imports": {"candidates": ["0x1", "0x2"]},
            "jobs": [
                {"name": "j1", "offset": 10, "size": 4},
                {"name": "j2", "offset": 20, "size": 8, "tags": ["a", "b"]},
            ],
            "empty": [],
        }
        parsed = tomllib.loads(dumps(data))
        self.assertEqual(parsed, data)

    def test_deterministic(self):
        data = {"b": 1, "a": {"z": "x", "y": [1, 2]}, "jobs": [{"name": "j"}]}
        self.assertEqual(dumps(data), dumps(dict(data)))

    def test_string_escaping(self):
        data = {"s": 'quote " backslash \\ newline \n tab \t'}
        self.assertEqual(tomllib.loads(dumps(data))["s"], data["s"])

    def test_rejects_unsupported(self):
        with self.assertRaises(TypeError):
            dumps({"x": object()})
        with self.assertRaises(TypeError):
            dumps({"x": float("nan")})


if __name__ == "__main__":
    unittest.main()
