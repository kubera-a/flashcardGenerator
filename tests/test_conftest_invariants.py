"""
Invariant tests for `tests/conftest.py` autouse fixtures.

These exist to catch silent failures in cross-cutting test setup. Pytest
fixtures that swap module attributes at test-collection time are easy to
get subtly wrong — a typo in the patch target, an import-order change in
the module under test, or a refactor that moves the attribute to a
different module — all produce tests that pass for the wrong reason.

This file is intentionally tiny: one test per invariant, with the assertion
expressing the contract directly.
"""

from __future__ import annotations


def test_set_test_api_keys_patches_both_name_paths():
    """The autouse `set_test_api_keys` fixture must redirect BOTH
    `config.settings.OPENAI_API_KEY` and `modules.llm_interface.OPENAI_API_KEY`
    (and the Anthropic equivalents) to the test sentinel value.

    `modules.llm_interface` does `from config.settings import OPENAI_API_KEY`
    at import time, which copies the value into its own namespace. Patching
    only one location leaves the other binding stale. If a future refactor
    of `LLMInterface.__init__` changes which name path it reads, this test
    fails loudly — the rest of the suite stays green and the failure points
    directly at the conftest fixture instead of cascading into every LLM
    test.

    This test does NOT request the `set_test_api_keys` fixture explicitly
    because it's autouse — it's already applied to every test in the suite.
    """
    import config.settings
    import modules.llm_interface as _llm_mod

    assert config.settings.OPENAI_API_KEY == "test-openai-key"
    assert config.settings.ANTHROPIC_API_KEY == "test-anthropic-key"
    assert _llm_mod.OPENAI_API_KEY == "test-openai-key"
    assert _llm_mod.ANTHROPIC_API_KEY == "test-anthropic-key"
