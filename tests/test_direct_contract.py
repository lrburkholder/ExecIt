"""Backend-independent execution contract; see tests/README.md for the bridge."""

import importlib
import json
import os
import unittest
from unittest.mock import patch

from support.protocol_double import ProtocolDouble, Response


BRIDGE = os.environ.get("EXECIT_TEST_ADAPTER")


def completion(usage=None):
    payload = {
        "id": "response-1", "object": "chat.completion", "created": 123,
        "model": "reported-model", "choices": [{"index": 0,
            "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


def event_stream(frames, *, done=True):
    data = b"".join(("data: " + json.dumps(frame) + "\n\n").encode() for frame in frames)
    return data + (b"data: [DONE]\n\n" if done else b"")


def chunk(delta, *, finish_reason=None):
    return {"id": "response-1", "object": "chat.completion.chunk", "created": 123,
            "model": "reported-model", "choices": [{"index": 0,
                "delta": delta, "finish_reason": finish_reason}]}


@unittest.skipUnless(BRIDGE, "EXE-014 bridge not configured; no ExecIt implementation exists yet")
class DirectContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge = importlib.import_module(BRIDGE)

    def execute(self, server, **options):
        return self.bridge.execute(server.url + "/v1", **options)

    def test_explicit_target_identity_and_settings(self):
        with ProtocolDouble([Response(200, completion({"prompt_tokens": 3, "completion_tokens": 2,
                                                        "total_tokens": 5}))]) as server:
            result = self.execute(server, temperature=0.25, max_output_tokens=17)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["requested_model"], "requested-model")
            self.assertEqual(result["reported_model"], "reported-model")
            self.assertEqual(result["response_id"], "response-1")
            self.assertEqual(result["content"], "hello")
            self.assertEqual(result["attempt_count"], 1)
            request = server.requests[0]
            self.assertEqual(request.path, "/v1/chat/completions")
            self.assertEqual(request.body["model"], "requested-model")
            self.assertEqual(request.body["messages"], [{"role": "user", "content": "hello double"}])
            self.assertEqual(request.body["temperature"], 0.25)
            self.assertEqual(request.body["max_completion_tokens"], 17)

    def test_missing_usage_stays_unknown_and_reported_zero_stays_zero(self):
        cases = [(completion(), None, None),
                 (completion({"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}), 0, 0)]
        for payload, expected_input, expected_output in cases:
            with self.subTest(usage=payload.get("usage")), ProtocolDouble([Response(200, payload)]) as server:
                result = self.execute(server)
                self.assertEqual(result["input_tokens"], expected_input)
                self.assertEqual(result["output_tokens"], expected_output)
                self.assertIsNone(result["cost"])

    def test_partial_usage_preserves_each_counter_and_its_source(self):
        cases = [({"prompt_tokens": 3}, 3, None), ({"completion_tokens": 0}, None, 0)]
        for usage, expected_input, expected_output in cases:
            with self.subTest(usage=usage), ProtocolDouble([Response(200, completion(usage))]) as server:
                result = self.execute(server)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["input_tokens"], expected_input)
                self.assertEqual(result["output_tokens"], expected_output)
                for name, value in (("input", expected_input), ("output", expected_output)):
                    self.assertEqual(result[f"{name}_token_source"],
                                     "provider_reported" if value is not None else None)

    def test_omitted_generation_settings_are_not_sent(self):
        with ProtocolDouble([Response(200, completion())]) as server:
            result = self.execute(server)
            self.assertEqual(result["status"], "completed")
            for key in ("temperature", "top_p", "max_tokens", "max_completion_tokens"):
                self.assertNotIn(key, server.requests[0].body)

    def test_missing_credential_and_unsupported_constraint_fail_before_dispatch(self):
        cases = [({"credential": None}, "configuration", "credential_reference_required"),
                 ({"unsupported_constraint": True}, "constraint", "unsupported_constraint")]
        for options, category, detail in cases:
            with self.subTest(options=options), ProtocolDouble([]) as server:
                result = self.execute(server, **options)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["failure_category"], category)
                self.assertEqual(result["failure_detail"], detail)
                self.assertFalse(result["credential_resolved"])
                self.assertEqual(result["attempt_count"], 0)
                self.assertEqual(server.requests, [])

    def test_matching_constraints_reach_only_the_selected_target(self):
        frames = [chunk({"role": "assistant", "content": "hello"}), chunk({}, finish_reason="stop")]
        cases = [
            ("streaming", True, Response(200, event_stream(frames), {"Content-Type": "text/event-stream"})),
            ("non_streaming", False, Response(200, completion())),
        ]
        with ProtocolDouble([]) as other:
            for mode, stream, response in cases:
                with self.subTest(mode=mode), ProtocolDouble([response]) as server:
                    result = self.execute(server, constraints=(mode, "no_retries"), stream=stream,
                                          retry_allowance=0, ambient_endpoint=other.url + "/v1")
                    self.assertEqual(result["status"], "completed")
                    self.assertTrue(result["credential_resolved"])
                    self.assertEqual(result["attempt_count"], 1)
                    self.assertEqual(result["content"], "hello")
                    self.assertEqual(len(server.requests), 1)
                    request = server.requests[0]
                    self.assertEqual(request.path, "/v1/chat/completions")
                    self.assertEqual(request.body["model"], "requested-model")
                    self.assertIs(request.body.get("stream", False), stream)
                    self.assertEqual(other.requests, [])

    def test_constraint_rejections_precede_credentials_and_dispatch(self):
        cases = [
            (("streaming",), False, "streaming_required"),
            (("non_streaming",), True, "non_streaming_required"),
            (("streaming", "non_streaming"), True, "conflicting_stream_modes"),
            (("no_retries",), False, "retries_disallowed"),
            (("tool_calls",), False, "tool_calls_unsupported"),
            (("local_only",), False, "locality_unverified"),
            (("non_streaming", "zero_cost"), False, "zero_cost_unverified"),
            (("remote_termination",), False, "remote_termination_unverified"),
        ]
        with ProtocolDouble([]) as server:
            for constraints, stream, detail in cases:
                with self.subTest(constraints=constraints):
                    result = self.execute(server, constraints=constraints, stream=stream)
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(result["failure_category"], "constraint")
                    self.assertEqual(result["failure_detail"], detail)
                    self.assertFalse(result["credential_resolved"])
                    self.assertEqual(result["attempt_count"], 0)
                    self.assertEqual(server.requests, [])

    def test_local_address_missing_key_and_zero_charge_do_not_verify_guarantees(self):
        with ProtocolDouble([Response(200, dict(completion(), cost=0))]) as server:
            for options, category, resolved in [
                ({"custom_endpoint": server.url + "/v1"}, "unsupported", False),
                ({"credential": ""}, "configuration", True),
                ({"constraints": ("local_only",), "credential": ""}, "constraint", False),
                ({"constraints": ("zero_cost",), "credential": ""}, "constraint", False),
            ]:
                with self.subTest(options=options):
                    result = self.execute(server, **options)
                    self.assertEqual(result["failure_category"], category)
                    self.assertIs(result["credential_resolved"], resolved)
                    self.assertEqual(result["attempt_count"], 0)
                    self.assertIsNone(result["cost"])
                    self.assertEqual(server.requests, [])
            result = self.execute(server)
            self.assertEqual(result["status"], "completed")
            self.assertIsNone(result["cost"])
            self.assertEqual(len(server.requests), 1)

    def test_custom_endpoint_is_rejected_before_credential_resolution(self):
        with ProtocolDouble([]) as server:
            result = self.execute(server, custom_endpoint="https://other.invalid/v1")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["failure_detail"], "custom_endpoint_unsupported")
            self.assertEqual(result["attempt_count"], 0)
            self.assertFalse(result["credential_resolved"])
            self.assertEqual(server.requests, [])

    def test_ambient_endpoint_override_is_not_used(self):
        with ProtocolDouble([Response(200, completion())]) as wrong_destination:
            with ProtocolDouble([Response(200, completion())]) as server:
                result = self.execute(server, ambient_endpoint=wrong_destination.url + "/v1")
                self.assertEqual(result["status"], "completed")
                self.assertEqual(len(server.requests), 1)
                self.assertEqual(wrong_destination.requests, [])

    def test_redirect_does_not_forward_credentials_or_change_target(self):
        with ProtocolDouble([Response(200, completion())]) as destination:
            redirect = Response(307, {}, {"Location": destination.url + "/v1/chat/completions"})
            with ProtocolDouble([redirect]) as server:
                result = self.execute(server, credential="synthetic-key")
                self.assertEqual(result["status"], "failed")
                self.assertEqual(len(server.requests), 1)
                self.assertEqual(destination.requests, [])

    def test_negative_retry_allowance_is_rejected_before_dispatch(self):
        with ProtocolDouble([]) as server:
            result = self.execute(server, retry_allowance=-1)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["failure_category"], "configuration")
            self.assertEqual(result["attempt_count"], 0)
            self.assertEqual(server.requests, [])

    def test_invalid_timeouts_are_rejected_before_dispatch(self):
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), ProtocolDouble([]) as server:
                result = self.execute(server, timeout=timeout)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["failure_category"], "configuration")
                self.assertEqual(result["attempt_count"], 0)
                self.assertEqual(server.requests, [])

    def test_authentication_failure_does_not_retry_or_disclose_credential(self):
        secret = "synthetic-secret-do-not-disclose"
        with ProtocolDouble([Response(401, {"error": {"message": secret, "code": "invalid_api_key"}})]) as server:
            result = self.execute(server, credential=secret, retry_allowance=2)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["failure_category"], "authentication")
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(len(server.requests), 1)
            self.assertNotIn(secret, repr(result))

    def test_server_failure_is_not_replayed_without_proof_of_non_execution(self):
        with ProtocolDouble([Response(500, {"error": {"message": "server error"}}),
                             Response(200, completion())]) as server:
            result = self.execute(server, retry_allowance=2)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(len(server.requests), 1)
            self.assertIsNone(result["input_tokens"])
            self.assertIsNone(result["cost"])
            self.assertEqual(result["attempts"][0]["outcome"], "failed")
            self.assertIsNone(result["attempts"][0]["input_tokens"])

    def test_qualified_before_send_failure_uses_only_allowed_retry(self):
        with ProtocolDouble([Response(200, completion({"prompt_tokens": 0,
                                                       "completion_tokens": 2, "total_tokens": 2}))]) as server:
            result = self.execute(server, retry_allowance=1, before_send_failures=1)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["attempt_count"], 2)
            self.assertEqual(len(server.requests), 1)
            self.assertEqual([attempt["outcome"] for attempt in result["attempts"]],
                             ["failed", "completed"])
            self.assertIsNone(result["attempts"][0]["input_tokens"])
            self.assertEqual(result["attempts"][1]["input_tokens"], 0)
            self.assertEqual(result["input_tokens"], 0)
            self.assertNotEqual(result["input_token_completeness"], "complete")
            self.assertEqual(len(result["backoff_delays"]), 1)
            self.assertGreaterEqual(result["backoff_delays"][0], 0)
            self.assertLess(result["backoff_delays"][0], 30)

    def test_zero_retry_allowance_does_not_replay_qualified_failure(self):
        with ProtocolDouble([Response(200, completion())]) as server:
            result = self.execute(server, constraints=("no_retries",), retry_allowance=0, before_send_failures=1)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(server.requests, [])
            self.assertEqual(result["backoff_delays"], [])

    def test_default_retry_allowance_stops_after_one_additional_attempt(self):
        with ProtocolDouble([Response(200, completion())]) as server:
            result = self.execute(server, before_send_failures=2)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["attempt_count"], 2)
            self.assertEqual([attempt["ordinal"] for attempt in result["attempts"]], [1, 2])
            self.assertEqual(server.requests, [])
            self.assertEqual(len(result["backoff_delays"]), 1)

    def test_invalid_response_is_a_failure_without_invented_usage(self):
        with ProtocolDouble([Response(200, b"{not-json")]) as server:
            result = self.execute(server, retry_allowance=2)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(len(server.requests), 1)
            self.assertIsNone(result["input_tokens"])
            self.assertIsNone(result["output_tokens"])
            self.assertIsNone(result["cost"])

    def test_stream_preserves_content_reasoning_and_final_usage(self):
        frames = [
            {"id": "response-1", "object": "chat.completion.chunk", "created": 123,
             "model": "reported-model", "choices": [{"index": 0,
                 "delta": {"role": "assistant", "reasoning_content": "think"}, "finish_reason": None}]},
            {"id": "response-1", "object": "chat.completion.chunk", "created": 123,
             "model": "reported-model", "choices": [{"index": 0,
                 "delta": {"content": "hello"}, "finish_reason": None}]},
            {"id": "response-1", "object": "chat.completion.chunk", "created": 123,
             "model": "reported-model", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"id": "response-1", "object": "chat.completion.chunk", "created": 123,
             "model": "reported-model", "choices": [],
             "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
        ]
        with ProtocolDouble([Response(200, event_stream(frames), {"Content-Type": "text/event-stream"})]) as server:
            result = self.execute(server, stream=True)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["content"], "hello")
            self.assertEqual(result["content_deltas"], ["hello"])
            self.assertEqual(result["reasoning_deltas"], ["think"])
            self.assertEqual(result["output_parts"], [("reasoning", "think"), ("content", "hello")])
            self.assertEqual(result["terminal_count"], 1)
            self.assertTrue(result["terminal_matches_result"])
            self.assertEqual(result["input_tokens"], 3)
            self.assertEqual(result["output_tokens"], 2)
            self.assertEqual(result["attempt_count"], 1)
            self.assertTrue(server.requests[0].body["stream"])

    def test_stream_usage_before_later_output_is_not_complete(self):
        usage = {"id": "response-1", "object": "chat.completion.chunk", "created": 123,
                 "model": "reported-model", "choices": [],
                 "usage": {"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}}
        frames = [usage, chunk({"role": "assistant", "content": "later"}), chunk({}, finish_reason="stop")]
        with ProtocolDouble([Response(200, event_stream(frames), {"Content-Type": "text/event-stream"})]) as server:
            result = self.execute(server, stream=True)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["output_tokens"], 0)
            self.assertNotEqual(result["output_token_completeness"], "complete")

    def test_interrupted_stream_keeps_partial_content_without_replay(self):
        stream = event_stream([chunk({"role": "assistant", "content": "partial"})], done=False)
        with ProtocolDouble([Response(200, stream, {"Content-Type": "text/event-stream"}, interrupt=True),
                             Response(200, completion())]) as server:
            result = self.execute(server, stream=True, retry_allowance=2)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["content"], "partial")
            self.assertEqual(result["content_deltas"], ["partial"])
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(result["attempts"][0]["stream_state"], "interrupted")
            self.assertIsNone(result["input_tokens"])
            self.assertIsNone(result["output_tokens"])

    def test_interrupted_stream_preserves_observed_partial_usage(self):
        usage_frame = {"id": "response-1", "object": "chat.completion.chunk", "created": 123,
                       "model": "reported-model", "choices": [],
                       "usage": {"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3}}
        stream = event_stream([chunk({"role": "assistant", "content": "partial"}), usage_frame], done=False)
        with ProtocolDouble([Response(200, stream, {"Content-Type": "text/event-stream"}, interrupt=True)]) as server:
            result = self.execute(server, stream=True)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["input_tokens"], 3)
            self.assertEqual(result["output_tokens"], 0)
            self.assertEqual(result["input_token_source"], "provider_reported")
            self.assertEqual(result["input_token_completeness"], "partial")
            self.assertEqual(result["attempts"][0]["stream_state"], "interrupted")

    def test_callback_failure_retains_report_and_does_not_expose_exception(self):
        secret = "synthetic-callback-secret"
        stream = event_stream([chunk({"role": "assistant", "content": "hello"})])
        with ProtocolDouble([Response(200, stream, {"Content-Type": "text/event-stream"})]) as server:
            result = self.execute(server, stream=True, callback_error=secret, retry_allowance=2)
            self.assertEqual(result["raised_error"], "callback")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["failure_category"], "callback")
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(len(server.requests), 1)
            self.assertIsNone(result["exception_context"])
            self.assertNotIn(secret, result["exception_text"])
            self.assertNotIn(secret, repr(result))

    def test_overall_timeout_stops_stalled_request_without_replay(self):
        with ProtocolDouble([Response(200, completion(), hold=True), Response(200, completion())]) as server:
            result = self.execute(server, timeout=1.0, retry_allowance=2)
            self.assertTrue(server.request_received.is_set())
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["failure_detail"], "timeout")
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(len(server.requests), 1)
            self.assertIsNone(result["input_tokens"])
            self.assertIsNone(result["cost"])

    def test_cancellation_propagates_and_report_survives_sink_failure(self):
        with ProtocolDouble([Response(200, completion(), hold=True)]) as server:
            result = self.execute(server, cancel_after_dispatch=server.request_received, sink_error=True)
            self.assertTrue(server.request_received.is_set())
            self.assertEqual(result["raised_error"], "cancelled")
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(result["failure_category"], "cancelled")
            self.assertEqual(result["attempt_count"], 1)
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(result["sink_state"], "failed")
            self.assertIsNone(result["input_tokens"])
            self.assertFalse(result["cleanup_incomplete"])
            self.assertIsNone(result["cost"])


@unittest.skipUnless(BRIDGE, "EXE-024 requires the direct execution bridge")
class FreeModelContractTests(unittest.TestCase):
    local = dict(provider="ollama", model="qwen2.5:0.5b",
                 custom_endpoint="http://127.0.0.1:11434/v1", credential=None)
    hosted = dict(provider="groq", model="openai/gpt-oss-20b",
                  custom_endpoint="https://api.groq.com/openai/v1", credential="synthetic-groq-key")
    routes = (local, dict(local, model="qwen3.5:4b"), dict(local, model="qwen3.5:9b"), hosted)

    @classmethod
    def setUpClass(cls):
        cls.bridge = importlib.import_module(BRIDGE)

    def execute(self, server, route, **options):
        return self.bridge.execute(server.url + "/v1", **(route | options))

    def test_route_mismatch_and_unverified_guarantees_precede_resolution(self):
        with ProtocolDouble([]) as server:
            for route in self.routes:
                other = self.local if route is self.hosted else self.hosted
                cases = [
                    (dict(custom_endpoint=None), "unsupported_target"),
                    (dict(custom_endpoint=other["custom_endpoint"]), "unsupported_target"),
                    (dict(custom_endpoint=route["custom_endpoint"] + "?key=secret"), "unsupported_target"),
                    (dict(custom_endpoint=server.url + "/v1"), "unsupported_target"),
                    (dict(model=other["model"]), "unsupported_target"),
                    (dict(model="qwen3.5:latest"), "unsupported_target"),
                    (dict(constraints=("local_only",)), "locality_unverified"),
                    (dict(constraints=("zero_cost",)), "zero_cost_unverified"),
                    (dict(credential=other["credential"]), "credential_reference_required" if route is self.hosted
                     else "credential_not_allowed"),
                ]
                for changes, detail in cases:
                    with self.subTest(provider=route["provider"], changes=changes):
                        result = self.execute(server, route, **changes)
                        self.assertEqual(result["failure_detail"], detail)
                        self.assertFalse(result["credential_resolved"])
                        self.assertEqual(result["attempt_count"], 0)
                        self.assertEqual(result["transport_urls"], [])
                        self.assertNotIn("secret", repr(result))
            self.assertEqual(server.requests, [])

    def test_unusable_hosted_credential_never_reaches_transport(self):
        with ProtocolDouble([]) as server:
            for value in ("", "  ", "abc\r\nextra: value"):
                with self.subTest(value=value):
                    result = self.execute(server, self.hosted, credential=value)
                    self.assertTrue(result["credential_resolved"])
                    self.assertEqual(result["failure_category"], "configuration")
                    self.assertEqual(result["attempt_count"], 0)
                    self.assertEqual(result["transport_urls"], [])
            self.assertEqual(server.requests, [])

    def test_rejections_and_exhaustion_do_not_retry_or_redirect(self):
        with ProtocolDouble([]) as other:
            redirect = Response(307, {}, {"Location": other.url + "/v1/chat/completions"})
            for route in self.routes:
                # The pinned SDK reports a 307 as a generic provider failure.
                cases = [(redirect, None),
                         (Response(429, {"error": {"code": "insufficient_quota", "message": "exhausted"}},
                                   {"Retry-After": "1"}), "quota"),
                         (Response(429, {"error": {"code": "rate_limit_exceeded", "message": "slow down"}}),
                          "rate_limit")]
                if route is self.hosted:
                    cases.append((Response(401, {"error": {"message": route["credential"]}}), "authentication"))
                for response, detail in cases:
                    with self.subTest(provider=route["provider"], detail=detail), ProtocolDouble(
                            [response, Response(200, completion())]) as server:
                        result = self.execute(server, route, retry_allowance=2)
                        self.assertEqual(result["status"], "failed")
                        self.assertEqual(result["failure_category"],
                                         "authentication" if detail == "authentication" else "provider")
                        self.assertEqual(result["failure_detail"], detail)
                        self.assertEqual(result["attempt_count"], 1)
                        self.assertEqual(result["attempts"][0]["failure_detail"], detail)
                        self.assertIsNone(result["input_tokens"])
                        self.assertIsNone(result["cost"])
                        self.assertEqual(result["backoff_delays"], [])
                        self.assertEqual(result["transport_urls"], [route["custom_endpoint"] + "/chat/completions"])
                        self.assertEqual(len(server.requests), 1)
                        self.assertEqual(server.requests[0].body["model"], route["model"])
                        self.assertNotIn("synthetic-groq-key", repr(result))
            self.assertEqual(other.requests, [])

    def test_stream_cancellation_cleans_up_without_replay(self):
        for route in self.routes:
            with self.subTest(provider=route["provider"]), ProtocolDouble([Response(200, {}, hold=True)]) as server:
                result = self.execute(server, route, stream=True, cancel_after_dispatch=server.request_received)
                self.assertEqual(result["raised_error"], "cancelled")
                self.assertEqual(result["status"], "cancelled")
                self.assertFalse(result["cleanup_incomplete"])
                self.assertEqual(result["attempt_count"], 1)
                self.assertEqual(result["attempts"][0]["stream_state"], "interrupted")
                self.assertEqual(result["attempts"][0]["outcome"], "cancelled")
                self.assertEqual(len(server.requests), 1)

    def test_retry_stays_on_route_and_interrupted_usage_stays_partial(self):
        usage = dict(chunk({}), choices=[], usage={"prompt_tokens": 3, "completion_tokens": 0, "total_tokens": 3})
        data = event_stream([chunk({"role": "assistant", "content": "partial"}), usage], done=False)
        response = Response(200, data, {"Content-Type": "text/event-stream"}, interrupt=True)
        for route in self.routes:
            with self.subTest(provider=route["provider"]), ProtocolDouble([response]) as server:
                result = self.execute(server, route, stream=True, before_send_failures=1, retry_allowance=2)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["transport_urls"], [route["custom_endpoint"] + "/chat/completions"] * 2)
                self.assertEqual(len(server.requests), 1)
                self.assertEqual(result["content_deltas"], ["partial"])
                self.assertEqual(result["input_token_completeness"], "partial")
                self.assertEqual(result["output_token_source"], "provider_reported")
                self.assertIsNone(result["cost"])
                first, second = result["attempts"]
                self.assertIsNone(first["input_tokens"])
                self.assertEqual(second["stream_state"], "interrupted")
                self.assertEqual(second["reported_model"], "reported-model")
                self.assertEqual((second["input_tokens"], second["output_tokens"]), (3, 0))

    def test_explicit_route_headers_settings_and_evidence(self):
        usage = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
        frames = [chunk({"role": "assistant", "content": "hel"}), chunk({"content": "lo"}),
                  chunk({}, finish_reason="stop"), dict(chunk({}), choices=[], usage=usage)]
        responses = (Response(200, dict(completion(usage), cost=0)),
                     Response(200, event_stream(frames), {"Content-Type": "text/event-stream"}))
        ambient = {"OPENAI_API_KEY": "ambient-key", "OPENAI_ORG_ID": "ambient-org",
                   "OPENAI_PROJECT_ID": "ambient-project", "OPENAI_BASE_URL": "https://other.invalid/v1",
                   "OPENAI_CUSTOM_HEADERS": "X-Secret: ambient-secret\nAuthorization: Bearer ambient"}
        with patch.dict(os.environ, ambient):
            for route in self.routes:
                for stream, response in zip((False, True), responses):
                    with self.subTest(route=route["provider"], stream=stream), ProtocolDouble([response]) as server:
                        result = self.execute(server, route, stream=stream, temperature=0.25, max_output_tokens=128,
                                              constraints=("streaming" if stream else "non_streaming",))
                        self.assertEqual(result["status"], "completed", result)
                        self.assertEqual(result["transport_urls"], [route["custom_endpoint"] + "/chat/completions"])
                        self.assertEqual(len(server.requests), 1)
                        self.check_wire(server.requests[0], route, stream, result["credential_resolved"])
                        self.check_result(result, route, stream)

    def check_wire(self, wire, route, stream, resolved):
        self.assertEqual(wire.body["model"], route["model"])
        self.assertEqual(wire.body["messages"], [{"role": "user", "content": "hello double"}])
        self.assertIs(wire.body.get("stream", False), stream)
        self.assertEqual(wire.body["temperature"], 0.25)
        self.assertEqual(wire.body["max_completion_tokens"], 128)
        self.assertNotIn("ambient", repr(wire.headers))
        if route["provider"] == "ollama":
            self.assertFalse(resolved)
            self.assertNotIn("authorization", wire.headers)
            self.assertNotIn("include_reasoning", wire.body)
            if route["model"].startswith("qwen3.5:"):
                self.assertEqual(wire.body["reasoning_effort"], "none")
            else:
                self.assertNotIn("reasoning_effort", wire.body)
        else:
            self.assertTrue(resolved)
            self.assertEqual(wire.headers["authorization"], "Bearer synthetic-groq-key")
            self.assertIs(wire.body["include_reasoning"], False)

    def check_result(self, result, route, stream):
        self.assertEqual(result["requested_provider"], route["provider"])
        self.assertEqual(result["requested_model"], route["model"])
        self.assertEqual(result["reported_model"], "reported-model")
        self.assertEqual(result["response_id"], "response-1")
        self.assertEqual(result["content"], "hello")
        self.assertIsNone(result["cost"])
        self.assertEqual(result["attempt_count"], 1)
        attempt = result["attempts"][0]
        self.assertEqual(attempt["reported_model"], "reported-model")
        self.assertEqual((attempt["input_tokens"], attempt["output_tokens"]), (3, 2))
        self.assertFalse(result["cleanup_incomplete"])
        if stream:
            self.assertEqual(result["content_deltas"], ["hel", "lo"])
            self.assertTrue(result["terminal_matches_result"])


if __name__ == "__main__":
    unittest.main()
