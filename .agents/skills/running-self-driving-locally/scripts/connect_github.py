# ruff: noqa: T201
# Runs in the Django shell through `sd connect-github`. Connects an existing installation of the GitHub App to project 1.
import os

from posthog.egress.limiter.policies import Priority
from posthog.models import User
from posthog.models.integration import GitHubIntegration, Integration

account = os.environ["SD_ACCOUNT"]
response = GitHubIntegration.client_request("installations?per_page=100")
if response.status_code != 200:
    raise SystemExit(f"GitHub refused the App credentials ({response.status_code}). Check them: sd github-app")

installations = [i for i in response.json() if not i["suspended_at"] and account in ("", i["account"]["login"])]
if len(installations) != 1:
    accounts = [i["account"]["login"] for i in installations]
    raise SystemExit(f"One installation is needed, found {accounts}. Choose one: sd connect-github <account>")

installation_id = str(installations[0]["id"])
GitHubIntegration.integration_from_installation_id(installation_id, 1, User.objects.get(email="test@posthog.com"))
integration = Integration.objects.get(team_id=1, kind="github", integration_id=installation_id)
github = GitHubIntegration(integration, source="signals", priority=Priority.NORMAL)
count = len(github.list_all_repositories())
print(f"SD connected: the agents can read and change {count} repositories")
