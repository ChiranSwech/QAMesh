"""Pydantic configuration models for the QAMesh Accessibility engine adapter."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from qamesh.engines.playwright.models import WebActionSpec


class A11yDeviceProfile(BaseModel):
    """Viewport and device profile for accessibility and geometry checks."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    viewport_width: int = Field(default=1280, ge=200)
    viewport_height: int = Field(default=720, ge=200)
    is_mobile: bool = False
    has_touch: bool = False
    device_scale_factor: float = Field(default=1.0, gt=0.0)
    locale: str | None = None
    rtl: bool = False
    min_touch_target_px: int = Field(default=24, ge=1)

    def to_device_info(self) -> dict[str, Any]:
        """Serialize into canonical EventSchemaV1.device_info format."""
        info: dict[str, Any] = {
            "profile_name": self.name,
            "platform": "mobile_web" if self.is_mobile else "desktop_web",
            "viewport_width": self.viewport_width,
            "viewport_height": self.viewport_height,
            "is_mobile": self.is_mobile,
            "has_touch": self.has_touch,
            "rtl": self.rtl,
        }
        if self.locale is not None:
            info["locale"] = self.locale
        return info


class A11yRuleThresholds(BaseModel):
    """Failure thresholds and active check toggles for accessibility audits."""

    model_config = ConfigDict(extra="forbid")

    fail_on_impacts: list[Literal["critical", "serious", "moderate", "minor"]] = Field(
        default_factory=lambda: ["critical", "serious"]
    )
    fail_on_geometry_issues: bool = True
    min_touch_target_px: int | None = Field(default=None, ge=1)
    check_overlap: bool = True
    check_clipping: bool = True
    check_touch_targets: bool = True
    check_rtl: bool = False


class A11yTargetSpec(BaseModel):
    """Route or authenticated user state to audit for WCAG and geometry compliance."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    url: str = Field(min_length=1)
    setup_actions: list[WebActionSpec] = Field(default_factory=list)
    wait_for_selector: str | None = None
    include_selectors: list[str] = Field(default_factory=list)
    exclude_selectors: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class AccessibilityEngineOptions(BaseModel):
    """Validated options for AccessibilityEngineAdapter (in-session axe/geometry & Pa11y)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "playwright_axe", "pa11y"] = "auto"
    browser: Literal["chromium", "firefox", "webkit"] = "chromium"
    headless: bool = True
    executable_path: str | None = None
    channel: str | None = None
    base_url: str | None = None
    timeout_ms: int = Field(default=30000, gt=0)
    extra_http_headers: dict[str, str] = Field(default_factory=dict)
    storage_state_path: str | None = None
    propagate_traceparent: bool = True
    trace_propagate_origins: list[str] = Field(default_factory=list)
    trace_propagate_all: bool = False
    session_id: str | None = None
    capture_screenshot: Literal["always", "on_failure", "never"] = "always"

    axe_script_path: str | None = None
    axe_tags: list[str] = Field(
        default_factory=lambda: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]
    )
    thresholds: A11yRuleThresholds = Field(default_factory=A11yRuleThresholds)
    device_profiles: list[A11yDeviceProfile] = Field(default_factory=list)
    target_profiles: list[str] = Field(default_factory=list)
    setup_actions: list[WebActionSpec] = Field(default_factory=list)
    targets: list[A11yTargetSpec] = Field(default_factory=list)

    pa11y_command: list[str] | None = None
    pa11y_standard: Literal["WCAG2A", "WCAG2AA", "WCAG2AAA"] = "WCAG2AA"
    pa11y_args: list[str] = Field(default_factory=list)
