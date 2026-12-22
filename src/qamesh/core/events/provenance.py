"""Best-effort CI run provenance detection without requiring a CI SDK."""

from __future__ import annotations

import os
from collections.abc import Mapping

from qamesh.core.events.schema_v1 import RunProvenance


def _value(env: Mapping[str, str], *names: str) -> str | None:
    for name in names:
        value = env.get(name, "").strip()
        if value:
            return value
    return None


def _positive_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 1 else None


def detect_run_provenance(
    environ: Mapping[str, str] | None = None,
) -> RunProvenance | None:
    """Return known CI source identity; absent values stay unknown instead of guessed."""
    env = environ if environ is not None else os.environ

    if _value(env, "GITHUB_ACTIONS") == "true":
        provider = "github_actions"
        commit = _value(env, "GITHUB_SHA")
        branch = _value(env, "GITHUB_HEAD_REF", "GITHUB_REF_NAME")
        build_id = _value(env, "GITHUB_RUN_ID")
        build_url = None
        server = _value(env, "GITHUB_SERVER_URL")
        repository = _value(env, "GITHUB_REPOSITORY")
        if server and repository and build_id:
            build_url = f"{server.rstrip('/')}/{repository}/actions/runs/{build_id}"
        shard_id = _value(env, "GITHUB_JOB")
        attempt = _positive_int(_value(env, "GITHUB_RUN_ATTEMPT"))
    elif _value(env, "GITLAB_CI") == "true":
        provider = "gitlab_ci"
        commit = _value(env, "CI_COMMIT_SHA")
        branch = _value(env, "CI_COMMIT_REF_NAME")
        build_id = _value(env, "CI_PIPELINE_ID")
        build_url = _value(env, "CI_PIPELINE_URL")
        shard_id = _value(env, "CI_JOB_ID", "CI_NODE_INDEX")
        attempt = _positive_int(_value(env, "CI_JOB_RETRY"))
        if attempt is not None:
            attempt += 1
    elif _value(env, "TF_BUILD") == "True" or _value(env, "AGENT_NAME"):
        provider = "azure_pipelines"
        commit = _value(env, "BUILD_SOURCEVERSION")
        branch = _value(env, "BUILD_SOURCEBRANCHNAME", "BUILD_SOURCEBRANCH")
        build_id = _value(env, "BUILD_BUILDID")
        collection = _value(env, "SYSTEM_TEAMFOUNDATIONCOLLECTIONURI")
        project = _value(env, "SYSTEM_TEAMPROJECT")
        build_url = None
        if collection and project and build_id:
            build_url = f"{collection.rstrip('/')}/{project}/_build/results?buildId={build_id}"
        shard_id = _value(env, "SYSTEM_JOBID", "SYSTEM_JOBPOSITIONINPHASE")
        attempt = _positive_int(_value(env, "SYSTEM_JOBATTEMPT"))
    else:
        return None

    return RunProvenance(
        ci_provider=provider,
        commit_sha=commit,
        branch=branch,
        build_id=build_id,
        build_url=build_url,
        shard_id=shard_id,
        run_attempt=attempt,
    )
