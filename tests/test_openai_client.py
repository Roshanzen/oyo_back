"""Unit tests for Phase 1 backend OpenAI configuration and client factory."""

from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from apps.ai.openai_client import (
    OpenAIConfigurationError,
    get_openai_client,
    get_openai_settings,
    is_openai_configured,
    reset_openai_client,
)


class OpenAIConfigAndClientTests(SimpleTestCase):
    def tearDown(self):
        reset_openai_client()
        super().tearDown()

    def test_settings_attributes_exist_in_django_settings(self):
        self.assertTrue(hasattr(settings, 'AI_PROVIDER'))
        self.assertTrue(hasattr(settings, 'OPENAI_API_KEY'))
        self.assertTrue(hasattr(settings, 'OPENAI_MODEL'))
        self.assertTrue(hasattr(settings, 'OPENAI_TIMEOUT_SECONDS'))
        self.assertTrue(hasattr(settings, 'OPENAI_MAX_OUTPUT_TOKENS'))
        self.assertTrue(hasattr(settings, 'OPENAI_MAX_TOOL_ROUNDS'))
        self.assertTrue(hasattr(settings, 'OPENAI_MAX_HISTORY_MESSAGES'))
        self.assertTrue(hasattr(settings, 'OPENAI_MAX_RETRIES'))
        self.assertIn('ai_chat', settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES'])

    @override_settings(
        AI_PROVIDER='openai',
        OPENAI_API_KEY='',
        OPENAI_MODEL='gpt-4.1-mini',
        OPENAI_TIMEOUT_SECONDS=30.0,
        OPENAI_MAX_OUTPUT_TOKENS=800,
        OPENAI_MAX_TOOL_ROUNDS=5,
        OPENAI_MAX_HISTORY_MESSAGES=12,
        OPENAI_MAX_RETRIES=2,
    )
    def test_missing_api_key_is_rejected(self):
        cfg = get_openai_settings()
        self.assertEqual(cfg.model, 'gpt-4.1-mini')
        self.assertFalse(is_openai_configured(cfg))
        with self.assertRaises(OpenAIConfigurationError):
            get_openai_client()

    @override_settings(AI_PROVIDER='openai', OPENAI_API_KEY='your_openai_api_key_here')
    def test_placeholder_api_key_is_rejected(self):
        self.assertFalse(is_openai_configured())
        with self.assertRaises(OpenAIConfigurationError):
            get_openai_client()

    @override_settings(AI_PROVIDER='gemini', OPENAI_API_KEY='sk-test-1234567890')
    def test_non_openai_provider_is_rejected(self):
        self.assertFalse(is_openai_configured())
        with self.assertRaises(OpenAIConfigurationError):
            get_openai_client()

    @override_settings(
        AI_PROVIDER='openai',
        OPENAI_API_KEY='sk-test-valid-key-123',
        OPENAI_MODEL='gpt-4.1',
        OPENAI_TIMEOUT_SECONDS=45.0,
        OPENAI_MAX_OUTPUT_TOKENS=1000,
        OPENAI_MAX_TOOL_ROUNDS=4,
        OPENAI_MAX_HISTORY_MESSAGES=10,
        OPENAI_MAX_RETRIES=3,
    )
    @patch('apps.ai.openai_client.OpenAI')
    def test_client_instantiation_uses_settings_and_caches(self, mock_openai_cls):
        cfg = get_openai_settings()
        self.assertTrue(is_openai_configured(cfg))
        self.assertEqual(cfg.model, 'gpt-4.1')
        self.assertEqual(cfg.timeout_seconds, 45.0)
        self.assertEqual(cfg.max_output_tokens, 1000)
        self.assertEqual(cfg.max_tool_rounds, 4)
        self.assertEqual(cfg.max_history_messages, 10)
        self.assertEqual(cfg.max_retries, 3)

        client1 = get_openai_client()
        client2 = get_openai_client()

        self.assertIs(client1, client2)
        mock_openai_cls.assert_called_once_with(
            api_key='sk-test-valid-key-123',
            timeout=45.0,
            max_retries=3,
        )

        reset_openai_client()
        get_openai_client()
        self.assertEqual(mock_openai_cls.call_count, 2)

    @override_settings(
        AI_PROVIDER='openai',
        OPENAI_API_KEY='sk-test-real-sdk-shape-123',
        OPENAI_TIMEOUT_SECONDS=15.0,
        OPENAI_MAX_RETRIES=1,
    )
    def test_real_openai_sdk_client_exposes_responses_api(self):
        client = get_openai_client(force_refresh=True)
        self.assertTrue(hasattr(client, 'responses'))
        self.assertTrue(callable(client.responses.create))
