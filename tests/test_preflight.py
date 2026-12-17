import unittest

from execit import Constraint, Generation, Message, Target, preflight
from support.execution_fixtures import make_request as request


class PreflightTests(unittest.TestCase):
    def test_first_rejection_follows_preflight_order(self):
        invalid = {"target": Target("openai", "model", "https://other.invalid"),
                   "request_id": "", "credential": None, "timeout": 0,
                   "constraints": ("unknown",), "messages": (), "generation": Generation(top_p=2)}
        for field, category, detail in (
            ("target", "unsupported", "custom_endpoint_unsupported"),
            ("request_id", "configuration", None),
            ("credential", "configuration", "credential_reference_required"),
            ("timeout", "configuration", None),
            ("constraints", "constraint", "unsupported_constraint"),
            ("messages", "unsupported", None),
            ("generation", "configuration", None),
        ):
            with self.subTest(field=field):
                failure = preflight(request(**invalid))
                self.assertEqual((failure.category, failure.detail), (category, detail))
            del invalid[field]

    def test_malformed_route_fields_are_rejected_without_lookup_errors(self):
        for target, category in ((Target([], "model"), "unsupported"),
                                 (Target("openai", []), "configuration"),
                                 (Target("ollama", "qwen3.5:4b", []), "unsupported")):
            with self.subTest(target=target):
                self.assertEqual(preflight(request(target=target)).category, category)

    def test_ollama_rejects_missing_or_malformed_model_names(self):
        for model in (None, [], "", "  ", "model name", "name\n", "name\x00"):
            with self.subTest(model=model):
                target = Target("ollama", model, "http://127.0.0.1:11434/v1")
                self.assertEqual(preflight(request(target=target, credential=None)).category, "configuration")

    def test_explicit_free_model_routes_have_distinct_credential_modes(self):
        local = Target("ollama", "qwen2.5:0.5b", "http://127.0.0.1:11434/v1")
        hosted = Target("groq", "openai/gpt-oss-20b", "https://api.groq.com/openai/v1")
        for target, reference in ((local, None), (hosted, "groq-key-ref")):
            with self.subTest(target=target):
                self.assertIsNone(preflight(request(target=target, credential=reference)))
        self.assertEqual(preflight(request(target=local)).detail, "credential_not_allowed")
        self.assertEqual(preflight(request(target=hosted, credential=None)).detail,
                         "credential_reference_required")

    def test_preflight_checks_the_selected_stream_mode(self):
        required = request(constraints=(Constraint.STREAMING,))
        self.assertEqual(preflight(required).detail, "streaming_required")
        self.assertIsNone(preflight(required, stream=True))
        self.assertEqual(preflight(required, stream="false").category, "configuration")

    def test_supported_requirement_cannot_mask_an_unknown_constraint(self):
        failure = preflight(request(constraints=(Constraint.NON_STREAMING, "unknown")))
        self.assertEqual(failure.detail, "unsupported_constraint")

    def test_unknown_constraint_is_rejected_without_echoing_input(self):
        for value in ("secret-constraint", "streaming", [], None):
            with self.subTest(value=value):
                failure = preflight(request(constraints=(value,)))
                self.assertEqual(failure.category, "constraint")
                self.assertEqual(failure.detail, "unsupported_constraint")
                self.assertNotIn("secret-constraint", repr(failure))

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
