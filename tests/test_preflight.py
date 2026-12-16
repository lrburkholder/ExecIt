import unittest

from execit import Generation, Message, Request, Target, preflight


def request(**changes):
    values = dict(request_id="request-1", target=Target("openai", "model"),
                  messages=(Message("user", "hello"),), credential="key-ref", constraints=())
    values.update(changes)
    return Request(**values)


class PreflightTests(unittest.TestCase):
    def test_valid_request_and_omitted_settings(self):
        self.assertIsNone(preflight(request()))
        self.assertIsNone(preflight(request(generation=Generation(temperature=0, max_output_tokens=1))))

    def test_custom_endpoint_is_rejected_before_resolving_credential(self):
        failure = preflight(request(target=Target("openai", "model", "https://other.invalid"), credential=None))
        self.assertEqual(failure.category, "unsupported")

    def test_invalid_configuration_and_unsupported_semantics(self):
        cases = [({"credential": None}, "configuration"),
                 ({"retry_allowance": -1}, "configuration"),
                 ({"retry_allowance": True}, "configuration"),
                 ({"timeout": float("nan")}, "configuration"),
                 ({"timeout": 10 ** 1000}, "configuration"),
                 ({"cleanup_timeout": 0}, "configuration"),
                 ({"constraints": ("spend-limit",)}, "constraint"),
                 ({"messages": (Message("tool", "x"),)}, "unsupported"),
                 ({"generation": Generation(temperature=float("inf"))}, "configuration")]
        for changes, category in cases:
            with self.subTest(changes=changes):
                self.assertEqual(preflight(request(**changes)).category, category)


if __name__ == "__main__":
    unittest.main()
