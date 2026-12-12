import unittest
from datetime import datetime, timezone

try:
    from execit._openai import Attempt
except ModuleNotFoundError as exc:
    if exc.name != "httpx2":
        raise
    Attempt = None

from execit import Result, Target


@unittest.skipUnless(Attempt, "The adapter dependencies are required")
class UsageEvidenceTests(unittest.TestCase):
    def result(self, attempts):
        now = datetime.now(timezone.utc)
        return Result("request", "report", "completed", Target("openai", "model"), now, now, attempts, None)

    def test_known_subtotal_retains_zero_and_missing_attempt_coverage(self):
        now = datetime.now(timezone.utc)
        result = self.result((Attempt(1, now, now, "failed"), Attempt(2, now, now, "completed", 0, 3)))
        self.assertEqual(result.input_usage.value, 0)
        self.assertEqual(result.input_usage.source, "provider_reported")
        self.assertEqual(result.input_usage.unit, "tokens")
        self.assertEqual(result.input_usage.completeness, "partial")
        self.assertEqual(result.input_usage.included_attempts, (2,))
        self.assertEqual(result.output_usage.value, 3)

    def test_unknown_and_complete_metrics_remain_distinct(self):
        now = datetime.now(timezone.utc)
        result = self.result((Attempt(1, now, now, "completed", 3, None),))
        self.assertEqual(result.input_usage.completeness, "complete")
        self.assertIsNone(result.output_usage.value)
        self.assertIsNone(result.output_usage.source)
        self.assertEqual(result.output_usage.completeness, "unknown")
        self.assertEqual(result.output_usage.included_attempts, ())

    def test_attempt_observations_preserve_conflicting_frames_with_scope_and_source(self):
        now = datetime.now(timezone.utc)
        attempt = Attempt(2, now, now, "failed", stream_state="interrupted",
                          usage_observations=((5, 0, 5), (3, None, 3)))
        observations = attempt.token_observations
        inputs = [observation for observation in observations if observation.metric == "input_tokens"]
        self.assertEqual([observation.value for observation in inputs], [5, 3])
        self.assertTrue(all(observation.source == "provider_reported" for observation in inputs))
        self.assertTrue(all(observation.unit == "tokens" for observation in inputs))
        self.assertTrue(all(observation.attempt_ordinal == 2 for observation in inputs))
        self.assertTrue(all(observation.completeness == "partial" for observation in inputs))
        self.assertTrue(all(observation.observed_at is None for observation in inputs))
        outputs = [observation.value for observation in observations if observation.metric == "output_tokens"]
        self.assertEqual(outputs, [0])

    def test_agreeing_repeated_frames_do_not_imply_complete_coverage(self):
        now = datetime.now(timezone.utc)
        attempt = Attempt(1, now, now, "completed", input_tokens=5, stream_state="completed",
                          usage_observations=((5, None, None), (5, None, None)))
        result = self.result((attempt,))
        self.assertEqual(result.input_usage.value, 5)
        self.assertEqual(result.input_usage.completeness, "unknown")

    def test_cost_is_explicitly_unknown_without_currency_or_source(self):
        now = datetime.now(timezone.utc)
        result = self.result((Attempt(1, now, now, "completed", 100, 20),))
        cost = result.cost_evidence
        self.assertIsNone(cost.amount)
        self.assertIsNone(cost.currency)
        self.assertIsNone(cost.source)
        self.assertEqual(cost.completeness, "unknown")
        self.assertEqual(cost.included_attempts, ())

    def test_identity_claims_distinguish_requested_and_reported(self):
        now = datetime.now(timezone.utc)
        attempt = Attempt(1, now, now, "completed", reported_model="model-reported", response_id="response-1",
                          identity_observations=(("model-reported", "response-1"),))
        result = self.result((attempt,))
        requested = result.requested_identity
        reported = attempt.identity_claims
        self.assertEqual((requested.provider, requested.model, requested.source), ("openai", "model", "requested"))
        self.assertEqual([(claim.subject, claim.value, claim.source, claim.attempt_ordinal) for claim in reported],
                         [("model", "model-reported", "provider_reported", 1),
                          ("response_id", "response-1", "provider_reported", 1)])
