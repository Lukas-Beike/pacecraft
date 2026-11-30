from __future__ import annotations

import base64
import json
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlparse

from backend.errors import AppError
from backend.nutrition.photo import NutritionPhotoExtractionService
from backend.nutrition.web_search import NutritionWebSearchService
from backend.providers import http as provider_http
from backend.providers import (
    model_wiring,
    openai_requests,
    openai_responses_adapter,
    openai_stream,
)
from backend.providers.model_seam import ModelRequest, ModelTurn
from backend.providers.model_wiring import CLAUDE_MODELS_KEY, build_model_transport


class ModelTransportWiringTests(unittest.TestCase):
    def make_services(self, **overrides):
        config = SimpleNamespace(
            openai_api_key="openai-test-key",
            openai_base_url="https://openai.example.invalid/v1",
            anthropic_api_key="anthropic-test-key",
            anthropic_base_url="https://claude.example.invalid",
        )
        vars(config).update(overrides)
        self.values = {}
        self.thinking = Mock(return_value="high")
        self.config = Mock(return_value=config)
        self.http = Mock(return_value=Mock(name="provider_http_client"))
        self.state = Mock(return_value=Mock(name="provider_state"))
        return build_model_transport(
            config=self.config,
            selected_thinking_level=self.thinking,
            service_tier=Mock(return_value=None),
            http_client=self.http,
            provider_state=self.state,
            read_value=self.values.get,
            write_value=self.values.__setitem__,
            logger=Mock(name="logger"),
            diagnostic_capture=Mock(name="diagnostics"),
            app_version="test-version",
        )

    def test_building_resolves_no_owner(self):
        self.make_services()
        for owner in (self.config, self.thinking, self.http, self.state):
            owner.assert_not_called()

    def test_openai_adapter_resolves_active_config_and_shared_owners_per_call(self):
        services = self.make_services()
        with patch.object(
            openai_requests, "OpenAIResponsesClient", return_value="client"
        ) as factory:
            self.assertEqual(services.openai_responses_client(), "client")

        self.config.assert_called_once()
        self.thinking.assert_not_called()
        self.http.assert_called_once()
        self.state.assert_called_once()
        self.assertEqual(factory.call_args.kwargs["api_key"], "openai-test-key")
        self.assertIs(factory.call_args.kwargs["thinking_level"], self.thinking)
        self.assertIs(factory.call_args.kwargs["http_client"], self.http.return_value)
        # A plain request keeps its own limit, apart from the streamed one.
        self.assertEqual(factory.call_args.kwargs["response_timeout_seconds"], 180)
        self.assertIs(
            factory.call_args.kwargs["provider_state"], self.state.return_value
        )

    def test_openai_models_use_the_responses_adapter(self):
        services = self.make_services()
        request = ModelRequest(model="gpt-6-luna", instructions="i", input="hello")
        openai = Mock()
        openai.complete.return_value = ModelTurn(text="OpenAI")
        stream = Mock()
        stream.stream.return_value = {"status": "completed"}
        with (
            patch.object(openai_requests, "OpenAIResponsesClient", return_value=openai),
            patch.object(openai_stream, "OpenAIStreamClient", return_value=stream),
            patch.object(model_wiring, "ClaudeMessagesClient") as claude_factory,
        ):
            self.assertEqual(services.complete(request), ModelTurn(text="OpenAI"))
            turn = services.stream(request, Mock(), cancel_event=None)
        openai.complete.assert_called_once_with(request)
        self.assertEqual(
            stream.stream.call_args.args[0],
            openai_responses_adapter.request_payload(request),
        )
        self.assertEqual(turn, ModelTurn(stop_reason="completed"))
        claude_factory.assert_not_called()

    def test_claude_families_resolve_their_model_without_an_openai_fallback(self):
        services = self.make_services()
        self.values[CLAUDE_MODELS_KEY] = json.dumps(
            {
                "newest": {"opus": "claude-opus-5-6"},
                "fetched_at": datetime.now(UTC).isoformat(),
            }
        )
        claude = Mock()
        claude.complete.return_value = ModelTurn(text="Claude")
        claude.stream.side_effect = AppError(
            503, "x", reason="provider_unavailable", upstream_status=529
        )
        openai = Mock()
        on_delta = Mock()
        with (
            patch.object(model_wiring, "ClaudeMessagesClient", return_value=claude),
            patch.object(openai_requests, "OpenAIResponsesClient", openai),
            patch.object(openai_stream, "OpenAIStreamClient", openai),
        ):
            turn = services.complete(ModelRequest(model="claude-opus", input="x"))
            with self.assertRaises(AppError):
                services.stream(ModelRequest(model="claude-opus"), on_delta)
        self.assertEqual(turn, ModelTurn(text="Claude"))
        self.assertEqual(claude.complete.call_args.args[0].model, "claude-opus-5-6")
        self.assertEqual(claude.stream.call_args.args[0].model, "claude-opus-5-6")
        self.assertIs(claude.stream.call_args.args[1], on_delta)
        # A failing Claude request never reaches OpenAI.
        self.assertEqual(openai.mock_calls, [])
        self.assertEqual(
            json.loads(self.values[CLAUDE_MODELS_KEY])["working"],
            {"opus": "claude-opus-5-6"},
        )

    def test_claude_client_uses_the_anthropic_configuration(self):
        services = self.make_services()
        with patch.object(provider_http, "MAX_EXTERNAL_RESPONSE_BYTES", 4096):
            client = services.claude_client()
        self.assertEqual(client.config.api_key, "anthropic-test-key")
        self.assertEqual(client.config.base_url, "https://claude.example.invalid")
        self.assertEqual(client.config.default_base_url, "https://api.anthropic.com")
        self.assertEqual(client.config.timeout_seconds, 600)
        self.assertEqual(client.config.max_response_bytes, 4096)

    def test_claude_models_are_one_resolver_over_the_stored_state(self):
        services = self.make_services()
        self.assertIs(services.claude_models(), services.claude_models())
        # An unreadable stored state reads as empty, not as an error.
        self.values[CLAUDE_MODELS_KEY] = "not json"
        self.assertIsNone(services.claude_models().status()["opus"]["rejected"])
        self.values[CLAUDE_MODELS_KEY] = json.dumps(
            {"newest": {"opus": "claude-opus-5-6"}}
        )
        self.assertEqual(
            services.claude_models().status()["opus"]["model"], "claude-opus-5-6"
        )

    def test_stream_opener_patch_targets_remain_at_provider_owners(self):
        services = self.make_services()
        opener = Mock(name="opener")
        with (
            patch.object(provider_http, "urlopen", opener),
            patch.object(
                openai_stream, "OpenAIStreamClient", return_value="openai-stream"
            ) as openai_factory,
        ):
            self.assertEqual(services.openai_stream_client(), "openai-stream")

        self.assertIs(openai_factory.call_args.kwargs["opener"], opener)
        self.assertEqual(openai_factory.call_args.args[0].timeout, 600)
        self.assertIs(openai_factory.call_args.args[2], self.thinking)

    def test_with_the_coach_off_only_the_purge_reaches_a_model_provider(self):
        # #4404: while the in-app Coach is off every model path is refused before a
        # request; the one provider call left is the confirmed purge's remote
        # conversation delete, which server.py builds over the inner transport.
        inner = self.make_services()
        off = model_wiring.coach_off_transport(inner)
        hosts: list[str] = []
        http = Mock(name="json_http")
        http.request.side_effect = lambda _method, url, **_kwargs: hosts.append(
            urlparse(url).hostname
        )
        self.http.return_value = http

        def opener(request, **_kwargs):
            hosts.append(urlparse(request.full_url).hostname)
            raise AssertionError("no stream may open")

        request = ModelRequest(model="gpt-6-luna", instructions="i", input="x")
        claude = ModelRequest(model="claude-opus", instructions="i", input="x")
        image = (
            "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
        )
        refused = {
            "complete": lambda: off.complete(request),
            "stream": lambda: off.stream(claude, lambda _text: None),
            "openai request": lambda: off.openai_responses_client().complete(request),
            "openai stream": lambda: off.openai_stream_client().stream({}, print),
            "claude": lambda: off.claude_client().complete(claude),
            "conversation": lambda: off.openai_responses_client().create_conversation(
                {}
            ),
            "label photo": lambda: NutritionPhotoExtractionService(
                selected_model=lambda: "gpt-6-luna", complete=off.complete
            ).extract(image),
        }
        with patch.object(provider_http, "urlopen", opener):
            for name, call in refused.items():
                with self.subTest(name), self.assertRaises(AppError) as raised:
                    call()
                self.assertEqual(
                    (raised.exception.status, raised.exception.reason),
                    (409, "coach_off"),
                )
            search = NutritionWebSearchService(
                selected_model=lambda: "gpt-6-luna", complete=off.complete
            ).search([{"name": "Haferflocken", "missing_fields": ["fiber_g"]}])
            self.assertEqual(search["status"], "unavailable")
            self.assertEqual(hosts, [])
            self.assertTrue(inner.openai_responses_client().delete_conversation("c1"))
        self.assertEqual(hosts, ["openai.example.invalid"])
        # The stored Claude model state is still read without a request.
        self.assertIn("opus", off.claude_models().status())


if __name__ == "__main__":
    unittest.main()
