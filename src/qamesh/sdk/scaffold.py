"""Project generator creating external QAMesh engine and notifier plugin packages."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


def scaffold_plugin_project(
    name: str,
    *,
    output_dir: Path,
    kind: Literal["engine", "notifier", "both"] = "engine",
    layer: str = "api",
    author: str = "QAMesh Plugin Author",
) -> dict[str, Any]:
    """Generate a standalone external QAMesh plugin package with tests and entry points."""
    cleaned_name = name.strip().lower()
    if not _NAME_RE.match(cleaned_name):
        raise ValueError(
            f"Invalid plugin name '{name}'. Use lowercase letters, digits, '-' or '_'."
        )

    pkg_slug = cleaned_name.replace("-", "_")
    dist_name = f"qamesh-{cleaned_name.replace('_', '-')}"
    cls_prefix = "".join(part.capitalize() for part in pkg_slug.split("_")) or "Custom"

    project_root = output_dir.resolve() / dist_name
    pkg_dir = project_root / "src" / f"qamesh_{pkg_slug}"
    tests_dir = project_root / "tests"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    tests_dir.mkdir(parents=True, exist_ok=True)

    entry_points: list[str] = []
    if kind in {"engine", "both"}:
        entry_points.extend(
            [
                '[project.entry-points."qamesh.engines"]',
                f'{cleaned_name} = "qamesh_{pkg_slug}.plugin:{cls_prefix}Plugin"',
                "",
            ]
        )
    if kind in {"notifier", "both"}:
        entry_points.extend(
            [
                '[project.entry-points."qamesh.notifiers"]',
                f'{cleaned_name} = "qamesh_{pkg_slug}.plugin:{cls_prefix}Plugin"',
                "",
            ]
        )

    pyproject_content = "\n".join(
        [
            "[build-system]",
            'requires = ["hatchling>=1.27.0,<2.0.0"]',
            'build-backend = "hatchling.build"',
            "",
            "[project]",
            f'name = "{dist_name}"',
            'version = "0.1.0"',
            f'description = "External QAMesh plugin for {cleaned_name}"',
            'readme = "README.md"',
            'requires-python = ">=3.11"',
            f'authors = [{{ name = "{author}" }}]',
            'dependencies = ["qamesh>=0.7.0"]',
            "",
            "[tool.hatch.build.targets.wheel]",
            f'packages = ["src/qamesh_{pkg_slug}"]',
            "",
            *entry_points,
        ]
    )

    plugin_lines = [
        f'"""QAMesh external plugin implementation for {cleaned_name}."""',
        "",
        "from __future__ import annotations",
        "",
        "from typing import Any",
        "",
        "from pydantic import BaseModel, ConfigDict",
        "from qamesh.sdk import (",
    ]
    if kind in {"engine", "both"}:
        plugin_lines.extend(
            [
                "    EngineAdapter,",
                "    EngineCapability,",
                "    EngineContext,",
                "    EngineMetadata,",
                "    EngineResult,",
                "    EventSchemaV1,",
                "    EventStatus,",
                "    ExecutionRequest,",
                "    LayerType,",
                "    RunStatus,",
            ]
        )
    if kind in {"notifier", "both"}:
        plugin_lines.extend(
            [
                "    NotificationPayload,",
                "    NotifierMetadata,",
                "    NotifierPlugin,",
            ]
        )
    plugin_lines.extend(["    hookimpl,", ")", ""])

    if kind in {"engine", "both"}:
        plugin_lines.extend(
            [
                "",
                f"class {cls_prefix}EngineOptions(BaseModel):",
                '    model_config = ConfigDict(extra="forbid")',
                "",
                '    target: str = "default"',
                "",
                "",
                f"class {cls_prefix}Engine:",
                f'    """Custom EngineAdapter for {cleaned_name}."""',
                "",
                "    def __init__(self) -> None:",
                "        self._initialized = False",
                "",
                "    @property",
                "    def metadata(self) -> EngineMetadata:",
                "        return EngineMetadata(",
                f'            name="{cleaned_name}",',
                '            version="0.1.0",',
                f"            layer=LayerType({layer!r}),",
                f'            description="Custom QAMesh engine plugin: {cleaned_name}",',
                "            capabilities=frozenset({EngineCapability.EXECUTE}),",
                "        )",
                "",
                "    def validate_config(self, config: dict[str, Any]) -> None:",
                f"        {cls_prefix}EngineOptions.model_validate(config)",
                "",
                "    def setup(self, context: EngineContext) -> None:",
                "        self._initialized = True",
                "",
                (
                    "    def execute(self, request: ExecutionRequest, "
                    "context: EngineContext) -> EngineResult:"
                ),
                "        if not self._initialized:",
                '            raise RuntimeError("execute() called before setup()")',
                f"        opts = {cls_prefix}EngineOptions.model_validate(request.options)",
                "        ev = EventSchemaV1(",
                "            run_id=request.run_id,",
                "            trace_id=request.trace_id,",
                "            engine_name=self.metadata.name,",
                "            layer=self.metadata.layer,",
                "            suite_name=request.suite_name,",
                f'            test_case=f"{cleaned_name}_{{opts.target}}",',
                "            status=EventStatus.PASSED,",
                "            environment=request.environment,",
                "        )",
                "        context.emit(ev)",
                "        return EngineResult(",
                "            engine_name=self.metadata.name,",
                "            status=RunStatus.PASSED,",
                "            events=[ev],",
                "        )",
                "",
                "    def teardown(self, context: EngineContext) -> None:",
                "        self._initialized = False",
            ]
        )

    if kind in {"notifier", "both"}:
        plugin_lines.extend(
            [
                "",
                f"class {cls_prefix}NotifierOptions(BaseModel):",
                '    model_config = ConfigDict(extra="forbid")',
                "",
                '    endpoint: str = "http://localhost/webhook"',
                "",
                "",
                f"class {cls_prefix}Notifier:",
                f'    """Custom NotifierPlugin for {cleaned_name}."""',
                "",
                "    @property",
                "    def metadata(self) -> NotifierMetadata:",
                "        return NotifierMetadata(",
                f'            name="{cleaned_name}",',
                '            version="0.1.0",',
                f'            description="Custom QAMesh notifier plugin: {cleaned_name}",',
                "        )",
                "",
                "    def validate_config(self, config: dict[str, Any]) -> None:",
                f"        {cls_prefix}NotifierOptions.model_validate(config)",
                "",
                "    def notify(self, payload: NotificationPayload) -> None:",
                f"        {cls_prefix}NotifierOptions.model_validate(payload.config)",
            ]
        )

    plugin_lines.extend(["", "", f"class {cls_prefix}Plugin:"])
    if kind in {"engine", "both"}:
        plugin_lines.extend(
            [
                "    @hookimpl",
                "    def qamesh_register_engines(self) -> list[EngineAdapter]:",
                f"        return [{cls_prefix}Engine()]",
            ]
        )
    if kind in {"notifier", "both"}:
        plugin_lines.extend(
            [
                "    @hookimpl",
                "    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:",
                f"        return [{cls_prefix}Notifier()]",
            ]
        )
    plugin_lines.append("")

    test_lines = [
        f'"""Contract verification tests for {dist_name}."""',
        "",
        "from qamesh.sdk import (",
    ]
    if kind in {"engine", "both"}:
        test_lines.append("    verify_engine_adapter_contract,")
    if kind in {"notifier", "both"}:
        test_lines.append("    verify_notifier_plugin_contract,")
    test_lines.append(")")
    if kind in {"engine", "both"}:
        test_lines.append(f"from qamesh_{pkg_slug}.plugin import {cls_prefix}Engine")
    if kind in {"notifier", "both"}:
        test_lines.append(f"from qamesh_{pkg_slug}.plugin import {cls_prefix}Notifier")
    test_lines.append("")
    if kind in {"engine", "both"}:
        test_lines.extend(
            [
                "",
                "def test_engine_contract() -> None:",
                f"    eng = {cls_prefix}Engine()",
                "    verify_engine_adapter_contract(eng, invalid_options={'unknown': 1})",
            ]
        )
    if kind in {"notifier", "both"}:
        test_lines.extend(
            [
                "",
                "def test_notifier_contract() -> None:",
                f"    ntf = {cls_prefix}Notifier()",
                "    verify_notifier_plugin_contract(ntf, invalid_config={'unknown': 1})",
            ]
        )
    test_lines.append("")

    readme_content = "\n".join(
        [
            f"# {dist_name}",
            "",
            f"External QAMesh plugin package (`kind={kind}`).",
            "",
            "## Install & Verify",
            "",
            "```bash",
            "pip install -e .",
            "pytest",
            "qamesh engines list",
            "```",
            "",
        ]
    )

    files_written: list[str] = []
    for path, content in (
        (project_root / "pyproject.toml", pyproject_content),
        (project_root / "README.md", readme_content),
        (pkg_dir / "__init__.py", f"from qamesh_{pkg_slug}.plugin import {cls_prefix}Plugin\n"),
        (pkg_dir / "plugin.py", "\n".join(plugin_lines)),
        (tests_dir / "test_contract.py", "\n".join(test_lines)),
    ):
        path.write_text(content, encoding="utf-8")
        files_written.append(str(path))

    return {
        "plugin_name": cleaned_name,
        "distribution": dist_name,
        "kind": kind,
        "project_root": str(project_root),
        "files": files_written,
    }
