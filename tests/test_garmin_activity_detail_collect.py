from __future__ import annotations

import unittest
from typing import Any

from backend.providers.garmin import (
    ACTIVITY_DETAIL_MAX_CHART_POINTS,
    collect_garmin_activity_detail,
)

ID = "123456789"
SECRET = "SECRET-TOKEN-5150"


class FakeClient:
    """Records every SDK call; each part returns a stable synthetic payload."""

    def __init__(self, failing: set[str] | None = None) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.failing = failing or set()

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((name, args, kwargs))
        if name in self.failing:
            raise RuntimeError(f"upstream {SECRET} rejected")
        return {"source": name}

    def get_activity_details(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("get_activity_details", *args, **kwargs)

    def get_activity_splits(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("get_activity_splits", *args, **kwargs)

    def get_activity_hr_in_timezones(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("get_activity_hr_in_timezones", *args, **kwargs)

    def get_activity_power_in_timezones(self, *args: Any, **kwargs: Any) -> Any:
        return self._call("get_activity_power_in_timezones", *args, **kwargs)


def _redact(text: str) -> str:
    return text.replace(SECRET, "[redacted]")


class RecordingExternalCall:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def __call__(self, provider: str, capability: str, fetch: Any, details: Any) -> Any:
        self.calls.append((provider, capability, details))
        return fetch()


class GarminActivityDetailCollectTests(unittest.TestCase):
    def _collect(self, client: FakeClient, **kwargs: Any) -> dict[str, Any]:
        external = kwargs.pop("external_call", RecordingExternalCall())
        return collect_garmin_activity_detail(
            client,
            ID,
            external_call=external,
            redact=_redact,
            **kwargs,
        )

    def test_all_parts_are_collected_without_errors(self):
        client = FakeClient()

        payload = self._collect(client)

        self.assertEqual(payload["activity_id"], ID)
        self.assertNotIn("errors", payload)
        self.assertEqual(payload["details"], {"source": "get_activity_details"})
        self.assertEqual(payload["splits"], {"source": "get_activity_splits"})
        self.assertEqual(
            payload["hr_zones"], {"source": "get_activity_hr_in_timezones"}
        )
        self.assertEqual(
            payload["power_zones"], {"source": "get_activity_power_in_timezones"}
        )
        self.assertEqual(
            [name for name, _args, _kwargs in client.calls],
            [
                "get_activity_details",
                "get_activity_splits",
                "get_activity_hr_in_timezones",
                "get_activity_power_in_timezones",
            ],
        )

    def test_details_call_requests_bounded_chart_points(self):
        client = FakeClient()

        self._collect(client)

        name, args, kwargs = client.calls[0]
        self.assertEqual(name, "get_activity_details")
        self.assertEqual(args, (ID,))
        self.assertEqual(kwargs, {"maxchart": ACTIVITY_DETAIL_MAX_CHART_POINTS})
        self.assertEqual(ACTIVITY_DETAIL_MAX_CHART_POINTS, 2000)

    def test_every_part_routes_through_external_call_with_capability_key(self):
        client = FakeClient()
        external = RecordingExternalCall()

        self._collect(client, external_call=external)

        self.assertEqual(
            external.calls,
            [
                ("garmin", "activity_details", {"activity_id": ID}),
                ("garmin", "activity_splits", {"activity_id": ID}),
                ("garmin", "activity_hr_zones", {"activity_id": ID}),
                ("garmin", "activity_power_zones", {"activity_id": ID}),
            ],
        )

    def test_one_failing_part_keeps_others_and_records_redacted_error(self):
        client = FakeClient(failing={"get_activity_splits"})
        warnings: list[tuple[str, str]] = []

        payload = self._collect(
            client,
            warn=lambda source, message, exc: warnings.append((source, message)),
        )

        self.assertNotIn("splits", payload)
        self.assertEqual(payload["details"], {"source": "get_activity_details"})
        self.assertEqual(
            payload["hr_zones"], {"source": "get_activity_hr_in_timezones"}
        )
        self.assertEqual(
            payload["power_zones"], {"source": "get_activity_power_in_timezones"}
        )
        self.assertEqual(
            payload["errors"],
            [
                {
                    "source": "activity_splits",
                    "message": "upstream [redacted] rejected",
                }
            ],
        )
        self.assertEqual(
            warnings, [("activity_splits", "upstream [redacted] rejected")]
        )
        self.assertNotIn(SECRET, repr(payload))

    def test_failure_callbacks_receive_capability_names(self):
        client = FakeClient(failing={"get_activity_details"})
        successes: list[str] = []
        failures: list[tuple[str, type[BaseException]]] = []

        self._collect(
            client,
            capability_success=successes.append,
            capability_failure=lambda capability, exc: failures.append(
                (capability, type(exc))
            ),
        )

        self.assertEqual(
            successes,
            ["activity_splits", "activity_hr_zones", "activity_power_zones"],
        )
        self.assertEqual(failures, [("activity_details", RuntimeError)])

    def test_paused_capability_skips_its_call(self):
        client = FakeClient()
        external = RecordingExternalCall()

        payload = self._collect(
            client,
            external_call=external,
            capability_allowed=lambda capability: capability != "activity_hr_zones",
        )

        self.assertNotIn("hr_zones", payload)
        self.assertNotIn("errors", payload)
        self.assertEqual(payload["skipped"], ["activity_hr_zones"])
        self.assertNotIn("get_activity_hr_in_timezones", [c[0] for c in client.calls])
        self.assertNotIn(
            "activity_hr_zones", [capability for _p, capability, _d in external.calls]
        )
        self.assertEqual(len(client.calls), 3)

    def test_paused_sdk_parts_skip_only_themselves(self):
        client = FakeClient()
        sdk_parts = {"activity_splits", "activity_hr_zones", "activity_power_zones"}

        payload = self._collect(
            client, capability_allowed=lambda name: name not in sdk_parts
        )

        self.assertEqual(payload["details"], {"source": "get_activity_details"})
        self.assertEqual(
            payload["skipped"],
            ["activity_splits", "activity_hr_zones", "activity_power_zones"],
        )
        self.assertEqual([call[0] for call in client.calls], ["get_activity_details"])

    def test_all_parts_paused_returns_only_the_skipped_parts(self):
        client = FakeClient()

        payload = self._collect(client, capability_allowed=lambda _capability: False)

        self.assertEqual(
            payload,
            {
                "activity_id": ID,
                "skipped": [
                    "activity_details",
                    "activity_splits",
                    "activity_hr_zones",
                    "activity_power_zones",
                ],
            },
        )
        self.assertEqual(client.calls, [])

    def test_every_part_failing_keeps_all_errors_in_order(self):
        client = FakeClient(
            failing={
                "get_activity_details",
                "get_activity_splits",
                "get_activity_hr_in_timezones",
                "get_activity_power_in_timezones",
            }
        )

        payload = self._collect(client)

        self.assertEqual(
            [error["source"] for error in payload["errors"]],
            [
                "activity_details",
                "activity_splits",
                "activity_hr_zones",
                "activity_power_zones",
            ],
        )
        for key in ("details", "splits", "hr_zones", "power_zones"):
            self.assertNotIn(key, payload)
        self.assertNotIn(SECRET, repr(payload))

    def test_sdk_parts_are_asked_only_when_requested_and_served(self):
        client = SdkPartsClient()

        self.assertEqual(set(self._collect(client)) & set(SDK_PART_CALLS), set())
        self.assertEqual(
            [call for call, *_rest in client.calls if not call.startswith("get_")], []
        )
        client.calls.clear()
        payload = self._collect(
            client, sdk_parts=("time_in_gear", "stamina_zones", "connect_iq_fields")
        )

        self.assertEqual(payload["time_in_gear"], [{"gear": "time_in_gear"}])
        # Both metrics of the stamina zones are one part.
        self.assertEqual(
            payload["stamina_zones"],
            {
                "speed": [{"gear": "stamina:speed"}],
                "power": [{"gear": "stamina:power"}],
            },
        )
        self.assertEqual(payload["connect_iq_fields"], [{"gear": "connect_iq_fields"}])
        self.assertEqual(
            [call for call, *_rest in client.calls if not call.startswith("get_")],
            ["time_in_gear", "stamina:speed", "stamina:power", "connect_iq_fields"],
        )
        # A transport without the methods (no SDK login) leaves the parts out.
        plain = self._collect(FakeClient(), sdk_parts=("time_in_gear",))
        self.assertNotIn("time_in_gear", plain)
        self.assertNotIn("errors", plain)

    def test_a_failed_or_paused_sdk_part_never_makes_the_detail_incomplete(self):
        client = SdkPartsClient(failing={"time_in_gear", "stamina:power"})

        payload = self._collect(
            client,
            sdk_parts=("time_in_gear", "stamina_zones", "connect_iq_fields"),
            capability_allowed=lambda capability: (
                capability != "activity_connect_iq_fields"
            ),
        )

        # Neither the failures nor the pause appear as an error or a skipped part.
        self.assertNotIn("errors", payload)
        self.assertNotIn("skipped", payload)
        self.assertNotIn("time_in_gear", payload)
        self.assertNotIn("stamina_zones", payload)
        self.assertNotIn("connect_iq_fields", payload)
        self.assertEqual(payload["details"], {"source": "get_activity_details"})
        self.assertNotIn(SECRET, repr(payload))

    def test_a_missing_stamina_metric_keeps_the_other_answer(self):
        client = SdkPartsClient(failing={"stamina:power"}, missing=True)

        payload = self._collect(client, sdk_parts=("stamina_zones",))

        self.assertEqual(
            payload["stamina_zones"],
            {"speed": [{"gear": "stamina:speed"}], "power": None},
        )
        self.assertNotIn("errors", payload)

    def test_a_rate_limited_sdk_part_still_stops_the_fetch(self):
        client = SdkPartsClient(failing={"connect_iq_fields"}, limited=True)

        payload = self._collect(client, sdk_parts=("connect_iq_fields",))

        self.assertEqual(
            [(error["source"], error["error_code"]) for error in payload["errors"]],
            [("activity_connect_iq_fields", "rate_limited")],
        )


SDK_PART_CALLS = ("time_in_gear", "stamina_zones", "connect_iq_fields")


class RateLimitedError(Exception):
    status = 429


class NotFoundError(Exception):
    status = 404


class SdkPartsClient(FakeClient):
    """The three SDK-only activity reads of #4801 with synthetic answers."""

    def __init__(
        self,
        failing: set[str] | None = None,
        limited: bool = False,
        missing: bool = False,
    ) -> None:
        super().__init__(failing)
        self.limited = limited
        self.missing = missing

    def _part(self, name: str, *args: Any) -> Any:
        self.calls.append((name, args, {}))
        if name in self.failing:
            error: type[Exception] = RateLimitedError if self.limited else RuntimeError
            if self.missing:
                error = NotFoundError
            raise error(f"upstream {SECRET} rejected")
        return [{"gear": name}]

    def get_activity_time_in_gear(self, activity_id: str) -> Any:
        return self._part("time_in_gear", activity_id)

    def get_activity_stamina_time_in_zones(
        self, activity_id: str, metric: str = "speed"
    ) -> Any:
        return self._part(f"stamina:{metric}", activity_id)

    def get_activity_connect_iq_fields(self, activity_id: str) -> Any:
        return self._part("connect_iq_fields", activity_id)


if __name__ == "__main__":
    unittest.main()
