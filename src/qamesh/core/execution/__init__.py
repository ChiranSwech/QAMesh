"""Execution orchestration, context creation, approval governance, and session locks."""

from qamesh.core.execution.approval import (
    APPROVAL_TOKEN_ENV_VAR,
    ApprovalVerification,
    resolve_approver_identity,
    resolve_approver_provenance,
    validate_generated_test_destination,
    validate_healing_patch_target,
    verify_trusted_approval,
)
from qamesh.core.execution.context import compute_file_sha256, new_run_id, prepare_artifacts_dir
from qamesh.core.execution.isolated_worker import ProcessIsolationUnsupportedError
from qamesh.core.execution.locks import SessionLockError, SessionLockManager
from qamesh.core.execution.policy import (
    RESTRICTED_COMMAND_OVERRIDE_KEYS,
    ExecutionPolicy,
    ExecutionPolicyError,
    PermissionDeniedError,
)
from qamesh.core.execution.runner import (
    ExecutionConflictError,
    ExecutionRunner,
    ExecutionRunnerError,
)
from qamesh.core.execution.subprocess_utils import (
    is_pid_alive,
    run_managed_subprocess,
    terminate_process_tree,
)

__all__ = [
    "APPROVAL_TOKEN_ENV_VAR",
    "RESTRICTED_COMMAND_OVERRIDE_KEYS",
    "ApprovalVerification",
    "ExecutionConflictError",
    "ExecutionPolicy",
    "ExecutionPolicyError",
    "ExecutionRunner",
    "ExecutionRunnerError",
    "PermissionDeniedError",
    "ProcessIsolationUnsupportedError",
    "SessionLockError",
    "SessionLockManager",
    "compute_file_sha256",
    "is_pid_alive",
    "new_run_id",
    "prepare_artifacts_dir",
    "resolve_approver_identity",
    "resolve_approver_provenance",
    "run_managed_subprocess",
    "terminate_process_tree",
    "validate_generated_test_destination",
    "validate_healing_patch_target",
    "verify_trusted_approval",
]
