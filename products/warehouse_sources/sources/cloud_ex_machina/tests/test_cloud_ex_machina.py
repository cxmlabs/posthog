import time
from datetime import UTC, datetime
from typing import Any

import pytest
from unittest.mock import MagicMock, patch

from requests import ConnectionError

from products.warehouse_sources.sources.cloud_ex_machina._config import CloudExMachinaSourceConfig
from products.warehouse_sources.sources.cloud_ex_machina.cloud_ex_machina import CloudExMachinaResumeConfig
from products.warehouse_sources.sources.cloud_ex_machina.source import CloudExMachinaSource
from products.warehouse_sources.sources.sdk import ERROR_TOKEN_REFRESH_FAILED, OauthIntegration, UnknownResourceError
from products.warehouse_sources.sources.sdk.testing import (
    RecordedRequest,
    ScriptedResponse,
    SourceDriver,
    always,
    scripted_network,
)

API_URL = "https://api.acme.cloudexmachina.io/v1/acme-prod"


def _config() -> CloudExMachinaSourceConfig:
    return CloudExMachinaSourceConfig(cloud_ex_machina_integration_id=7)


@pytest.fixture(autouse=True)
def api_url(request: pytest.FixtureRequest):
    url = getattr(request, "param", API_URL)
    integration = MagicMock(
        kind="cloud-ex-machina", config={"api_url": url}, sensitive_config={"access_token": "at"}, access_token="at"
    )
    with patch.object(CloudExMachinaSource, "get_oauth_integration", return_value=integration):
        yield url


def _integration(access_token: str | None = "at", *, seconds_left: int = 3600, **config: Any) -> MagicMock:
    return MagicMock(
        kind="cloud-ex-machina",
        config={
            "api_url": API_URL,
            "expires_in": 3600,
            "refreshed_at": int(time.time()) + seconds_left - 3600,
            **config,
        },
        sensitive_config={"access_token": access_token, "refresh_token": "rt"},
        access_token=access_token,
        errors="",
    )


def _page(row_id: str, next_cursor: str | None, **columns: Any) -> ScriptedResponse:
    row = {"id": row_id, "updated_at": "2026-11-05T00:00:00Z", **columns}
    return ScriptedResponse(json={"results": [row], "next_cursor": next_cursor})


def _assessment_page(assessment_date: str, next_cursor: str | None) -> ScriptedResponse:
    return _page("a", next_cursor, opportunity_id="a", assessment_date=assessment_date)


class TestCloudExMachinaTransport:
    @pytest.mark.parametrize(
        "incremental, watermark, sort_mode",
        [
            ({}, None, None),
            (
                {"db_incremental_field_last_value": datetime(2026, 11, 4, 8, 30, tzinfo=UTC)},
                "2026-11-04T08:30:00Z",
                "asc",
            ),
        ],
        ids=["full_refresh", "incremental"],
    )
    def test_walks_the_cursor_to_the_last_page(
        self, incremental: dict[str, Any], watermark: str | None, sort_mode: str | None
    ) -> None:
        result = SourceDriver(CloudExMachinaSource(), _config()).run(
            "opportunities",
            [_page("a", "c1"), _page("b", None)],
            should_use_incremental_field=bool(incremental),
            **incremental,
        )

        assert result.raised is None
        assert [row["id"] for row in result.rows] == ["a", "b"]
        assert result.urls[0].startswith("https://api.acme.cloudexmachina.io/v1/acme-prod/acxm/opportunities/export?")
        assert result.requests[0].headers["authorization"] == "Bearer at"
        assert result.params("limit") == ["200", "200"]
        assert result.params("cursor") == [None, "c1"]
        assert result.params("updated_after") == [watermark, watermark]
        assert [options.get("capture", True) for options in result.session_options] == [False]
        assert result.response is not None and result.response.sort_mode == sort_mode

    def test_resumes_from_the_saved_cursor_and_saves_the_next_one(self) -> None:
        result = SourceDriver(CloudExMachinaSource(), _config()).run(
            "opportunities",
            [_page("b", "c2"), _page("c", None)],
            should_use_incremental_field=True,
            resume_state=CloudExMachinaResumeConfig(cursor="c1"),
        )

        assert result.raised is None
        assert result.params("cursor") == ["c1", "c2"]
        assert CloudExMachinaResumeConfig(cursor="c2") in result.committed_states

    @pytest.mark.parametrize(
        "table, script, primary_keys, expected",
        [
            (
                "opportunities",
                [_page("a", "c2"), _page("b", "c3"), _page("a", None)],
                ["id"],
                [("a",), ("b",)],
            ),
            (
                "opportunity_assessments",
                [
                    _assessment_page("2026-11-01", "c2"),
                    _assessment_page("2026-11-02", "c3"),
                    _assessment_page("2026-11-01", None),
                ],
                ["opportunity_id", "assessment_date"],
                [("a", "2026-11-01"), ("a", "2026-11-02")],
            ),
        ],
        ids=["opportunities", "opportunity_assessments"],
    )
    def test_full_refresh_starts_over_and_keeps_one_row_per_primary_key(
        self, table: str, script: list[ScriptedResponse], primary_keys: list[str], expected: list[tuple[str, ...]]
    ) -> None:
        result = SourceDriver(CloudExMachinaSource(), _config()).run(
            table, script, resume_state=CloudExMachinaResumeConfig(cursor="c1")
        )

        assert result.raised is None
        assert [tuple(row[key] for key in primary_keys) for row in result.rows] == expected
        assert result.params("cursor") == [None, "c2", "c3"]
        assert result.saved_states == []

    @pytest.mark.parametrize(
        "script, error_part, user_message_part",
        [
            ([_page("a", "c1"), _page("a", "c1")], "repeated cursor", None),
            ([ScriptedResponse(status=401, json={"detail": "Invalid token."})], "401", "reconnect"),
            ([ScriptedResponse(status=403, json={"detail": "MFA_REQUIRED"})], "403", "second factor"),
            ([ScriptedResponse(status=404, json={"detail": "Not found."})], "404", "organization"),
        ],
        ids=["repeated_cursor", "rejected_token", "second_factor_required", "unknown_organization"],
    )
    def test_fails_fast(self, script: list[ScriptedResponse], error_part: str, user_message_part: str | None) -> None:
        source = CloudExMachinaSource()
        result = SourceDriver(source, _config()).run("opportunities", script)

        assert error_part in str(result.raised)
        messages = [text for key, text in source.get_non_retryable_errors().items() if key in str(result.raised)]
        if user_message_part is None:
            assert messages == []
        else:
            assert any(user_message_part in (text or "") for text in messages)

    def test_unknown_table_fails_before_any_request(self) -> None:
        result = SourceDriver(CloudExMachinaSource(), _config()).run("unknown", [])

        assert isinstance(result.raised, UnknownResourceError)
        assert result.requests == []


class TestCloudExMachinaTables:
    @pytest.mark.parametrize(
        "table, partition_mode, partition_keys",
        [
            ("opportunities", None, None),
            ("opportunity_assessments", "datetime", ["assessment_date"]),
        ],
    )
    def test_partitions_only_on_a_date_that_never_changes(
        self, table: str, partition_mode: str | None, partition_keys: list[str] | None
    ) -> None:
        response = (
            SourceDriver(CloudExMachinaSource(), _config()).run(table, [_assessment_page("2026-11-01", None)]).response
        )

        assert response is not None
        assert (response.partition_mode, response.partition_keys) == (partition_mode, partition_keys)

    def test_restated_rows_merge_and_never_append(self) -> None:
        schemas = CloudExMachinaSource().get_schemas(_config(), team_id=1)

        assert {schema.name: (schema.supports_incremental, schema.supports_append) for schema in schemas} == {
            "opportunities": (True, False),
            "opportunity_assessments": (True, False),
        }


class TestCloudExMachinaAccessToken:
    def test_each_page_carries_the_token_of_that_moment(self) -> None:
        integration = _integration("at")

        def answer(request: RecordedRequest) -> ScriptedResponse:
            if "cursor=c1" in request.url:
                return _page("b", None)
            integration.access_token = "at2"
            return _page("a", "c1")

        with patch.object(CloudExMachinaSource, "get_oauth_integration", return_value=integration):
            result = SourceDriver(CloudExMachinaSource(), _config()).run("opportunities", answer)

        assert result.raised is None
        assert [request.headers["authorization"] for request in result.requests] == ["Bearer at", "Bearer at2"]

    @pytest.mark.parametrize(
        "access_token, token_state, error_part, asks_to_reconnect",
        [
            ("at", {"seconds_left": 1200}, None, False),
            ("at", {"seconds_left": -60}, "Couldn't refresh", False),
            ("at", {"seconds_left": 1200, "refresh_terminal": True}, "no usable access token", True),
            (None, {}, "no usable access token", True),
        ],
        ids=["token_still_valid", "token_expired", "dead_grant", "no_token"],
    )
    def test_failed_refresh(
        self, access_token: str | None, token_state: dict[str, Any], error_part: str | None, asks_to_reconnect: bool
    ) -> None:
        integration = _integration(access_token, **token_state)
        refreshes: list[str] = []

        def fail_refresh(oauth: OauthIntegration) -> Any:
            refreshes.append("failed")
            oauth.integration.errors = ERROR_TOKEN_REFRESH_FAILED
            oauth.integration.config["refresh_next_attempt_at"] = int(time.time()) + 3600
            return oauth.integration

        source = CloudExMachinaSource()
        with (
            patch.object(CloudExMachinaSource, "get_oauth_integration", return_value=integration),
            patch.object(OauthIntegration, "refresh_access_token", fail_refresh),
        ):
            result = SourceDriver(source, _config()).run("opportunities", [_page("a", "c1"), _page("b", None)])
            _ok, message = source.validate_credentials(_config(), team_id=1) if error_part else (True, None)

        if error_part is None:
            assert result.raised is None
            assert [request.headers["authorization"] for request in result.requests] == ["Bearer at", "Bearer at"]
            assert refreshes == ["failed"]
        else:
            assert error_part in str(result.raised)
            assert result.requests == []
            assert any(key in str(result.raised) for key in source.get_non_retryable_errors()) is asks_to_reconnect
            assert ("reconnect" in (message or "")) is asks_to_reconnect


class TestCloudExMachinaCredentials:
    def test_deleted_integration_asks_to_reconnect(self) -> None:
        with patch.object(
            CloudExMachinaSource, "get_oauth_integration", side_effect=ValueError("Integration not found: 7")
        ):
            ok, message = CloudExMachinaSource().validate_credentials(_config(), team_id=1)

        assert ok is False
        assert message is not None and "reconnect" in message

    @pytest.mark.parametrize(
        "api_url, answer, valid, message_part",
        [
            (API_URL, ScriptedResponse(status=200, json={"results": []}), True, None),
            (API_URL, ScriptedResponse(status=401, json={"detail": "Invalid token."}), False, "reconnect"),
            (API_URL, ScriptedResponse(status=404, json={"detail": "Not found."}), False, "organization"),
            (API_URL, ScriptedResponse(status=503), False, "Couldn't reach"),
            (API_URL, ConnectionError("unreachable"), False, "Couldn't reach"),
            ("https://api.example.com/v1/acme-prod", ScriptedResponse(status=200, json={}), False, "API URL"),
        ],
        ids=[
            "accepted",
            "rejected_token",
            "unknown_organization",
            "server_error",
            "unreachable",
            "api_url_outside_the_api_domain",
        ],
        indirect=["api_url"],
    )
    def test_probe_maps_the_answer_and_captures_no_sample(
        self, api_url: str, answer: Any, valid: bool, message_part: str | None
    ) -> None:
        with scripted_network(always(answer)) as network:
            ok, message = CloudExMachinaSource().validate_credentials(_config(), team_id=1)

        assert ok is valid
        assert message_part is None or (message is not None and message_part in message)
        assert all(options.get("capture", True) is False for options in network.session_options)
        if api_url != API_URL:
            assert network.requests_log == []
        else:
            assert all(r.headers["authorization"] == "Bearer at" for r in network.requests_log)
