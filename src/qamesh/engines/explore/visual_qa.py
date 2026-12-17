"""Bounding-box and screenshot Visual QA analyzer for Phase 6 exploration & audits."""

from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path
from typing import Any

from qamesh.engines.accessibility.geometry import run_geometry_checks
from qamesh.engines.accessibility.models import A11yRuleThresholds

VISUAL_QA_DOM_JS = r"""
() => {
  const issues = [];
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;

  function describeEl(el) {
    const tag = el.tagName ? el.tagName.toLowerCase() : "unknown";
    const id = el.id ? "#" + el.id : "";
    return tag + id;
  }

  // 1. Broken images
  for (const img of document.querySelectorAll("img")) {
    const style = window.getComputedStyle(img);
    if (style.display === "none" || style.visibility === "hidden") continue;
    if (img.complete && img.naturalWidth === 0) {
      issues.push({
        check: "broken_image",
        severity: "serious",
        element: describeEl(img),
        message: `Image failed to load (src='${img.getAttribute("src") || ""}')`,
      });
    }
  }

  // 2. Occluded visible controls via elementFromPoint
  const controls = Array.from(
    document.querySelectorAll('button, a[href], input:not([type="hidden"]), [role="button"]')
  );
  for (const el of controls.slice(0, 60)) {
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 || rect.height <= 1) continue;
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    if (cx < 0 || cy < 0 || cx >= vw || cy >= vh) continue;
    const hit = document.elementFromPoint(cx, cy);
    if (hit && hit !== el && !el.contains(hit) && !hit.contains(el)) {
      issues.push({
        check: "occluded_control",
        severity: "serious",
        element: describeEl(el),
        occluded_by: describeEl(hit),
        message: `Interactive control ${describeEl(el)} center is covered by ${describeEl(hit)}`,
        rect: {
          left: Math.round(rect.left),
          top: Math.round(rect.top),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
        },
      });
    }
  }

  return {
    viewport: { width: vw, height: vh },
    dom_visual_issues: issues,
  };
}
"""


def read_png_dimensions(png_bytes: bytes) -> tuple[int, int] | None:
    """Parse width and height from a PNG IHDR chunk cleanly in pure Python."""
    if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    if png_bytes[12:16] != b"IHDR":
        return None
    width, height = struct.unpack("!II", png_bytes[16:24])
    return int(width), int(height)


def _extract_png_idat_bytes(png_bytes: bytes) -> bytes:
    if len(png_bytes) < 8 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return b""
    chunks: list[bytes] = []
    pos = 8
    while pos + 8 <= len(png_bytes):
        length = struct.unpack("!I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        if data_end > len(png_bytes):
            break
        if ctype == b"IDAT":
            chunks.append(png_bytes[data_start:data_end])
        pos = data_end + 4
        if ctype == b"IEND":
            break
    if not chunks:
        return b""
    try:
        return zlib.decompress(b"".join(chunks))
    except zlib.error:
        return b""


def compare_png_screenshots(
    current_png: bytes,
    baseline_path: Path,
) -> dict[str, Any]:
    """Compare current PNG screenshot against a baseline PNG without external image deps."""
    if not baseline_path.is_file():
        return {"compared": False, "reason": f"Baseline screenshot not found: {baseline_path}"}

    baseline_png = baseline_path.read_bytes()
    cur_sha = hashlib.sha256(current_png).hexdigest()
    base_sha = hashlib.sha256(baseline_png).hexdigest()
    cur_dims = read_png_dimensions(current_png)
    base_dims = read_png_dimensions(baseline_png)

    if cur_sha == base_sha:
        return {
            "compared": True,
            "identical": True,
            "diff_ratio": 0.0,
            "current_dimensions": cur_dims,
            "baseline_dimensions": base_dims,
        }

    if cur_dims != base_dims:
        return {
            "compared": True,
            "identical": False,
            "dimension_mismatch": True,
            "diff_ratio": 1.0,
            "current_dimensions": cur_dims,
            "baseline_dimensions": base_dims,
        }

    cur_raw = _extract_png_idat_bytes(current_png)
    base_raw = _extract_png_idat_bytes(baseline_png)
    if cur_raw and base_raw and len(cur_raw) == len(base_raw):
        changed = sum(1 for a, b in zip(cur_raw, base_raw, strict=False) if a != b)
        ratio = round(changed / len(cur_raw), 4)
    else:
        ratio = 1.0

    return {
        "compared": True,
        "identical": False,
        "dimension_mismatch": False,
        "diff_ratio": ratio,
        "current_dimensions": cur_dims,
        "baseline_dimensions": base_dims,
    }


def analyze_page_visual_qa(
    page: Any,
    *,
    screenshot_bytes: bytes | None = None,
    baseline_screenshot_path: Path | None = None,
    rtl: bool = False,
    min_touch_target_px: int = 24,
) -> dict[str, Any]:
    """Run integrated bounding-box geometry + DOM visual QA + optional PNG comparison."""
    thresholds = A11yRuleThresholds(
        check_overlap=True,
        check_clipping=True,
        check_touch_targets=True,
        check_rtl=rtl,
        min_touch_target_px=min_touch_target_px,
    )
    geom = run_geometry_checks(
        page,
        thresholds=thresholds,
        rtl=rtl,
        min_touch_target_px=min_touch_target_px,
    )
    raw_dom = page.evaluate(VISUAL_QA_DOM_JS)
    dom_issues = list(raw_dom.get("dom_visual_issues") or []) if isinstance(raw_dom, dict) else []
    geom_issues = list(geom.get("issues") or [])
    combined_issues = [*geom_issues, *dom_issues]

    shot_comparison: dict[str, Any] | None = None
    if screenshot_bytes is not None:
        dims = read_png_dimensions(screenshot_bytes)
        if baseline_screenshot_path is not None:
            shot_comparison = compare_png_screenshots(screenshot_bytes, baseline_screenshot_path)
        else:
            shot_comparison = {"compared": False, "dimensions": dims}

    return {
        "url": page.url,
        "viewport": geom.get("viewport", {}),
        "issue_count": len(combined_issues),
        "issues": combined_issues,
        "screenshot_analysis": shot_comparison,
    }
