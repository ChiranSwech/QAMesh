"""Pydantic configuration models for the QAMesh Playwright web engine adapter."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class WebActionSpec(BaseModel):
    """Declarative browser step executed in native Python Playwright mode."""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "goto",
        "click",
        "fill",
        "press",
        "select",
        "check",
        "uncheck",
        "wait_for_selector",
        "wait_for_url",
        "assert_visible",
        "assert_hidden",
        "assert_text",
        "assert_title_contains",
        "assert_url_contains",
        "assert_no_console_errors",
        "screenshot",
    ]
    url: str | None = None
    selector: str | None = None
    value: str | None = None
    text: str | None = None
    key: str | None = None
    pattern: str | None = None
    name: str | None = None
    state: Literal["attached", "detached", "visible", "hidden"] = "visible"
    wait_until: Literal["load", "domcontentloaded", "networkidle", "commit"] = "load"
    exact: bool = False
    full_page: bool = True
    timeout_ms: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _validate_action_fields(self) -> WebActionSpec:
        selector_required = {
            "click",
            "fill",
            "press",
            "select",
            "check",
            "uncheck",
            "wait_for_selector",
            "assert_visible",
            "assert_hidden",
            "assert_text",
        }
        if self.action == "goto" and not self.url:
            raise ValueError("Web action 'goto' requires 'url'")
        if self.action in selector_required and not self.selector:
            raise ValueError(f"Web action '{self.action}' requires 'selector'")
        if self.action in {"fill", "select"} and self.value is None:
            raise ValueError(f"Web action '{self.action}' requires 'value'")
        if self.action == "press" and not self.key:
            raise ValueError("Web action 'press' requires 'key'")
        if self.action == "assert_text" and self.text is None:
            raise ValueError("Web action 'assert_text' requires 'text'")
        if self.action in {"assert_title_contains", "assert_url_contains"} and self.text is None:
            raise ValueError(f"Web action '{self.action}' requires 'text'")
        if self.action == "wait_for_url" and not (self.pattern or self.url):
            raise ValueError("Web action 'wait_for_url' requires 'pattern' or 'url'")
        return self


class WebViewportSpec(BaseModel):
    """Viewport dimensions for a Playwright browser context."""

    model_config = ConfigDict(extra="forbid")

    width: int = Field(default=1280, ge=100)
    height: int = Field(default=720, ge=100)


class WebScenarioSpec(BaseModel):
    """Declarative browser scenario executed in native Playwright mode."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    url: str | None = None
    actions: list[WebActionSpec] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    viewport: WebViewportSpec | None = None
    audit_accessibility: bool = False


class PlaywrightEngineOptions(BaseModel):
    """Validated options for PlaywrightEngineAdapter (native, pytest, and TS bridge modes)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "native", "pytest", "ts_bridge"] = "auto"
    browser: Literal["chromium", "firefox", "webkit"] = "chromium"
    headless: bool = True
    channel: str | None = None
    executable_path: str | None = None
    base_url: str | None = None
    timeout_ms: int = Field(default=30000, gt=0)
    capture_screenshot: Literal["always", "on_failure", "never"] = "always"
    capture_trace: Literal["always", "on_failure", "never"] = "always"
    capture_network_evidence: bool = True
    capture_console_logs: bool = True
    propagate_traceparent: bool = True
    trace_propagate_origins: list[str] = Field(default_factory=list)
    trace_propagate_all: bool = False
    session_id: str | None = None
    storage_state_path: str | None = None

    scenarios: list[WebScenarioSpec] = Field(default_factory=list)
    pytest_paths: list[str] = Field(default_factory=list)
    pytest_args: list[str] = Field(default_factory=list)

    ts_project_dir: str | None = None
    playwright_config: str | None = None
    ts_command: list[str] | None = None
    ts_args: list[str] = Field(default_factory=list)
    ts_projects: list[str] = Field(default_factory=list)
    ts_workers: int | None = Field(default=None, ge=1)
