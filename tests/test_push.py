"""Web Push: RFC 8291/8292 transport, subscriptions, once-only delivery and checks (#3914)."""

from __future__ import annotations

import json
import sqlite3
import unittest
from datetime import UTC, date, datetime, timedelta
from typing import Any

from support import FakeManager, dispatch_route

from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.http_api.push import PushRoutes
from backend.provider_credentials import (
    CREDENTIAL_KV_KEYS,
    PUSH_SECRET_KEYS,
    PUSH_SUBSCRIPTIONS_KEY,
)
from backend.push import web_push
from backend.push.checks import PushChecks
from backend.push.events import mcp_digest_event
from backend.push.service import (
    MCP_ACTION,
    TYPES,
    Notification,
    PushService,
    diagnostics,
    mcp_action,
)

# RFC 8291 Appendix A: the worked example of one encrypted push message.
RFC_PLAINTEXT = b"When I grow up, I want to be a watermelon"
RFC_SENDER_PRIVATE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"
RFC_RECEIVER_PUBLIC = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
RFC_AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
RFC_SALT = "DGv6ra1nlYgDCS1FRnbzlw"
RFC_BODY = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
    "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
)
ENDPOINT = "https://fcm.googleapis.com/fcm/send/fake-device"
NOT_A_POINT = web_push.b64url(bytes([4]) + bytes([1]) * 64)
SUBSCRIPTION = {
    "endpoint": ENDPOINT,
    "keys": {"p256dh": RFC_RECEIVER_PUBLIC, "auth": RFC_AUTH},
}
NOW = datetime(2026, 11, 22, 10, 0, tzinfo=UTC)
# 80.6 % of a threshold HR of 160 is 129 bpm.
EASY_RUN = {
    "date": "2026-11-22",
    "name": "Lockerer Dauerlauf",
    "sport": "run",
    "duration_minutes": 45,
    "session_focus": "easy",
    "hr_cap": {"percent_lthr": 80.6, "low_percent_lthr": 65.0, "source": "measured"},
}
INTERVALS = {
    "name": "Schwelle",
    "sport": "run",
    "planned_duration_s": 3600,
    "session_focus": "threshold",
    "description": "Warmup\n- 15m Z1\n\nMain Set 5x\n- 4m Z4\n- 2m Z1\n\nCooldown\n- 10m Z1",
}


def _database() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(
        "CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);"
        "CREATE TABLE provider_refresh_history (id TEXT PRIMARY KEY, provider TEXT NOT NULL, "
        "area TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, "
        "error_code TEXT);"
        "CREATE TABLE competitions (id TEXT PRIMARY KEY, event_date TEXT NOT NULL);"
        "CREATE TABLE athlete_checkins (checkin_date TEXT PRIMARY KEY);"
        "CREATE TABLE planned_units (local_id TEXT PRIMARY KEY, payload TEXT NOT NULL);"
        "CREATE TABLE coach_commands (client_turn_id TEXT PRIMARY KEY, status TEXT);"
        "CREATE TABLE activity_sessions (activity_id TEXT PRIMARY KEY, "
        "primary_provider TEXT NOT NULL, state TEXT NOT NULL, "
        "started_at TEXT NOT NULL, created_at TEXT NOT NULL);"
        "CREATE TABLE observations (id INTEGER PRIMARY KEY, metric TEXT NOT NULL, "
        "observed_on TEXT NOT NULL, state TEXT NOT NULL);"
        "CREATE TABLE activity_records (provider TEXT NOT NULL, "
        "activity_id TEXT, sport TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'active', "
        "started_at TEXT);"
    )
    return connection


class Sender:
    """A mocked push service: records each delivery and answers ``status``."""

    def __init__(self, status: int = 201) -> None:
        self.status = status
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, subscription, message, private, *, ttl) -> int:
        self.sent.append((subscription["endpoint"], message))
        return self.status


def _service(case: Any, sender: Sender | None = None) -> PushService:
    case.connection = _database()
    case.key_values = KeyValueRepository(lambda: NOW.isoformat())
    case.sender = sender or Sender()
    case.clock = {"now": NOW}
    return PushService(
        lambda: FakeManager(case.connection),
        case.key_values,
        lambda: case.clock["now"],
        sender=case.sender,
    )


class WebPushTransportTests(unittest.TestCase):
    def test_payload_encryption_matches_the_rfc_8291_example(self):
        body = web_push.encrypt(
            RFC_PLAINTEXT,
            RFC_RECEIVER_PUBLIC,
            RFC_AUTH,
            sender_key=RFC_SENDER_PRIVATE,
            salt=web_push.unb64url(RFC_SALT),
        )
        self.assertEqual(web_push.b64url(body), RFC_BODY)

    def test_vapid_token_is_an_es256_jwt_for_the_endpoint_origin(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import (
            encode_dss_signature,
        )

        private = web_push.generate_private_key()
        header = web_push.vapid_authorization(ENDPOINT, private, NOW.timestamp())
        token, key = header.removeprefix("vapid t=").split(", k=")
        self.assertEqual(key, web_push.public_key(private))
        head, claims, signature = token.split(".")
        self.assertEqual(
            json.loads(web_push.unb64url(head)), {"typ": "JWT", "alg": "ES256"}
        )
        self.assertEqual(
            json.loads(web_push.unb64url(claims)),
            {
                "aud": "https://fcm.googleapis.com",
                "exp": int(NOW.timestamp()) + 43200,
                "sub": "mailto:push@pacecraft.invalid",
            },
        )
        raw = web_push.unb64url(signature)
        public = ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP256R1(), web_push.unb64url(key)
        )
        public.verify(
            encode_dss_signature(int.from_bytes(raw[:32]), int.from_bytes(raw[32:])),
            f"{head}.{claims}".encode(),
            ec.ECDSA(hashes.SHA256()),
        )

    def test_only_chrome_and_firefox_push_services_are_accepted(self):
        cases = {
            ENDPOINT: True,
            "https://updates.push.services.mozilla.com/wpush/v2/fake": True,
            "http://fcm.googleapis.com/fcm/send/x": False,
            "https://fcm.googleapis.com:8443/fcm/send/x": False,
            "https://web.push.apple.com/fake": False,
            "https://wns2-par02p.notify.windows.com/w/?token=x": False,
            "https://fcm.googleapis.com.evil.example/x": False,
            None: False,
        }
        for endpoint, accepted in cases.items():
            with self.subTest(endpoint=endpoint):
                self.assertIs(web_push.supported_endpoint(endpoint), accepted)

    def test_send_posts_the_encrypted_body_with_vapid_and_reports_the_status(self):
        requests = []

        class Response:
            status = 201

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        def opener(request, timeout):
            requests.append(request)
            return Response()

        status = web_push.send(
            {"endpoint": ENDPOINT, "p256dh": RFC_RECEIVER_PUBLIC, "auth": RFC_AUTH},
            {"title": "t"},
            web_push.generate_private_key(),
            ttl=60,
            opener=opener,
        )
        self.assertEqual(status, 201)
        (request,) = requests
        self.assertEqual(request.full_url, ENDPOINT)
        self.assertEqual(request.get_header("Content-encoding"), "aes128gcm")
        self.assertEqual(request.get_header("Ttl"), "60")
        self.assertTrue(request.get_header("Authorization").startswith("vapid t="))
        self.assertNotIn(b'"title"', request.data)


class PushServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = _service(self)

    def test_subscribe_stores_one_device_and_refuses_other_services(self):
        self.assertTrue(self.service.subscribe(SUBSCRIPTION)["subscribed"])
        self.service.subscribe(SUBSCRIPTION)
        stored = json.loads(
            self.key_values.get(self.connection, PUSH_SUBSCRIPTIONS_KEY)
        )
        self.assertEqual([item["endpoint"] for item in stored], [ENDPOINT])
        for payload, reason in (
            (
                {**SUBSCRIPTION, "endpoint": "https://web.push.apple.com/x"},
                "unsupported_push_endpoint",
            ),
            (
                {**SUBSCRIPTION, "keys": {"p256dh": "AAAA", "auth": RFC_AUTH}},
                "invalid_push_keys",
            ),
            (
                # 65 bytes, but no point on the curve.
                {**SUBSCRIPTION, "keys": {"p256dh": NOT_A_POINT, "auth": RFC_AUTH}},
                "invalid_push_keys",
            ),
            ([], "unsupported_push_endpoint"),
        ):
            with self.subTest(reason=reason), self.assertRaises(AppError) as raised:
                self.service.subscribe(payload)
            self.assertEqual(raised.exception.reason, reason)

    def test_a_repeated_subscription_keeps_when_the_device_first_subscribed(self):
        self.service.subscribe(SUBSCRIPTION)
        first = self.service.subscribed_since()
        self.clock["now"] = NOW + timedelta(days=3)
        self.service.subscribe(SUBSCRIPTION)
        self.assertEqual(self.service.subscribed_since(), first)

    def test_unsubscribe_removes_the_device(self):
        self.service.subscribe(SUBSCRIPTION)
        self.assertFalse(self.service.unsubscribe({"endpoint": ENDPOINT})["subscribed"])
        self.assertFalse(self.service.state()["subscribed"])

    def test_key_is_generated_once_and_kept_secret(self):
        first = self.service.prepare()["public_key"]
        self.assertEqual(self.service.prepare()["public_key"], first)
        self.assertEqual(len(web_push.unb64url(first)), 65)
        self.assertLessEqual(PUSH_SECRET_KEYS, CREDENTIAL_KV_KEYS)

    def test_each_event_is_sent_once_and_a_switched_off_type_never(self):
        event = Notification(
            "server_backup", "competition:c1:2026-11-25", "T", "B", "#plan/season"
        )
        self.assertFalse(self.service.notify(event))  # no device yet: not recorded
        self.service.subscribe(SUBSCRIPTION)
        self.assertTrue(self.service.notify(event))
        self.assertFalse(self.service.notify(event))
        self.assertEqual(
            self.sender.sent,
            [
                (
                    ENDPOINT,
                    {
                        "title": "T",
                        "body": "B",
                        "url": "#plan/season",
                        # One tag per event: two events never replace each other.
                        "tag": "competition:c1:2026-11-25",
                        "kind": "server_backup",
                    },
                )
            ],
        )
        self.service.set_preferences({"types": {"server_backup": False}})
        off = Notification(
            "server_backup", "competition:c2:2026-11-25", "T", "B", "#plan/season"
        )
        self.assertFalse(self.service.notify(off))
        self.service.set_preferences({"types": {"server_backup": True}})
        self.assertFalse(self.service.notify(off))  # handled while off: no replay
        self.assertEqual(len(self.sender.sent), 1)
        self.assertEqual(
            diagnostics(self.key_values, self.connection),
            {
                "subscriptions": 1,
                "per_type": {"server_backup": {"sent": 1, "failed": 0}},
            },
        )

    def test_the_evening_digest_names_the_days_mcp_removals_by_kind(self):
        # #4432: a push on a day with any MCP delete or archive, linking to the
        # MCP card with its revoke; keyed on the counts of the turns kept.
        today = date(2026, 9, 7)
        state = {
            "removed": {
                "day": "2026-09-07",
                "turns": {
                    "mcp-a": {"meal": 1, "meal_template": 1},
                    "mcp-b": {"meal": 1},
                },
            }
        }
        event = mcp_digest_event(state, today)
        assert event is not None
        self.assertEqual(event.type, MCP_ACTION)
        self.assertEqual(
            event.key, "mcp_action:digest:2026-09-07:meal:2,meal_template:1"
        )
        self.assertEqual(event.url, "#more/connections")
        self.assertEqual(
            event.body,
            "Über MCP heute: 2 Mahlzeiten gelöscht, 1 Mahlzeitvorlage gelöscht. "
            "Prüfen oder den Zugang widerrufen.",
        )
        for other in (
            {"removed": {**state["removed"], "day": "2026-09-06"}},
            {"removed": {"day": "2026-09-07", "turns": {}}},
            {"removed": {"day": "2026-09-07", "turns": {"mcp-a": {"meal": "1"}}}},
            {},
            None,
        ):
            with self.subTest(state=other):
                self.assertIsNone(mcp_digest_event(other, today))

    def test_the_mcp_action_push_has_no_switch_and_is_always_sent(self):
        # A full MCP credential's actions are told whatever the switches (#4402).
        self.service.subscribe(SUBSCRIPTION)
        self.service.set_preferences({"types": dict.fromkeys(TYPES, False)})
        self.assertNotIn(MCP_ACTION, self.service.state()["types"])
        event = mcp_action("bulk:c1", "Über MCP: Trainingsplan ersetzt")
        self.assertTrue(self.service.notify(event))
        self.assertFalse(self.service.notify(event))
        self.assertEqual(
            self.sender.sent[-1][1],
            {
                "title": "MCP",
                "body": "Über MCP: Trainingsplan ersetzt",
                "url": "#more/connections",
                "tag": "mcp_action:bulk:c1",
                "kind": MCP_ACTION,
            },
        )
        self.assertEqual(
            diagnostics(self.key_values, self.connection)["per_type"],
            {MCP_ACTION: {"sent": 1, "failed": 0}},
        )
        with self.assertRaises(AppError):
            self.service.set_preferences({"types": {MCP_ACTION: False}})

    def test_preferences_default_on_and_refuse_unknown_types(self):
        self.assertEqual(self.service.state()["types"], dict.fromkeys(TYPES, True))
        for payload in (
            {"types": {"unknown": True}},
            {"types": {"server_backup": 1}},
            {"types": {}},
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError):
                self.service.set_preferences(payload)

    def test_a_gone_subscription_is_removed_and_the_log_names_no_endpoint(self):
        self.sender.status = 410
        self.service.subscribe(SUBSCRIPTION)
        with self.assertLogs("intervals_coach", "WARNING") as logs:
            delivered = self.service.notify(
                Notification("server_backup", "k", "T", "B", "#plan")
            )
        self.assertFalse(delivered)
        self.assertFalse(self.service.state()["subscribed"])
        self.assertNotIn(
            "fcm.googleapis", "".join(logs.output) + repr(logs.records[0].__dict__)
        )
        self.assertEqual(
            diagnostics(self.key_values, self.connection)["per_type"],
            {"server_backup": {"sent": 0, "failed": 1}},
        )

    def test_a_failed_delivery_is_tried_again_and_still_sent_once(self):
        event = Notification(
            "server_backup", "competition:c1:2026-11-25", "T", "B", "#p"
        )
        self.service.subscribe(SUBSCRIPTION)
        for status in (0, 503, 429):
            self.sender.status = status
            with (
                self.subTest(status=status),
                self.assertLogs("intervals_coach", "WARNING"),
            ):
                self.assertFalse(self.service.notify(event))
        self.sender.status = 201
        self.assertTrue(self.service.notify(event))
        self.assertFalse(self.service.notify(event))
        self.assertEqual(len(self.sender.sent), 4)

    def test_a_refusal_is_not_retried(self):
        event = Notification(
            "server_backup", "competition:c1:2026-11-25", "T", "B", "#p"
        )
        self.service.subscribe(SUBSCRIPTION)
        self.sender.status = 403
        with self.assertLogs("intervals_coach", "WARNING"):
            self.assertFalse(self.service.notify(event))
        self.assertFalse(self.service.notify(event))
        self.assertEqual(len(self.sender.sent), 1)
        self.assertTrue(self.service.state()["subscribed"])

    def test_an_unusable_subscription_is_dropped_without_stopping_delivery(self):
        def opener(request, timeout):
            raise AssertionError("an unusable subscription is never sent")

        def sender(subscription, message, private, *, ttl):
            return web_push.send(subscription, message, private, ttl=ttl, opener=opener)

        service = _service(self, sender=sender)
        service.subscribe(SUBSCRIPTION)
        stored = json.loads(
            self.key_values.get(self.connection, PUSH_SUBSCRIPTIONS_KEY)
        )
        stored[0]["p256dh"] = NOT_A_POINT
        self.key_values.set(self.connection, PUSH_SUBSCRIPTIONS_KEY, json.dumps(stored))
        event = Notification("server_backup", "k", "T", "B", "#plan")
        with self.assertLogs("intervals_coach", "WARNING"):
            self.assertFalse(service.notify(event))
        self.assertFalse(service.state()["subscribed"])

    def test_a_still_current_event_never_ages_out_of_the_record(self):
        event = Notification(
            "server_backup", "step_test:ftp:Ride:2026-09-27", "T", "B", "#p"
        )
        self.service.subscribe(SUBSCRIPTION)
        self.assertTrue(self.service.notify(event))
        for days in (30, 60, 90):
            self.clock["now"] = NOW + timedelta(days=days)
            self.assertFalse(self.service.notify(event))
        self.assertEqual(len(self.sender.sent), 1)


class PushChecksTests(unittest.TestCase):
    def setUp(self):
        self.service = _service(self)
        self.service.subscribe(SUBSCRIPTION)
        self.local = {"now": datetime(2026, 11, 22, 9, 0, tzinfo=UTC)}
        self.hint = {"value": None}
        self.warnings = {"value": None}
        # What the other owners report: equipment, records, forecast, server, RPE.
        self.state: dict[str, Any] = {
            "equipment": None,
            "records": None,
            "days": None,
            "server": None,
            "unrated": [],
            "offers": None,
        }
        self.checks = PushChecks(
            self.service,
            lambda: FakeManager(self.connection),
            lambda: self.local["now"],
            server_state=lambda: self.state["server"],
        )

    def _refresh(
        self, ident, status, minutes, code=None, provider="garmin", area="data"
    ):
        at = (NOW + timedelta(minutes=minutes)).isoformat()
        self.connection.execute(
            "INSERT INTO provider_refresh_history VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ident, provider, area, at, at, status, code),
        )

    def _bodies(self):
        return [message["body"] for _endpoint, message in self.sender.sent]

    def test_a_repeated_failure_is_announced_once_per_streak(self):
        self._refresh("r1", "success", 1)
        self._refresh("r2", "error", 2, "timeout")
        self._refresh("r3", "skipped", 3)
        self._refresh("r4", "error", 4, "timeout")
        self.checks.check()
        self.assertEqual(self.sender.sent, [])  # two failures are no streak yet
        self._refresh("r5", "error", 5, "timeout")
        self._refresh("r6", "error", 6, "timeout")
        self.checks.check()
        self.checks.check()
        self.assertEqual(
            self._bodies(), ["Eine Synchronisierung schlägt wiederholt fehl."]
        )
        self.assertEqual(self.sender.sent[0][1]["url"], "#more/connections")

    def test_a_streak_longer_than_the_rows_read_is_announced_once(self):
        self._refresh("ok", "success", 1)
        for minute in range(2, 40):
            self._refresh(f"e{minute}", "error", minute, "timeout")
            self.checks.check()
        self.assertEqual(len(self.sender.sent), 1)

    def test_the_checks_hold_the_gate_only_around_database_steps(self):
        events = []
        gate = {"held": False}

        class Gate:
            def __enter__(self):
                gate["held"] = True
                events.append("enter")

            def __exit__(self, *_exc):
                gate["held"] = False
                events.append("exit")

        def sender(subscription, message, private, *, ttl):
            events.append(("send", gate["held"]))
            return 201

        service = _service(self, sender=sender)
        service.subscribe(SUBSCRIPTION)
        # An expired sign-in: a provider problem announced at once.
        self._refresh("w1", "error", 2, "auth_required")
        checks = PushChecks(
            service,
            lambda: FakeManager(self.connection),
            lambda: self.local["now"],
            operation=Gate,
        )
        self.assertEqual(checks.check(), 1)
        # Events read, then claim, send and settle per event.
        self.assertEqual(
            events,
            ["enter", "exit", "enter", "exit", ("send", False), "enter", "exit"],
        )

    def test_a_delivery_that_raises_is_retried_on_the_next_check(self):
        calls = {"n": 0}

        def sender(subscription, message, private, *, ttl):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("protocol error")
            return 201

        service = _service(self, sender=sender)
        service.subscribe(SUBSCRIPTION)
        # An expired sign-in: a provider problem announced at once.
        self._refresh("w1", "error", 2, "auth_required")
        checks = PushChecks(
            service, lambda: FakeManager(self.connection), lambda: self.local["now"]
        )
        with self.assertLogs("intervals_coach", "WARNING"):
            self.assertEqual(checks.check(), 0)
        self.assertEqual(checks.check(), 1)
        self.assertEqual(checks.check(), 0)

    def test_an_expired_sign_in_is_announced_at_once(self):
        self._refresh(
            "w1", "error", 2, "auth_required", provider="wahoo", area="activities"
        )
        self.checks.check()
        self.assertEqual(self._bodies(), ["Eine Anmeldung ist abgelaufen."])

    def test_a_failure_before_the_subscription_is_not_announced(self):
        self._refresh("old", "error", -60, "auth_required")
        self.checks.check()
        self.assertEqual(self.sender.sent, [])

    def test_nothing_is_sent_at_night_and_it_waits_for_the_morning(self):
        # An expired sign-in: a provider problem announced at once.
        self._refresh("w1", "error", 2, "auth_required")
        for hour, expected in ((23, 0), (6, 0), (7, 1)):
            with self.subTest(hour=hour):
                self.local["now"] = datetime(2026, 11, 22, hour, 0, tzinfo=UTC)
                self.checks.check()
                self.assertEqual(len(self.sender.sent), expected)

    def test_without_a_device_nothing_is_checked(self):
        self.service.unsubscribe({})
        # An expired sign-in: a provider problem announced at once.
        self._refresh("w1", "error", 2, "auth_required")
        self.assertEqual(self.checks.check(), 0)

    def _at(self, hour, day=22):
        self.local["now"] = datetime(2026, 11, day, hour, 0, tzinfo=UTC)

    def _titled(self, title):
        return [m for _endpoint, m in self.sender.sent if m["title"] == title]

    def _announced(self, title, body, url):
        """Two checks send the title exactly once; its body is fixed and digit-free."""
        self.checks.check()
        self.checks.check()
        (message,) = self._titled(title)
        self.assertEqual((message["body"], message["url"]), (body, url))
        self.assertFalse(any(char.isdigit() for char in message["body"]))
        return message

    def _unit(self, local_id, **payload):
        self.connection.execute(
            "INSERT INTO planned_units VALUES (?, ?)", (local_id, json.dumps(payload))
        )

    def _session(
        self, ident, created_minutes, started="2026-11-22T08:00:00+00:00", sport="run"
    ):
        created = (NOW + timedelta(minutes=created_minutes)).isoformat()
        self.connection.execute(
            "INSERT INTO activity_sessions VALUES (?, 'garmin', 'active', ?, ?)",
            (ident, started, created),
        )
        self.connection.execute(
            "INSERT INTO activity_records (provider, activity_id, sport) VALUES ('garmin', ?, ?)",
            (ident, sport),
        )

    def _offer(self, source, value, newest="2026-11-23"):
        return {
            "key": f"lt2:run:pace:{source}:{value}",
            "sport": "run",
            "source": source,
            "newest": newest,
        }

    def test_the_mcp_digest_is_told_in_the_evening_and_again_on_new_removals(self):
        # The day's MCP removals from the state MCP writes keep (#4432).
        self.key_values.set(
            self.connection,
            "mcp_write_state",
            json.dumps(
                {"removed": {"day": "2026-11-22", "turns": {"mcp-a": {"meal": 1}}}}
            ),
        )
        self._at(19)
        self.checks.check()
        self.assertEqual(self._titled("MCP"), [])
        self._at(20)
        self.checks.check()
        self.checks.check()
        (message,) = self._titled("MCP")
        self.assertEqual(message["url"], "#more/connections")
        self.assertIn("1 Mahlzeit gelöscht", message["body"])
        # A removal later in the evening is told again, with the day's total.
        self.key_values.set(
            self.connection,
            "mcp_write_state",
            json.dumps(
                {
                    "removed": {
                        "day": "2026-11-22",
                        "turns": {"mcp-a": {"meal": 1}, "mcp-b": {"meal": 1}},
                    }
                }
            ),
        )
        self._at(21)
        self.checks.check()
        self.checks.check()
        later = self._titled("MCP")
        self.assertEqual(len(later), 2)
        self.assertIn("2 Mahlzeiten gelöscht", later[-1]["body"])

    def test_server_problems_are_announced_once_per_problem_and_day(self):
        healthy = {
            "automatic": {
                "enabled": True,
                # Last night's copy, just before tonight's is written: not stale.
                "newest_age_hours": 30.0,
                "last_failure_age_hours": 40.0,  # older than the newest copy
            },
            "free_bytes": 50 * 2**30,
        }
        self.state["server"] = healthy
        self.checks.check()
        self.assertEqual(self.sender.sent, [])
        self.state["server"] = {**healthy, "automatic": {"enabled": False}}
        self.state["server"]["free_bytes"] = 2**20
        self.checks.check()  # a disabled backup is no problem; the disk is low
        self.assertEqual(len(self._titled("Server")), 1)
        self.state["server"] = {
            "automatic": {
                "enabled": True,
                "newest_age_hours": 40.0,
                "last_failure_age_hours": 2.0,
            },
            "free_bytes": 2**20,
        }
        self.checks.check()
        self.checks.check()
        self.assertEqual(len(self._titled("Server")), 2)  # a failed and a stale copy
        self._at(10, day=23)
        self.checks.check()
        self.assertEqual(len(self._titled("Server")), 3)
        message = self._titled("Server")[0]
        self.assertEqual(
            (message["body"], message["url"]),
            ("Backup oder Speicher braucht Aufmerksamkeit.", "#more/operations"),
        )

    def test_a_source_that_fails_skips_only_itself(self):
        def broken():
            raise RuntimeError("source down")

        checks = PushChecks(
            self.service,
            lambda: FakeManager(self.connection),
            lambda: self.local["now"],
            server_state=broken,
        )
        self._refresh("w1", "error", 2, "auth_required")
        with self.assertLogs("intervals_coach", "WARNING") as logs:
            self.assertEqual(checks.check(), 1)
        self.assertNotIn("source down", "".join(logs.output))
        self.assertEqual(self._bodies(), ["Eine Anmeldung ist abgelaufen."])


class PushRouteTests(unittest.TestCase):
    def test_routes_reach_the_service(self):
        service = _service(self)

        class Handler:
            def __init__(self, body=None):
                self.body = body
                self.sent = None

            def read_json(self, _limit):
                return self.body

            def send_json(self, status, payload):
                self.sent = (status, payload)

        routes = PushRoutes(lambda: service)
        key = Handler()
        dispatch_route(routes, key, "/api/push/key", method="POST")
        self.assertEqual(len(web_push.unb64url(key.sent[1]["public_key"])), 65)
        subscribe = Handler(SUBSCRIPTION)
        dispatch_route(routes, subscribe, "/api/push/subscribe", method="POST")
        self.assertTrue(subscribe.sent[1]["subscribed"])
        state = Handler()
        dispatch_route(routes, state, f"/api/push?endpoint={ENDPOINT}")
        self.assertEqual(
            state.sent, (200, {"subscribed": True, "types": dict.fromkeys(TYPES, True)})
        )
        preferences = Handler({"types": {"server_backup": False}})
        dispatch_route(routes, preferences, "/api/push/preferences", method="POST")
        self.assertFalse(preferences.sent[1]["types"]["server_backup"])
        gone = Handler({"endpoint": ENDPOINT})
        dispatch_route(routes, gone, "/api/push/unsubscribe", method="POST")
        self.assertFalse(gone.sent[1]["subscribed"])


if __name__ == "__main__":
    unittest.main()
