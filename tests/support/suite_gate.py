"""Release-suite result checks; optional Qwen qualification has its own gate."""
import unittest

_PREFIX = 'test_qwen35_counter.Qwen35CounterTests.'
_TOKENIZER_REASON = 'requires the pinned tokenizer artifact and package'
_TEMPLATE_REASON = 'requires the pinned tokenizer and template artifacts'
OPTIONAL_QUALIFICATION_SKIPS = {
    **{_PREFIX + name: _TOKENIZER_REASON for name in (
        'test_concurrent_counts_keep_decomposed_text_unnormalized',
        'test_decomposed_text_preserves_ollama_tokenization',
        'test_mismatch_or_excessive_requested_context_never_dispatches',
        'test_pinned_counter_counts_and_rejects_unsupported_messages',
        'test_real_counter_enforces_both_output_reservation_boundaries',
        'test_runtime_change_during_count_becomes_unavailable',
        'test_unicode_system_and_user_messages_are_counted',
        'test_unicode_whitespace_and_conversation_admission',
    )},
    **{_PREFIX + name: _TEMPLATE_REASON for name in (
        'test_multiturn_unicode_count_matches_independent_template',
        'test_unicode_multiturn_enforces_both_output_reservation_boundaries',
    )},
}


def suite_succeeded(result):
    return (bool(result.testsRun) and result.wasSuccessful()
            and all(test.id() in OPTIONAL_QUALIFICATION_SKIPS
                    and OPTIONAL_QUALIFICATION_SKIPS[test.id()] == reason for test, reason in result.skipped))


def qualification_tests_present(identifiers):
    return OPTIONAL_QUALIFICATION_SKIPS.keys() <= set(identifiers)


def test_identifiers(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from test_identifiers(item)
        else:
            yield item.id()
