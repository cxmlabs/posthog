from datetime import UTC, datetime
from typing import Any

import pytest

from requests import ConnectionError

from products.warehouse_sources.sources.cloud_ex_machina._config import CloudExMachinaSourceConfig
from products.warehouse_sources.sources.cloud_ex_machina.cloud_ex_machina import CloudExMachinaResumeConfig
from products.warehouse_sources.sources.cloud_ex_machina.source import CloudExMachinaSource
from products.warehouse_sources.sources.sdk.testing import ScriptedResponse, SourceDriver, always, scripted_network


def _config(tenant: str = "acme") -> CloudExMachinaSourceConfig:
    return CloudExMachinaSourceConfig(api_key="cxm_test", organization_id="acme-prod", tenant=tenant)


def _page(row_id: str, next_cursor: str | None) -> ScriptedResponse:
    return ScriptedResponse(
        json={"results": [{"id": row_id, "updated_at": "2026-11-05T00:00:00Z"}], "next_cursor": next_cursor}
    )


class TestCloudExMachinaTransport:
    @pytest.mark.parametrize(
        "incremental, watermark",
        [
            ({}, None),
            ({"db_incremental_field_last_value": datetime(2026, 11, 4, 8, 30, tzinfo=UTC)}, "2026-11-04T08:30:00Z"),
        ],
        ids=["full_refresh", "incremental"],
    )
    def test_walks_the_cursor_to_the_last_page(self, incremental: dict[str, Any], watermark: str | None) -> None:
        result = SourceDriver(CloudExMachinaSource(), _config()).run(
            "opportunities",
            [_page("a", "c1"), _page("b", None)],
            should_use_incremental_field=bool(incremental),
            **incremental,
        )

        assert result.raised is None
        assert [row["id"] for row in result.rows] == ["a", "b"]
        assert result.urls[0].startswith("https://api.acme.cloudexmachina.io/v1/acme-prod/acxm/opportunities/export?")
        assert result.requests[0].headers["x-api-key"] == "cxm_test"
        assert result.params("limit") == ["200", "200"]
        assert result.params("cursor") == [None, "c1"]
        assert result.params("updated_after") == [watermark, watermark]
        assert [options.get("capture", True) for options in result.session_options] == [False]

    def test_resumes_from_the_saved_cursor_and_saves_the_next_one(self) -> None:
        result = SourceDriver(CloudExMachinaSource(), _config()).run(
            "opportunities",
            [_page("b", "c2"), _page("c", None)],
            resume_state=CloudExMachinaResumeConfig(cursor="c1"),
        )

        assert result.raised is None
        assert result.params("cursor") == ["c1", "c2"]
        assert CloudExMachinaResumeConfig(cursor="c2") in result.committed_states

    @pytest.mark.parametrize(
        "script, error_part",
        [
            ([_page("a", "c1"), _page("a", "c1")], "repeated cursor"),
            ([ScriptedResponse(status=401, json={"detail": "Invalid token."})], "401"),
        ],
        ids=["repeated_cursor", "rejected_api_key"],
    )
    def test_fails_fast(self, script: list[ScriptedResponse], error_part: str) -> None:
        result = SourceDriver(CloudExMachinaSource(), _config()).run("opportunities", script)

        assert error_part in str(result.raised)


class TestCloudExMachinaCredentials:
    @pytest.mark.parametrize(
        "tenant, answer, valid, message_part",
        [
            ("acme", ScriptedResponse(status=200, json={"results": []}), True, None),
            ("acme", ScriptedResponse(status=401, json={"detail": "Invalid token."}), False, "API key"),
            ("acme", ScriptedResponse(status=404, json={"detail": "Not found."}), False, "tenant or organization ID"),
            ("acme", ConnectionError("unreachable"), False, "Couldn't reach"),
            ("evil.com/x", ScriptedResponse(status=200, json={"results": []}), False, "tenant"),
        ],
        ids=["accepted", "rejected_key", "unknown_tenant", "unreachable", "tenant_outside_the_api_domain"],
    )
    def test_probe_maps_the_answer_and_captures_no_sample(
        self, tenant: str, answer: Any, valid: bool, message_part: str | None
    ) -> None:
        with scripted_network(always(answer)) as network:
            ok, message = CloudExMachinaSource().validate_credentials(_config(tenant), team_id=1)

        assert ok is valid
        assert message_part is None or (message is not None and message_part in message)
        assert all(options.get("capture", True) is False for options in network.session_options)
        if tenant != "acme":
            assert network.requests_log == []
