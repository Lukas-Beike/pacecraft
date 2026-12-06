"""Server integration tests for providers."""

import json
import unittest
from dataclasses import replace
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import quote

from server_test_support import ServerTestCase, server

from backend.errors import AppError
from backend.providers import calendar as calendar_provider
from backend.providers import http as provider_http
from backend.sync import freshness as sync_freshness
from backend.sync import garmin as garmin_sync
from backend.sync import garmin_service
from backend.sync import observation as sync_observation


class ServerProvidersTests(ServerTestCase):
    def test_morning_recovery_service_is_shared_and_recomposed_for_config(self):
        original = server.morning_body_battery_service()
        self.assertIs(original, server.morning_body_battery_service())

        updated_config = replace(
            server.CONFIG_HOLDER.value, garmin_email="updated-test@example.invalid"
        )
        with patch.object(server.CONFIG_HOLDER, "value", updated_config):
            updated = server.morning_body_battery_service()
            self.assertIsNot(updated, original)
            self.assertIs(updated, server.morning_body_battery_service())

        self.assertIsNot(server.morning_body_battery_service(), updated)

    def test_persisted_job_is_revalidated_before_provider_dispatch(self):
        with (
            patch.object(garmin_service.GarminSyncService, "sync") as sync,
            self.assertRaises(AppError) as raised,
        ):
            server.SYNC_JOB_EXECUTION.executor().execute(
                {
                    "id": "unsupported-job",
                    "provider": "garmin",
                    "type": "removed_job_type",
                    "payload": "{}",
                }
            )
        self.assertEqual(raised.exception.reason, "invalid_job_request")
        sync.assert_not_called()

    def test_garmin_capability_breaker_pauses_repeated_same_error(self):
        error = AppError(429, "provider limited", reason="rate_limited")
        service = server.GARMIN_ASSEMBLY.sync_state_service()
        for _ in range(garmin_sync.GARMIN_CAPABILITY_FAILURE_LIMIT):
            service.record_capability_failure("body_battery", error)
        self.assertFalse(service.capability_allowed("body_battery"))
        state = service.capability_state("body_battery")
        self.assertEqual(state["count"], garmin_sync.GARMIN_CAPABILITY_FAILURE_LIMIT)
        self.assertEqual(state["error_class"], "rate_limited")
        service.record_capability_success("body_battery")
        self.assertTrue(service.capability_allowed("body_battery"))

    def test_diagnostics_redact_credentials_from_logs(self):
        server.observability.configure_logging(
            server.LOGGER, server.DATA_DIR, server.LOG_PATH, server.REDACTOR
        )
        server.LOGGER.error("failed request with sk-test-secret-value")
        for handler in server.LOGGER.handlers:
            handler.flush()
        report_text = json.dumps(server.DIAGNOSTICS.report_service().report())
        self.assertNotIn("sk-test-secret-value", report_text)
        self.assertIn("logs", server.DIAGNOSTICS.report_service().report())
        self.assertNotIn("openai", server.DIAGNOSTICS.report_service().report())

    def test_redaction_covers_garmin_email_encoded_url_and_structural_credentials(self):
        email = "Athlete.Redaction@example.invalid"
        calendar_url = "https://calendar.example.invalid/private/FeedSecret-9aB7cD2eF4gH6iJ8kL0mN.ics?accessToken=calendar-query-secret"
        config = replace(
            server.CONFIG_HOLDER.value,
            garmin_email=email,
            calendar_ical_url=calendar_url,
        )
        userinfo_url = "https://calendar-user:calendar-password@calendar.example.invalid/family.ics"
        token_url = "https://calendar.example.invalid/feed.ics?provider=family&ACCESS-TOKEN=query-secret"
        long_path_url = "https://calendar.example.invalid/public/9aB7cD2eF4gH6iJ8kL0mN2pQ4rS6tU8vW0xY.ics"
        with patch.object(server.CONFIG_HOLDER, "value", config):
            samples = " | ".join(
                (
                    email,
                    email.casefold(),
                    quote(email, safe=""),
                    calendar_url,
                    quote(calendar_url, safe=""),
                    userinfo_url,
                    token_url,
                    long_path_url,
                )
            )
            redacted = server.REDACTOR.redact_text(samples)
        for secret in (
            email,
            calendar_url,
            quote(email, safe=""),
            quote(calendar_url, safe=""),
            "calendar-password",
            "query-secret",
        ):
            self.assertNotIn(secret.casefold(), redacted.casefold())
        self.assertIn("calendar.example.invalid", redacted)
        self.assertIn("[REDACTED_PATH]", redacted)
        self.assertNotIn("calendar-user", redacted)

    def test_provider_errors_are_classified_and_stored_diagnostics_are_redacted(self):
        email = "garmin.fake.person@example.invalid"
        calendar_url = "https://calendar.example.invalid/private/fake-calendar-token-1234567890.ics"
        config = replace(
            server.CONFIG_HOLDER.value,
            garmin_email=email,
            calendar_ical_url=calendar_url,
        )
        with patch.object(server.CONFIG_HOLDER, "value", config):
            with self.assertRaises(AppError) as sdk_error:
                provider_http.external_call(
                    "garmin",
                    "login",
                    lambda: (_ for _ in ()).throw(RuntimeError(f"login {email}")),
                    logger=server.LOGGER,
                    diagnostic_capture=server.DIAGNOSTIC_CAPTURE,
                    operation_context=sync_observation.operation_context(),
                )
            self.assertEqual(sdk_error.exception.reason, "provider_client_error")
            self.assertNotIn(email, str(sdk_error.exception))

            with (
                patch.object(
                    calendar_provider,
                    "external_calendar_url",
                    return_value=calendar_url,
                ),
                patch.object(
                    calendar_provider,
                    "fetch_calendar_feed",
                    side_effect=RuntimeError(f"calendar request failed for {email}"),
                ),
                self.assertRaises(AppError) as calendar_error,
            ):
                server.EXTERNAL_CALENDAR.sync_service().sync("test")
            self.assertEqual(calendar_error.exception.reason, "provider_client_error")
            self.assertNotIn(email, str(calendar_error.exception))

            server.key_value_service().set(
                "last_garmin_error",
                json.dumps([{"source": "login", "message": f"{email} {calendar_url}"}]),
            )
            state = server.GARMIN_ASSEMBLY.projection_service().public_state()
            report = json.dumps(
                server.DIAGNOSTICS.report_service().report(),
                ensure_ascii=False,
            )
        self.assertNotIn(email, json.dumps(state, ensure_ascii=False))
        self.assertNotIn(calendar_url, report)
        self.assertIn("calendar.example.invalid", report)

    def test_http_provider_error_api_text_is_safe_and_bodies_are_not_logged(self):
        email = "fake.garmin@example.invalid"
        calendar_url = "https://calendar.example.invalid/private/fake-calendar-token-1234567890.ics"
        config = replace(
            server.CONFIG_HOLDER.value,
            garmin_email=email,
            calendar_ical_url=calendar_url,
        )
        error_body = json.dumps(
            {"error": {"message": f"rejected {email} {calendar_url}"}}
        ).encode("utf-8")
        upstream_error = HTTPError(
            "https://intervals.icu/api/v1/athlete/0",
            422,
            "Unprocessable Entity",
            {},
            BytesIO(error_body),
        )
        server.observability.configure_logging(
            server.LOGGER, server.DATA_DIR, server.LOG_PATH, server.REDACTOR
        )
        with (
            patch.object(server.CONFIG_HOLDER, "value", config),
            patch.object(
                server.PROVIDER_TRANSPORT.json_http_client(),
                "opener",
                side_effect=upstream_error,
            ),
            self.assertRaises(AppError) as raised,
        ):
            server.PROVIDER_TRANSPORT.json_http_client().request(
                "GET", "https://intervals.icu/api/v1/athlete/0", service="intervals"
            )
        self.assertEqual(raised.exception.reason, "provider_http_error")
        self.assertNotIn(email, raised.exception.message)
        self.assertNotIn(calendar_url, raised.exception.message)

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return b'{"body_marker":"do-not-log-response-body"}'

        with patch.object(
            server.PROVIDER_TRANSPORT.json_http_client(),
            "opener",
            return_value=FakeResponse(),
        ):
            server.PROVIDER_TRANSPORT.json_http_client().request(
                "POST",
                "https://intervals.icu/api/v1/athlete/0",
                payload={"body_marker": "do-not-log-request-body"},
                service="intervals",
            )
        for handler in server.LOGGER.handlers:
            handler.flush()
        log_text = json.dumps(
            server.DIAGNOSTICS.recent_log_entries_service().list(),
            ensure_ascii=False,
        )
        self.assertNotIn("do-not-log-request-body", log_text)
        self.assertNotIn("do-not-log-response-body", log_text)

    def test_diagnostic_capture_omits_provider_content_and_removes_credentials(self):
        self.assertTrue(server.DIAGNOSTIC_CAPTURE.status()["active"])
        response = {
            "bodyBattery": 82,
            "access_token": "must-never-appear",
            "nested": {
                "sessionId": "must-also-never-appear",
                "athlete_note": "synthetic athlete note",
            },
        }
        provider_http.external_call(
            "garmin",
            "body_battery",
            lambda: response,
            logger=server.LOGGER,
            diagnostic_capture=server.DIAGNOSTIC_CAPTURE,
            operation_context=sync_observation.operation_context(),
        )
        report = server.DIAGNOSTICS.report_service().report()
        report_text = json.dumps(report, ensure_ascii=False)
        self.assertIn("bodyBattery", report_text)
        self.assertNotIn("synthetic athlete note", report_text)
        self.assertNotIn("must-never-appear", report_text)
        self.assertNotIn("must-also-never-appear", report_text)
        entries = server.DIAGNOSTIC_CAPTURE.entries()
        self.assertTrue(entries)
        response_capture = entries[-1]["details"]["response"]
        self.assertIn("shape", response_capture)
        self.assertNotIn("synthetic athlete note", json.dumps(response_capture))

        provider_http.external_call(
            "garmin",
            "body_battery",
            lambda: {"new_marker": "synthetic provider response"},
            logger=server.LOGGER,
            diagnostic_capture=server.DIAGNOSTIC_CAPTURE,
            operation_context=sync_observation.operation_context(),
        )
        self.assertNotIn(
            "synthetic provider response",
            json.dumps(
                server.DIAGNOSTICS.report_service().report(),
                ensure_ascii=False,
            ),
        )

    def test_upstream_network_failures_are_structured_in_diagnostics(self):
        server.observability.configure_logging(
            server.LOGGER, server.DATA_DIR, server.LOG_PATH, server.REDACTOR
        )
        with (
            patch.object(
                server.PROVIDER_TRANSPORT.json_http_client(),
                "opener",
                side_effect=URLError("offline"),
            ),
            self.assertRaises(AppError),
        ):
            server.PROVIDER_TRANSPORT.json_http_client().request(
                "GET", "https://intervals.icu/api/v1/athlete/0"
            )
        for handler in server.LOGGER.handlers:
            handler.flush()
        entries = server.DIAGNOSTICS.recent_log_entries_service().list()
        self.assertTrue(
            any(entry.get("event") == "upstream_network_error" for entry in entries)
        )

    def test_external_http_calls_log_start_and_completion_without_payload(self):
        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"activities": [1, 2]}'

        server.observability.configure_logging(
            server.LOGGER, server.DATA_DIR, server.LOG_PATH, server.REDACTOR
        )
        with patch.object(
            server.PROVIDER_TRANSPORT.json_http_client(),
            "opener",
            return_value=FakeResponse(),
        ):
            result = server.PROVIDER_TRANSPORT.json_http_client().request(
                "GET",
                "https://intervals.icu/api/v1/athlete/0/activities?oldest=2026-08-01&newest=2026-08-29",
                service="intervals",
            )
        for handler in server.LOGGER.handlers:
            handler.flush()
        entries = server.DIAGNOSTICS.recent_log_entries_service().list()
        started = [
            entry
            for entry in entries
            if entry.get("event") == "external_request_started"
        ][-1]
        completed = [
            entry
            for entry in entries
            if entry.get("event") == "external_request_completed"
        ][-1]
        self.assertEqual(result["activities"], [1, 2])
        self.assertEqual(started["context"]["service"], "intervals")
        self.assertEqual(
            started["context"]["path"], "/api/v1/athlete/[REDACTED_PATH]/activities"
        )
        self.assertEqual(started["context"]["query_keys"], ["newest", "oldest"])
        self.assertEqual(completed["context"]["status"], 200)
        self.assertEqual(completed["context"]["result_fields"], 1)

    def test_provider_refresh_history_is_bounded_and_diagnostic_safe(self):
        for index in range(sync_freshness.PROVIDER_REFRESH_MAX_ROWS + 5):
            refresh_id = server.PROVIDER_SYNC.refresh_tracker().start(
                "garmin", "data", f"operation-{index}", "manual"
            )
            server.PROVIDER_SYNC.refresh_tracker().finish(
                refresh_id, "success", "complete"
            )
        with server.database_manager().unit_of_work() as db:
            count = db.execute(
                "SELECT COUNT(*) AS count FROM provider_refresh_history"
            ).fetchone()["count"]
        self.assertEqual(count, sync_freshness.PROVIDER_REFRESH_MAX_ROWS)
        report = server.DIAGNOSTICS.report_service().report()
        self.assertIn("provider_freshness", report)
        self.assertNotIn("operation-", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
