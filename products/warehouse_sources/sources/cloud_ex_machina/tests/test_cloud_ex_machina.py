from datetime import UTC, datetime

from products.warehouse_sources.sources.cloud_ex_machina._config import CloudExMachinaSourceConfig
from products.warehouse_sources.sources.cloud_ex_machina.source import PAGE_SIZE, CloudExMachinaSource
from products.warehouse_sources.sources.sdk.testing import ScriptedResponse, SourceDriver


def _driver() -> SourceDriver:
    return SourceDriver(CloudExMachinaSource(), CloudExMachinaSourceConfig(api_key="cxm_test"))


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
        assert result.paths == ["/v1/opportunities", "/v1/opportunities"]
        assert result.params("limit") == [str(PAGE_SIZE), str(PAGE_SIZE)]
        assert result.params("cursor") == [None, "c1"]
        assert result.params("updated_after") == [None, None]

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

    def test_rejected_api_key_raises_and_loads_no_row(self) -> None:
        result = _driver().run("opportunities", [ScriptedResponse(status=401, json={"detail": "Invalid token."})])

        assert result.raised is not None
        assert "401" in str(result.raised)
        assert result.rows == []
