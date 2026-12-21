"""External run notifications and test-management result integrations."""

from qamesh.notifiers.github import (
    GitHubNotifierOptions,
    GitHubPRNotifier,
    GitHubPRNotifierPlugin,
    build_github_pr_comment_body,
)
from qamesh.notifiers.github_checks import (
    GitHubChecksNotifier,
    GitHubChecksNotifierOptions,
    GitHubChecksNotifierPlugin,
    build_github_check_payload,
)
from qamesh.notifiers.jira import (
    JiraNotifier,
    JiraNotifierOptions,
    JiraNotifierPlugin,
    build_jira_issue_payload,
)
from qamesh.notifiers.slack import (
    SlackNotifier,
    SlackNotifierOptions,
    SlackNotifierPlugin,
    build_slack_block_kit_payload,
)
from qamesh.notifiers.teams import (
    TeamsNotifier,
    TeamsNotifierOptions,
    TeamsNotifierPlugin,
    build_teams_adaptive_card,
)
from qamesh.notifiers.testrail import (
    TestRailCredentials,
    TestRailNotifier,
    TestRailNotifierOptions,
    TestRailNotifierPlugin,
    build_testrail_results,
    create_testrail_run,
)
from qamesh.notifiers.xray import (
    XrayNotifier,
    XrayNotifierOptions,
    XrayNotifierPlugin,
    build_xray_execution_payload,
)

__all__ = [
    "GitHubChecksNotifier",
    "GitHubChecksNotifierOptions",
    "GitHubChecksNotifierPlugin",
    "GitHubNotifierOptions",
    "GitHubPRNotifier",
    "GitHubPRNotifierPlugin",
    "JiraNotifier",
    "JiraNotifierOptions",
    "JiraNotifierPlugin",
    "SlackNotifier",
    "SlackNotifierOptions",
    "SlackNotifierPlugin",
    "TeamsNotifier",
    "TeamsNotifierOptions",
    "TeamsNotifierPlugin",
    "TestRailCredentials",
    "TestRailNotifier",
    "TestRailNotifierOptions",
    "TestRailNotifierPlugin",
    "XrayNotifier",
    "XrayNotifierOptions",
    "XrayNotifierPlugin",
    "build_github_check_payload",
    "build_github_pr_comment_body",
    "build_jira_issue_payload",
    "build_slack_block_kit_payload",
    "build_teams_adaptive_card",
    "build_testrail_results",
    "build_xray_execution_payload",
    "create_testrail_run",
]
