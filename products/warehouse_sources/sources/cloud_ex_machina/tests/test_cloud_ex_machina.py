from datetime import UTC, datetime

import pytest

from products.warehouse_sources.sources.cloud_ex_machina._config import CloudExMachinaSourceConfig
from products.warehouse_sources.sources.cloud_ex_machina.source import CloudExMachinaSource
from products.warehouse_sources.sources.sdk.testing import ScriptedResponse, SourceDriver, always, scripted_network


def _config(tenant: str = "acme") -> CloudExMachinaSourceConfig:
    return CloudExMachinaSourceConfig(api_key="cxm_test", organization_id="acme-prod", tenant=tenant)


def _driver() -> SourceDriver:
    return SourceDriver(CloudExMachinaSource(), _config())


class TestCloudExMachinaSource:
    def test_full_refresh_follows_next_cursor_without_a_date_filter(self) -> None:
        result = _driver().run(
            "opportunities",
            [
                ScriptedResponse(
                    json={"results": [{"id": "a", "updated_at": "2026-11-01T00:00:00Z"}], "next_cursor": "c1"}
                ),
                ScriptedResponse(
                    json={"results": [{"id": "b", "updated_at": "2026-11-02T00:00:00Z"}], "next_cursor": None}
                ),
            ],
        )

        assert result.raised is None
        assert [row["id"] for row in result.rows] == ["a", "b"]
        assert result.urls[0].startswith("https://api.acme.cloudexmachina.io/v1/acme-prod/acxm/opportunities/export?")
        assert result.requests[0].headers["x-api-key"] == "cxm_test"
        assert result.params("limit") == ["200", "200"]
        assert result.params("cursor") == [None, "c1"]
        assert result.params("updated_after") == [None, None]
        assert [options.get("capture", True) for options in result.session_options] == [False]

    def test_incremental_run_sends_the_last_updated_at(self) -> None:
        result = _driver().run(
            "opportunities",
            [
                ScriptedResponse(
                    json={"results": [{"id": "a", "updated_at": "2026-11-05T00:00:00Z"}], "next_cursor": None}
                )
            ],
            should_use_incremental_field=True,
            db_incremental_field_last_value=datetime(2026, 11, 4, 8, 30, tzinfo=UTC),
        )

        assert result.raised is None
        assert result.params("updated_after") == ["2026-11-04T08:30:00Z"]

    def test_opportunity_assessments_read_their_own_export(self) -> None:
        result = _driver().run(
            "opportunity_assessments",
            [
                ScriptedResponse(
                    json={
                        "results": [
                            {
                                "opportunity_id": "a",
                                "assessment_date": "2026-11-01",
                                "updated_at": "2026-11-02T00:00:00Z",
                            }
                        ],
                        "next_cursor": None,
                    }
                )
            ],
        )

        assert result.raised is None
        assert result.urls[0].startswith(
            "https://api.acme.cloudexmachina.io/v1/acme-prod/acxm/opportunity-assessments/export?"
        )
        assert [row["opportunity_id"] for row in result.rows] == ["a"]

    def test_rejected_api_key_raises_and_loads_no_row(self) -> None:
        result = _driver().run("opportunities", [ScriptedResponse(status=401, json={"detail": "Invalid token."})])

        assert result.raised is not None
        assert "401" in str(result.raised)
        assert result.rows == []

    def test_repeated_cursor_fails_fast(self) -> None:
        page = ScriptedResponse(
            json={"results": [{"id": "a", "updated_at": "2026-11-01T00:00:00Z"}], "next_cursor": "c1"}
        )
        result = _driver().run("opportunities", [page, page])

        assert "repeated cursor" in str(result.raised)

    def test_tenant_outside_the_api_domain_is_refused_before_any_request(self) -> None:
        valid, message = CloudExMachinaSource().validate_credentials(_config(tenant="evil.com/x"), team_id=1)

        assert valid is False
        assert message is not None and "tenant" in message

    @pytest.mark.parametrize(
        "status, valid, message_part",
        [(200, True, None), (401, False, "API key"), (404, False, "tenant or organization ID")],
    )
    def test_credential_probe_maps_the_status_and_captures_no_sample(
        self, status: int, valid: bool, message_part: str | None
    ) -> None:
        with scripted_network(always(ScriptedResponse(status=status, json={"results": []}))) as network:
            ok, message = CloudExMachinaSource().validate_credentials(_config(), team_id=1)

        assert ok is valid
        assert message_part is None or (message is not None and message_part in message)
        assert [options.get("capture", True) for options in network.session_options] == [False]
