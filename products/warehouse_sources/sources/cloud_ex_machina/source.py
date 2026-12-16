from dataclasses import field
from datetime import timedelta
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
    OauthIntegration,
    OAuthMixin,
    ReleaseStatus,
    ResumableSource,
    ResumableSourceManager,
    SourceConfig,
    SourceFieldOauthConfig,
    SourceInputs,
    SourceKey,
    SourceRegistry,
    SourceResponse,
    SourceSchema,
    build_endpoint_schemas,
    frozen,
    refresh_backoff_active,
    source_key,
)

SOURCE_KEY = "CloudExMachina"
API_URL_REFUSED = "Cloud ex Machina API URL refused"
RECONNECT_REQUIRED = "Cloud ex Machina connection has no usable access token"


@frozen
class _ApiAccess:
    access_token: str = field(repr=False)
    api_url: str


@SourceRegistry.register
class CloudExMachinaSource(ResumableSource[CloudExMachinaSourceConfig, CloudExMachinaResumeConfig], OAuthMixin):
    codebase_detection = NOT_DETECTABLE
    api_docs_url = "https://docs.cloudexmachina.io"
    lists_tables_without_credentials = True  # static endpoint catalog, safe for public docs

    @property
    def source_type(self) -> SourceKey:
        return source_key(SOURCE_KEY)

    @property
    def get_source_config(self) -> SourceConfig:
        return SourceConfig(
            name=self.source_type,
            category=DataWarehouseSourceCategory.FINANCE___ACCOUNTING,
            keywords=["cxm", "finops", "cloud cost"],
            label="Cloud ex Machina",
            releaseStatus=ReleaseStatus.BETA,
            caption="""Connect your Cloud ex Machina organization to pull your published cloud cost opportunities into the PostHog Data warehouse.

The `opportunities` table holds one row per opportunity: the resource, the savings, the effort and, when known, the code that drives the cost. The `opportunity_assessments` table holds one row per opportunity and billing day.""",
            iconPath="/static/warehouse-sources/cloud_ex_machina/icon.png",
            docsUrl="https://posthog.com/docs/cdp/sources/cloud-ex-machina",
            fields=cast(
                list[FieldType],
                [
                    SourceFieldOauthConfig(
                        name="cloud_ex_machina_integration_id",
                        label="Cloud ex Machina organization",
                        required=True,
                        kind="cloud-ex-machina",
                        requiredScopes="opportunities:read",
                    ),
                ],
            ),
        )

    def get_non_retryable_errors(self) -> dict[str, str | None]:
        return {
            "401 Client Error: Unauthorized": "Cloud ex Machina didn't accept the connection. Please reconnect your Cloud ex Machina account.",
            "403 Client Error: Forbidden": "Your Cloud ex Machina organization requires a second factor. Sign in to Cloud ex Machina with a second factor, then reconnect.",
            "404 Client Error: Not Found": "Cloud ex Machina doesn't know this organization. Please reconnect your Cloud ex Machina account.",
            "Integration not found": "The linked Cloud ex Machina integration no longer exists. Please reconnect your Cloud ex Machina account.",
            API_URL_REFUSED: "Your Cloud ex Machina connection has no valid API URL. Please reconnect your Cloud ex Machina account.",
            RECONNECT_REQUIRED: "Your Cloud ex Machina connection no longer works. Please reconnect your Cloud ex Machina account.",
        }

    def get_canonical_descriptions(self) -> CanonicalDescriptions:
        from products.warehouse_sources.sources.cloud_ex_machina.canonical_descriptions import CANONICAL_DESCRIPTIONS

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
        # Both tables restate existing rows, so append mode would keep every old version of a row.
        return build_endpoint_schemas(ENDPOINTS, INCREMENTAL_FIELDS, names, merge_only=ENDPOINTS)

    def _get_api_access(self, config: CloudExMachinaSourceConfig, team_id: int) -> _ApiAccess:
        integration = self.get_oauth_integration(config.cloud_ex_machina_integration_id, team_id)
        # Check the stored api_url before each use, so a bad value can't send the token off the Cloud ex Machina domain.
        api_url = OauthIntegration.cloud_ex_machina_api_url(integration.config.get("api_url"))
        if not api_url:
            raise ValueError(API_URL_REFUSED)
        oauth_integration = OauthIntegration(integration)
        # This runs for each page, so the backoff stops a failed refresh from repeating on every page.
        if not refresh_backoff_active(integration) and oauth_integration.access_token_expired():
            integration = oauth_integration.refresh_access_token()
        if integration.config.get("refresh_terminal") or not integration.access_token:
            raise ValueError(RECONNECT_REQUIRED)
        # The refresh runs at half of the token's life, so after a failure the stored token can still work.
        if oauth_integration.access_token_expired(time_threshold=timedelta(seconds=60)):
            raise ValueError("Couldn't refresh the Cloud ex Machina access token. Please try again in a few minutes.")
        return _ApiAccess(access_token=integration.access_token, api_url=api_url)

    def validate_credentials(
        self,
        config: CloudExMachinaSourceConfig,
        team_id: int,
        schema_name: Optional[str] = None,
        api_version: str | None = None,
    ) -> tuple[bool, str | None]:
        try:
            access = self._get_api_access(config, team_id)
        except ValueError as e:
            raw = str(e)
            for pattern, friendly in self.get_non_retryable_errors().items():
                if friendly and pattern in raw:
                    return False, friendly
            return False, raw
        return validate_cloud_ex_machina_credentials(access.access_token, access.api_url)

    def get_resumable_source_manager(self, inputs: SourceInputs) -> ResumableSourceManager[CloudExMachinaResumeConfig]:
        return ResumableSourceManager[CloudExMachinaResumeConfig](inputs, CloudExMachinaResumeConfig)

    def source_for_pipeline(
        self,
        config: CloudExMachinaSourceConfig,
        resumable_source_manager: ResumableSourceManager[CloudExMachinaResumeConfig],
        inputs: SourceInputs,
    ) -> SourceResponse:
        access = self._get_api_access(config, inputs.team_id)
        return cloud_ex_machina_source(
            access_token=access.access_token,
            get_access_token=lambda: self._get_api_access(config, inputs.team_id).access_token,
            api_url=access.api_url,
            endpoint=inputs.schema_name,
            team_id=inputs.team_id,
            job_id=inputs.job_id,
            resumable_source_manager=resumable_source_manager,
            db_incremental_field_last_value=inputs.db_incremental_field_last_value,
            should_use_incremental_field=inputs.should_use_incremental_field,
        )
