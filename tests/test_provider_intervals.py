import base64
import unittest
from unittest.mock import Mock

from backend.errors import AppError
from backend.providers.intervals import IntervalsApiClient


class IntervalsApiClientTests(unittest.TestCase):
    def test_auth_base_url_and_get_query(self):
        request = Mock(return_value={"ok": True})
        params = {"include": ["a", "b"]}
        client = IntervalsApiClient(
            api_key="synthetic-key",
            request=request,
            base_url="https://intervals.test/api/v1/",
        )

        self.assertEqual(client.get("/athlete/1", params), {"ok": True})
        self.assertEqual(params, {"include": ["a", "b"]})
        request.assert_called_once_with(
            "GET",
            "https://intervals.test/api/v1/athlete/1?include=a&include=b",
            headers={
                "Authorization": "Basic "
                + base64.b64encode(b"API_KEY:synthetic-key").decode()
            },
            service="intervals",
        )

    def test_cancel_event_is_only_forwarded_when_set(self):
        request = Mock(side_effect=[{"ok": True}, {"ok": True}])
        client = IntervalsApiClient(api_key="key", request=request)
        cancel_event = object()

        client.get("/one")
        client.get("/two", cancel_event=cancel_event)

        self.assertNotIn("cancel_event", request.call_args_list[0].kwargs)
        self.assertIs(request.call_args_list[1].kwargs["cancel_event"], cancel_event)

    def test_paged_collection_concatenates_pages_until_a_short_page(self):
        request = Mock(side_effect=[[{"id": 1}, {"id": 2}], [{"id": 3}]])
        client = IntervalsApiClient(api_key="key", request=request)

        rows = client.get_paged_collection(
            "/items", {"sport": "Run"}, "items", page_size=2
        )

        self.assertEqual(rows, [{"id": 1}, {"id": 2}, {"id": 3}])
        self.assertEqual(request.call_count, 2)

    def test_a_full_default_page_asks_for_the_next_offset(self):
        full_page = [{"id": index} for index in range(500)]
        request = Mock(side_effect=[full_page, [{"id": 500}]])
        client = IntervalsApiClient(api_key="key", request=request)

        rows = client.get_paged_collection("/items", {}, "items")

        self.assertEqual(len(rows), 501)
        self.assertIn("limit=500&offset=500", request.call_args_list[1].args[1])

    def test_pagination_errors_are_app_errors(self):
        for response, message in (
            ({"not": "a list"}, "Invalid items page"),
            ([{"id": 1}, "bad"], "Invalid items records"),
            ([{"id": 1}], "Repeated items page"),
        ):
            request = Mock(side_effect=[response, response])
            client = IntervalsApiClient(api_key="key", request=request)
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(AppError, message) as raised,
            ):
                client.get_paged_collection("/items", {}, "items", page_size=1)
            self.assertEqual(raised.exception.status, 502)

    def test_pagination_page_limit_is_bounded(self):
        request = Mock(side_effect=[[{"id": index}] for index in range(100)])
        client = IntervalsApiClient(api_key="key", request=request)
        with self.assertRaisesRegex(AppError, "Page limit exceeded for items"):
            client.get_paged_collection("/items", {}, "items", page_size=1)
        self.assertEqual(request.call_count, 100)


if __name__ == "__main__":
    unittest.main()
