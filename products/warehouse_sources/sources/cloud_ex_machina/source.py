from typing import Optional, cast

from products.warehouse_sources.sources.cloud_ex_machina._config import CloudExMachinaSourceConfig
from products.warehouse_sources.sources.cloud_ex_machina.cloud_ex_machina import (
    CloudExMachinaResumeConfig,
    cloud_ex_machina_source,
    validate_credentials as validate_cloud_ex_machina_credentials,
)
from products.warehouse_sources.sources.cloud_ex_machina.settings import ENDPOINTS, INCREMENTAL_FIELDS
from products.warehouse_sources.sources.sdk import (
    NOT_DETECTABLE,
    CanonicalDescriptions,
    DataWarehouseSourceCategory,
    FieldType,
    ReleaseStatus,
    ResumableSource,
    ResumableSourceManager,
    SourceConfig,
    SourceFieldInputConfig,
    SourceFieldInputConfigType,
    SourceInputs,
    SourceKey,
    SourceRegistry,
    SourceResponse,
    SourceSchema,
    build_endpoint_schemas,
    source_key,
)

SOURCE_KEY = "CloudExMachina"


@SourceRegistry.register
class CloudExMachinaSource(ResumableSource[CloudExMachinaSourceConfig, CloudExMachinaResumeConfig]):
    codebase_detection = NOT_DETECTABLE
    api_docs_url = "https://docs.cloudexmachina.io"
    lists_tables_without_credentials = True  # static endpoint catalog, safe for public docs

    @property
    def source_type(self) -> SourceKey:
        return source_key(SOURCE_KEY)

    @property
    def connection_host_fields(self) -> list[str]:
        # `tenant` names the host that receives the stored API key; retargeting it must re-require the key.
        return ["tenant"]

    @property
    def get_source_config(self) -> SourceConfig:
        return SourceConfig(
            name=self.source_type,
            category=DataWarehouseSourceCategory.FINANCE___ACCOUNTING,
            keywords=["cxm", "finops", "cloud cost"],
            label="Cloud ex Machina",
            releaseStatus=ReleaseStatus.BETA,
            caption="""Enter your Cloud ex Machina tenant, organization ID and API key to pull your published cloud cost opportunities into the PostHog Data warehouse.

Your Cloud ex Machina page address holds the tenant and the organization ID: `https://<tenant>.cloudexmachina.io/<organization ID>/...`.

The `opportunities` table holds one row per opportunity: the resource, the savings, the effort and, when known, the code that drives the cost. The `opportunity_assessments` table holds one row per opportunity and billing day.""",
            iconPath="/static/warehouse-sources/cloud_ex_machina/icon.png",
            docsUrl="https://posthog.com/docs/cdp/sources/cloud-ex-machina",
            fields=cast(
                list[FieldType],
                [
                    SourceFieldInputConfig(
                        name="tenant",
                        label="Tenant",
                        type=SourceFieldInputConfigType.TEXT,
                        required=True,
                        placeholder="acme",
                        secret=False,
                    ),
                    SourceFieldInputConfig(
                        name="organization_id",
                        label="Organization ID",
                        type=SourceFieldInputConfigType.TEXT,
                        required=True,
                        placeholder="acme-prod",
                        secret=False,
                    ),
                    SourceFieldInputConfig(
                        name="api_key",
                        label="API key",
                        type=SourceFieldInputConfigType.PASSWORD,
                        required=True,
                        placeholder="cxm_...",
                        secret=True,
                    ),
                ],
            ),
        )

    def get_non_retryable_errors(self) -> dict[str, str | None]:
        return {
            "401 Client Error: Unauthorized": (
                "Cloud ex Machina didn't accept your API key. Create a new key in Cloud ex Machina, "
                "then reconnect the source."
            ),
            "403 Client Error: Forbidden": (
                "Your Cloud ex Machina API key can't read opportunities. Create a key with read access in "
                "Cloud ex Machina, then reconnect the source."
            ),
        }

    def get_canonical_descriptions(self) -> CanonicalDescriptions:
        from products.warehouse_sources.sources.cloud_ex_machina.canonical_descriptions import (  # noqa: PLC0415
            CANONICAL_DESCRIPTIONS,
        )

        return CANONICAL_DESCRIPTIONS

    def get_schemas(
        self,
        config: CloudExMachinaSourceConfig,
        team_id: int,
        with_counts: bool = False,
        names: list[str] | None = None,
        force_refresh: bool = False,
        api_version: str | None = None,
    ) -> list[SourceSchema]:
        return build_endpoint_schemas(ENDPOINTS, INCREMENTAL_FIELDS, names)

    def validate_credentials(
        self,
        config: CloudExMachinaSourceConfig,
        team_id: int,
        schema_name: Optional[str] = None,
        api_version: str | None = None,
    ) -> tuple[bool, str | None]:
        return validate_cloud_ex_machina_credentials(config)

    def get_resumable_source_manager(self, inputs: SourceInputs) -> ResumableSourceManager[CloudExMachinaResumeConfig]:
        return ResumableSourceManager[CloudExMachinaResumeConfig](inputs, CloudExMachinaResumeConfig)

    def source_for_pipeline(
        self,
        config: CloudExMachinaSourceConfig,
        resumable_source_manager: ResumableSourceManager[CloudExMachinaResumeConfig],
        inputs: SourceInputs,
    ) -> SourceResponse:
        return cloud_ex_machina_source(
            config=config,
            endpoint=inputs.schema_name,
            team_id=inputs.team_id,
            job_id=inputs.job_id,
            resumable_source_manager=resumable_source_manager,
            db_incremental_field_last_value=inputs.db_incremental_field_last_value,
            should_use_incremental_field=inputs.should_use_incremental_field,
        )
