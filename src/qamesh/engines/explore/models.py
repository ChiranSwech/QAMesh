"""Pydantic models for Phase 6 autonomous exploration, persona swarm, visual QA, and healing."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PersonaSpec(BaseModel):
    """Persona and device viewport specification for swarm exploration."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    role: str = "explorer"
    goal: str = "Discover interactive workflows and verify visual layout integrity"
    platform: Literal["web", "android", "ios"] = "web"
    device_id: str | None = None
    viewport_width: int = Field(default=1280, ge=200)
    viewport_height: int = Field(default=720, ge=200)
    is_mobile: bool = False
    has_touch: bool = False
    rtl: bool = False
    max_steps: int = Field(default=8, ge=1, le=100)
    strategy: Literal["interactive_priority", "breadth_first", "form_fuzz"] = "interactive_priority"
    seed_inputs: dict[str, str] = Field(default_factory=dict)

    def to_device_info(self) -> dict[str, Any]:
        """Serialize persona/viewport configuration into canonical device_info format."""
        info: dict[str, Any] = {
            "profile_name": self.name,
            "platform": self.platform,
            "viewport_width": self.viewport_width,
            "viewport_height": self.viewport_height,
            "is_mobile": self.is_mobile,
            "has_touch": self.has_touch,
            "rtl": self.rtl,
            "persona_role": self.role,
        }
        if self.device_id is not None:
            info["device_id"] = self.device_id
        return info


class DOMCandidate(BaseModel):
    """Interactive DOM element snapshot captured for exploration and healing."""

    model_config = ConfigDict(extra="forbid")

    selector: str = Field(min_length=1)
    fallback_selectors: list[str] = Field(default_factory=list)
    tag: str
    role: str = ""
    text: str = ""
    aria_label: str = ""
    data_testid: str = ""
    element_id: str = ""
    name_attr: str = ""
    href: str = ""
    input_type: str = ""
    bbox: dict[str, float] = Field(default_factory=dict)


class CapturedExplorationStep(BaseModel):
    """Single recorded exploration interaction used by Compile and Replay."""

    model_config = ConfigDict(extra="forbid")

    step_index: int = Field(ge=1)
    persona: str
    url_before: str
    url_after: str
    action: Literal[
        "goto",
        "click",
        "fill",
        "press",
        "select",
        "tap",
        "double_tap",
        "long_press",
        "swipe",
        "scroll",
        "back",
        "press_key",
        "type_text",
        "open_url",
        "launch_app",
        "terminate_app",
        "wait_for_element",
        "assert_visible",
        "assert_text",
        "get_ui_tree",
        "screenshot",
    ]
    selector: str
    fallback_selectors: list[str] = Field(default_factory=list)
    value: str | None = None
    element_text: str | None = None
    element_tag: str | None = None
    bbox: dict[str, float] | None = None
    screenshot_path: str | None = None
    console_errors: list[str] = Field(default_factory=list)
    visual_issues: list[dict[str, Any]] = Field(default_factory=list)


class ExplorationTrace(BaseModel):
    """Complete captured exploration trace emitted during Explore -> Capture."""

    model_config = ConfigDict(extra="forbid")

    exploration_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:16])
    target_url: str
    persona: str
    device_info: dict[str, Any] = Field(default_factory=dict)
    visited_urls: list[str] = Field(default_factory=list)
    steps: list[CapturedExplorationStep] = Field(default_factory=list)
    visual_issue_count: int = Field(default=0, ge=0)
    summary: dict[str, Any] = Field(default_factory=dict)


class HealingProposal(BaseModel):
    """Transparent, non-silent selector repair proposal awaiting explicit human approval."""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    target_step_index: int = Field(ge=1)
    target_test: str
    original_selector: str
    proposed_selector: str
    confidence: float = Field(ge=0.0, le=1.0)
    strategy: str
    rationale: str
    original_failure_preserved: Literal[True] = True
    status: Literal["pending_approval", "approved", "applied", "rejected"] = "pending_approval"
    approved_by: str | None = None
    approved_at: str | None = None
    approved_channel: str | None = None
    approved_identity_verified: bool | None = None
    approved_identity_source: str | None = None
    approved_identity_assurance: str | None = None
    claimed_approver: str | None = None
    approval_digest: str | None = None
    applied_target_file: str | None = None
    original_backup_path: str | None = None
    patch_diff: str


class ExploreEngineOptions(BaseModel):
    """Validated options for ExplorationEngineAdapter."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "web_explore", "mobile_swarm", "replay"] = "auto"
    base_url: str | None = None
    start_urls: list[str] = Field(default_factory=list)
    browser: Literal["chromium", "firefox", "webkit"] = "chromium"
    headless: bool = True
    executable_path: str | None = None
    channel: str | None = None
    timeout_ms: int = Field(default=15000, gt=0)
    personas: list[PersonaSpec] = Field(default_factory=list)
    max_workers: int = Field(default=2, ge=1, le=8)
    mobile_ws_url: str | None = None
    mobile_actions: list[dict[str, Any]] = Field(default_factory=list)
    capture_screenshots: bool = True
    run_visual_qa: bool = True
    fail_on_visual_issues: bool = False
    propagate_traceparent: bool = True
    trace_propagate_origins: list[str] = Field(default_factory=list)
    trace_propagate_all: bool = False
    replay_trace_path: str | None = None
    baseline_screenshot_path: str | None = None
    ignore_selectors: list[str] = Field(default_factory=list)
    ignore_regions: list[dict[str, float]] = Field(default_factory=list)
    visual_pixel_threshold: int = Field(default=8, ge=0, le=255)
    visual_max_diff_ratio: float = Field(default=0.01, ge=0.0, le=1.0)
    compile_draft: bool = False
    draft_format: Literal["pytest", "yaml"] = "pytest"
    session_id: str | None = None
    continue_on_error: bool = False
    ai_provider: str | None = None
    vision_provider: str | None = None
    ai_goal_planning: bool = False
    use_vision_qa: bool = False
