"""Enterprise notification integrations (Jira, Slack, MS Teams, and GitHub PRs)."""

from qamesh.notifiers.github import (
    GitHubNotifierOptions,
    GitHubPRNotifier,
    GitHubPRNotifierPlugin,
    build_github_pr_comment_body,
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

__all__ = [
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
    "build_github_pr_comment_body",
    "build_jira_issue_payload",
    "build_slack_block_kit_payload",
    "build_teams_adaptive_card",
]
