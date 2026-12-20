"""Pydantic configuration and specification models for the Mobilewright engine adapter."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class MobileDeviceProfile(BaseModel):
    """Target device or emulator profile for Mobilewright test execution."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    platform: Literal["android", "ios", "auto"] = "auto"
    device_id: str | None = None
    os_version: str | None = None
    model: str | None = None
    viewport_width: int | None = Field(default=None, gt=0)
    viewport_height: int | None = Field(default=None, gt=0)
    locale: str | None = None
    timezone: str | None = None
    app_id: str | None = None
    capabilities: dict[str, Any] = Field(default_factory=dict)

    def to_device_info(self) -> dict[str, Any]:
        """Serialize non-empty fields into canonical EventSchemaV1.device_info format."""
        info: dict[str, Any] = {
            "profile_name": self.name,
            "platform": self.platform,
        }
        if self.device_id is not None:
            info["device_id"] = self.device_id
        if self.os_version is not None:
            info["os_version"] = self.os_version
        if self.model is not None:
            info["model"] = self.model
        if self.viewport_width is not None:
            info["viewport_width"] = self.viewport_width
        if self.viewport_height is not None:
            info["viewport_height"] = self.viewport_height
        if self.locale is not None:
            info["locale"] = self.locale
        if self.timezone is not None:
            info["timezone"] = self.timezone
        if self.app_id is not None:
            info["app_id"] = self.app_id
        return info


class MobileActionSpec(BaseModel):
    """Declarative mobile interaction or assertion executed over mobilecli JSON-RPC."""

    model_config = ConfigDict(extra="forbid")

    action: Literal[
        "launch_app",
        "terminate_app",
        "open_url",
        "tap",
        "double_tap",
        "long_press",
        "fill",
        "type_text",
        "swipe",
        "scroll",
        "back",
        "press_key",
        "wait_for_element",
        "assert_visible",
        "assert_text",
        "get_ui_tree",
        "screenshot",
    ]
    selector: str | None = None
    selector_type: Literal["auto", "id", "text", "accessibility_id", "xpath", "bounds"] = "auto"
    value: str | None = None
    text: str | None = None
    x: float | None = None
    y: float | None = None
    end_x: float | None = None
    end_y: float | None = None
    direction: Literal["up", "down", "left", "right"] | None = None
    app_id: str | None = None
    url: str | None = None
    key: str | None = None
    name: str | None = None
    timeout_ms: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _validate_action_fields(self) -> MobileActionSpec:
        if self.action == "open_url" and not self.url:
            raise ValueError("Mobile action 'open_url' requires 'url'")
        if (
            self.action in {"wait_for_element", "assert_visible", "assert_text"}
            and not self.selector
        ):
            raise ValueError(f"Mobile action '{self.action}' requires 'selector'")
        if self.action in {"fill", "type_text"} and self.value is None and self.text is None:
            raise ValueError(f"Mobile action '{self.action}' requires 'value' or 'text'")
        if self.action == "assert_text" and self.text is None and self.value is None:
            raise ValueError("Mobile action 'assert_text' requires 'text' or 'value'")
        if self.action in {"tap", "double_tap", "long_press"}:
            has_coords = self.x is not None and self.y is not None
            if not self.selector and not has_coords:
                raise ValueError(
                    f"Mobile action '{self.action}' requires either 'selector' or ('x', 'y')"
                )
        if self.action == "press_key" and not self.key:
            raise ValueError("Mobile action 'press_key' requires 'key'")
        if self.action == "swipe":
            has_coords = (
                self.x is not None
                and self.y is not None
                and self.end_x is not None
                and self.end_y is not None
            )
            if self.direction is None and not has_coords:
                raise ValueError(
                    "Mobile action 'swipe' requires 'direction' or explicit start/end coordinates"
                )
        return self


class MobileScenarioSpec(BaseModel):
    """Named mobile test scenario executed across configured MobileDeviceProfiles."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    device_profile: str | None = None
    app_id: str | None = None
    actions: list[MobileActionSpec] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


class MobilewrightEngineOptions(BaseModel):
    """Validated options for MobilewrightEngineAdapter (native RPC and TS bridge modes)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "native", "ts_bridge"] = "auto"
    ws_url: str = "ws://127.0.0.1:9321"
    mobilecli_binary: str = "mobilecli"
    auto_start_daemon: bool = False
    daemon_args: list[str] = Field(default_factory=list)
    ws_headers: dict[str, str] = Field(default_factory=dict)
    rpc_timeout_seconds: float = Field(default=15.0, gt=0.0)
    action_timeout_ms: int = Field(default=10000, gt=0)
    capture_screenshot: Literal["always", "on_failure", "never"] = "always"
    capture_ui_tree: bool = True
    propagate_traceparent: bool = True
    device_profiles: list[MobileDeviceProfile] = Field(default_factory=list)
    target_profiles: list[str] = Field(default_factory=list)
    scenarios: list[MobileScenarioSpec] = Field(default_factory=list)

    ts_project_dir: str | None = None
    mobilewright_config: str | None = None
    ts_command: list[str] | None = None
    ts_args: list[str] = Field(default_factory=list)

    @field_validator("ws_headers")
    @classmethod
    def _reject_header_crlf(cls, value: dict[str, str]) -> dict[str, str]:
        for k, v in value.items():
            if any(ch in k or ch in v for ch in ("\r", "\n", "\x00")):
                raise ValueError("ws_headers keys and values must not contain CR/LF/NUL characters")
        return value
