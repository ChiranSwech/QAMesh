"""Deterministic DOM bounding-box geometry checks (overlap, clipping, touch target, RTL)."""

from __future__ import annotations

from typing import Any

from qamesh.engines.accessibility.models import A11yRuleThresholds

GEOMETRY_EVAL_JS = r"""
(opts) => {
  const issues = [];
  const checkOverlap = Boolean(opts.checkOverlap);
  const checkClipping = Boolean(opts.checkClipping);
  const checkTouchTargets = Boolean(opts.checkTouchTargets);
  const checkRtl = Boolean(opts.checkRtl);
  const minTargetPx = Number(opts.minTargetPx || 24);

  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;

  function describeEl(el) {
    const tag = el.tagName ? el.tagName.toLowerCase() : "unknown";
    const id = el.id ? "#" + el.id : "";
    const cls =
      typeof el.className === "string" && el.className.trim()
        ? "." + el.className.trim().split(/\s+/).slice(0, 2).join(".")
        : "";
    return tag + id + cls;
  }

  function isVisible(el) {
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden") return false;
    if (parseFloat(style.opacity || "1") === 0) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0.5 && rect.height > 0.5;
  }

  // 1. Root horizontal overflow check
  if (checkClipping && vw > 0) {
    const rootScrollWidth = document.documentElement.scrollWidth || 0;
    if (rootScrollWidth > vw + 1) {
      issues.push({
        check: "clipping",
        severity: "serious",
        element: "html",
        message: `Document horizontal overflow (${rootScrollWidth}px > viewport ${vw}px)`,
        rect: { left: 0, top: 0, width: rootScrollWidth, height: vh },
      });
    }
  }

  const interactiveSelector =
    'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"], [role="link"]';
  const interactive = Array.from(document.querySelectorAll(interactiveSelector)).filter(isVisible);

  // 2. Interactive element overlap detection
  if (checkOverlap) {
    for (let i = 0; i < interactive.length; i++) {
      const a = interactive[i];
      const ra = a.getBoundingClientRect();
      for (let j = i + 1; j < interactive.length; j++) {
        const b = interactive[j];
        if (a.contains(b) || b.contains(a)) continue;
        const rb = b.getBoundingClientRect();
        const xOverlap = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
        const yOverlap = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
        if (xOverlap > 2 && yOverlap > 2 && xOverlap * yOverlap > 4) {
          issues.push({
            check: "overlap",
            severity: "serious",
            element: describeEl(a),
            other_element: describeEl(b),
            message:
              `Elements overlap (${Math.round(xOverlap)}x${Math.round(yOverlap)}px)`,
            rect: {
              left: Math.round(ra.left),
              top: Math.round(ra.top),
              width: Math.round(ra.width),
              height: Math.round(ra.height),
            },
          });
        }
      }
    }
  }

  // 3. Touch target minimum size
  if (checkTouchTargets) {
    for (const el of interactive) {
      const rect = el.getBoundingClientRect();
      if (rect.width < minTargetPx || rect.height < minTargetPx) {
        issues.push({
          check: "touch_target",
          severity: "moderate",
          element: describeEl(el),
          message:
            `Target < ${minTargetPx}px (${Math.round(rect.width)}x${Math.round(rect.height)}px)`,
          rect: {
            left: Math.round(rect.left),
            top: Math.round(rect.top),
            width: Math.round(rect.width),
            height: Math.round(rect.height),
          },
        });
      }
    }
  }

  // 4. Viewport / container clipping
  if (checkClipping) {
    const candidates = Array.from(
      document.querySelectorAll("body *")
    ).slice(0, 400).filter(isVisible);

    for (const el of candidates) {
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      if (vw > 0 && (rect.right > vw + 2 || rect.left < -2)) {
        issues.push({
          check: "clipping",
          severity: "serious",
          element: describeEl(el),
          message:
            `Horizontal clipping (${Math.round(rect.left)}..${Math.round(rect.right)} vs ${vw})`,
          rect: {
            left: Math.round(rect.left),
            top: Math.round(rect.top),
            width: Math.round(rect.width),
            height: Math.round(rect.height),
          },
        });
      }
      if (
        (style.overflowX === "hidden" || style.overflowX === "clip") &&
        el.clientWidth > 0 &&
        el.scrollWidth > el.clientWidth + 2
      ) {
        issues.push({
          check: "clipping",
          severity: "moderate",
          element: describeEl(el),
          message:
            `Clipped overflow:${style.overflowX} (${el.scrollWidth} > ${el.clientWidth})`,
          rect: {
            left: Math.round(rect.left),
            top: Math.round(rect.top),
            width: Math.round(rect.width),
            height: Math.round(rect.height),
          },
        });
      }
    }
  }

  // 5. RTL direction & layout verification
  const docDir = (document.documentElement.getAttribute("dir") || "").toLowerCase();
  const bodyDirection = document.body ? window.getComputedStyle(document.body).direction : "ltr";
  if (checkRtl) {
    if (docDir !== "rtl" && bodyDirection !== "rtl") {
      issues.push({
        check: "rtl",
        severity: "serious",
        element: "html",
        message:
          `RTL expected but dir='${docDir || "unset"}' and direction='${bodyDirection}'`,
        rect: { left: 0, top: 0, width: vw, height: vh },
      });
    }
  }

  return {
    viewport: { width: vw, height: vh },
    document_dir: docDir || bodyDirection || "ltr",
    interactive_count: interactive.length,
    issues: issues,
  };
}
"""


def compute_box_intersection_area(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    """Compute intersection area between two (x, y, width, height) bounding boxes."""
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    x_overlap = min(ax1 + aw, bx1 + bw) - max(ax1, bx1)
    y_overlap = min(ay1 + ah, by1 + bh) - max(ay1, by1)
    if x_overlap <= 0.0 or y_overlap <= 0.0:
        return 0.0
    return x_overlap * y_overlap


def run_geometry_checks(
    page: Any,
    *,
    thresholds: A11yRuleThresholds,
    rtl: bool = False,
    min_touch_target_px: int = 24,
) -> dict[str, Any]:
    """Execute deterministic live DOM bounding-box geometry checks on a Playwright Page."""
    effective_target_px = thresholds.min_touch_target_px or min_touch_target_px
    raw = page.evaluate(
        GEOMETRY_EVAL_JS,
        {
            "checkOverlap": thresholds.check_overlap,
            "checkClipping": thresholds.check_clipping,
            "checkTouchTargets": thresholds.check_touch_targets,
            "checkRtl": thresholds.check_rtl or rtl,
            "minTargetPx": effective_target_px,
        },
    )
    if isinstance(raw, dict):
        return raw
    return {"viewport": {}, "document_dir": "ltr", "interactive_count": 0, "issues": []}
