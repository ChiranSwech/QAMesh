"""In-session axe-core and WCAG accessibility scanner helper for Playwright pages."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

from qamesh.engines.accessibility.geometry import run_geometry_checks
from qamesh.engines.accessibility.models import A11yRuleThresholds

BUILTIN_WCAG_EVAL_JS = r"""
() => {
  const violations = [];
  const passes = [];

  function selectorFor(el) {
    const tag = el.tagName ? el.tagName.toLowerCase() : "unknown";
    const id = el.id ? "#" + el.id : "";
    return tag + id;
  }

  function addViolation(id, impact, help, nodes) {
    if (nodes.length > 0) {
      violations.push({
        id,
        impact,
        help,
        description: help,
        tags: ["wcag2a", "wcag2aa", "qamesh-builtin"],
        nodes: nodes.slice(0, 20),
      });
    } else {
      passes.push({ id });
    }
  }

  // 1. html-has-lang
  const lang = (document.documentElement.getAttribute("lang") || "").trim();
  addViolation(
    "html-has-lang",
    "serious",
    "<html> element must have a valid lang attribute",
    lang ? [] : [{ target: ["html"], html: "<html>", failureSummary: "Missing lang attribute" }]
  );

  // 2. document-title
  const titleText = (document.title || "").trim();
  addViolation(
    "document-title",
    "serious",
    "Document must have a non-empty <title>",
    titleText
      ? []
      : [{ target: ["title"], html: "<title>", failureSummary: "Missing document title" }]
  );

  // 3. image-alt
  const badImgs = [];
  for (const img of document.querySelectorAll("img")) {
    const role = (img.getAttribute("role") || "").toLowerCase();
    const ariaHidden = img.getAttribute("aria-hidden") === "true";
    if (ariaHidden || role === "presentation" || role === "none") continue;
    if (!img.hasAttribute("alt")) {
      badImgs.push({
        target: [selectorFor(img)],
        html: img.outerHTML.slice(0, 140),
        failureSummary: "Image missing alt attribute",
      });
    }
  }
  addViolation("image-alt", "critical", "Images must have alternate text", badImgs);

  // 4. button-name
  const badButtons = [];
  for (const btn of document.querySelectorAll('button, [role="button"]')) {
    const txt = (btn.innerText || btn.textContent || "").trim();
    const ariaLabel = (btn.getAttribute("aria-label") || "").trim();
    const ariaLblBy = (btn.getAttribute("aria-labelledby") || "").trim();
    const title = (btn.getAttribute("title") || "").trim();
    if (!txt && !ariaLabel && !ariaLblBy && !title) {
      badButtons.push({
        target: [selectorFor(btn)],
        html: btn.outerHTML.slice(0, 140),
        failureSummary: "Button has no accessible name",
      });
    }
  }
  addViolation("button-name", "critical", "Buttons must have discernible text", badButtons);

  // 5. link-name
  const badLinks = [];
  for (const a of document.querySelectorAll("a[href]")) {
    const txt = (a.innerText || a.textContent || "").trim();
    const ariaLabel = (a.getAttribute("aria-label") || "").trim();
    const ariaLblBy = (a.getAttribute("aria-labelledby") || "").trim();
    const imgWithAlt = a.querySelector("img[alt]");
    if (!txt && !ariaLabel && !ariaLblBy && !(imgWithAlt && imgWithAlt.getAttribute("alt"))) {
      badLinks.push({
        target: [selectorFor(a)],
        html: a.outerHTML.slice(0, 140),
        failureSummary: "Link has no accessible text",
      });
    }
  }
  addViolation("link-name", "serious", "Links must have discernible text", badLinks);

  // 6. label (form controls)
  const badControls = [];
  const inputSel =
    'input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="reset"])';
  for (const ctrl of document.querySelectorAll(`${inputSel}, select, textarea`)) {
    const ariaLabel = (ctrl.getAttribute("aria-label") || "").trim();
    const ariaLblBy = (ctrl.getAttribute("aria-labelledby") || "").trim();
    const title = (ctrl.getAttribute("title") || "").trim();
    const id = ctrl.getAttribute("id");
    const wrappedLabel = ctrl.closest("label");
    const forLabel = id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : null;
    if (!ariaLabel && !ariaLblBy && !title && !wrappedLabel && !forLabel) {
      badControls.push({
        target: [selectorFor(ctrl)],
        html: ctrl.outerHTML.slice(0, 140),
        failureSummary: "Form element does not have an associated label",
      });
    }
  }
  addViolation("label", "critical", "Form elements must have labels", badControls);

  // 7. duplicate-id
  const seenIds = new Map();
  const dupIds = [];
  for (const el of document.querySelectorAll("[id]")) {
    const idVal = el.getAttribute("id");
    if (!idVal) continue;
    if (seenIds.has(idVal)) {
      dupIds.push({
        target: ["#" + idVal],
        html: el.outerHTML.slice(0, 140),
        failureSummary: `Duplicate id attribute value '${idVal}'`,
      });
    } else {
      seenIds.set(idVal, true);
    }
  }
  addViolation("duplicate-id", "moderate", "id attribute values must be unique", dupIds);

  // 8. tabindex
  const badTab = [];
  for (const el of document.querySelectorAll("[tabindex]")) {
    const val = parseInt(el.getAttribute("tabindex") || "0", 10);
    if (!Number.isNaN(val) && val > 0) {
      badTab.push({
        target: [selectorFor(el)],
        html: el.outerHTML.slice(0, 140),
        failureSummary: `Avoid positive tabindex (${val})`,
      });
    }
  }
  addViolation(
    "tabindex",
    "serious",
    "Elements should not have tabindex > 0",
    badTab
  );

  // 9. color-contrast (WCAG 2.1 AA luminance check)
  function parseRgb(str) {
    if (!str) return null;
    const commaMatch = /rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/.exec(str);
    if (commaMatch) {
      const alpha = commaMatch[4] !== undefined ? parseFloat(commaMatch[4]) : 1;
      return {
        r: Number(commaMatch[1]),
        g: Number(commaMatch[2]),
        b: Number(commaMatch[3]),
        a: alpha,
      };
    }
    const spaceRe = /rgba?\(\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.%]+))?\s*\)/;
    const spaceMatch = spaceRe.exec(str);
    if (spaceMatch) {
      let alpha = 1;
      if (spaceMatch[4] !== undefined) {
        const rawA = spaceMatch[4];
        alpha = rawA.endsWith("%") ? parseFloat(rawA) / 100 : parseFloat(rawA);
      }
      return {
        r: Number(spaceMatch[1]),
        g: Number(spaceMatch[2]),
        b: Number(spaceMatch[3]),
        a: alpha,
      };
    }
    const srgbRe = /color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.%]+))?\s*\)/;
    const srgbMatch = srgbRe.exec(str);
    if (srgbMatch) {
      let alpha = 1;
      if (srgbMatch[4] !== undefined) {
        const rawA = srgbMatch[4];
        alpha = rawA.endsWith("%") ? parseFloat(rawA) / 100 : parseFloat(rawA);
      }
      return {
        r: Math.round(Number(srgbMatch[1]) * 255),
        g: Math.round(Number(srgbMatch[2]) * 255),
        b: Math.round(Number(srgbMatch[3]) * 255),
        a: alpha,
      };
    }
    return null;
  }

  function luminance(c) {
    const vals = [c.r, c.g, c.b].map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2];
  }

  function effectiveBg(el) {
    let cur = el;
    while (cur) {
      const bg = parseRgb(window.getComputedStyle(cur).backgroundColor);
      if (bg && bg.a > 0.1) return bg;
      cur = cur.parentElement;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  }

  const contrastFails = [];
  const textSel = "p, span, a, button, label, h1, h2, h3, h4, h5, h6, li, td, th, dt, dd";
  const visibleTextEls = Array.from(document.querySelectorAll(textSel)).filter((el) => {
    const txt = (el.innerText || "").trim();
    if (!txt) return false;
    const style = window.getComputedStyle(el);
    return style && style.display !== "none" && style.visibility !== "hidden";
  });
  for (const el of visibleTextEls.slice(0, 200)) {
    const style = window.getComputedStyle(el);
    const fg = parseRgb(style.color);
    const bg = effectiveBg(el);
    if (!fg || !bg || fg.a === 0) continue;
    const l1 = luminance(fg);
    const l2 = luminance(bg);
    const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    const fontSize = parseFloat(style.fontSize || "16");
    const fontWeight = parseInt(style.fontWeight || "400", 10);
    const isLarge = fontSize >= 24 || (fontSize >= 18.66 && fontWeight >= 700);
    const minRatio = isLarge ? 3.0 : 4.5;
    if (ratio < minRatio) {
      contrastFails.push({
        target: [selectorFor(el)],
        html: el.outerHTML.slice(0, 140),
        failureSummary: `Contrast ratio ${ratio.toFixed(2)}:1 is below ${minRatio}:1`,
      });
    }
  }
  addViolation(
    "color-contrast",
    "serious",
    "Elements must meet minimum color contrast ratio thresholds",
    contrastFails
  );

  return {
    scanner: "qamesh-builtin-wcag",
    url: window.location.href,
    violations,
    incomplete: [],
    passes,
  };
}
"""


def resolve_axe_script_path(
    explicit_path: str | None = None,
    *,
    root_dir: Path | None = None,
) -> Path | None:
    """Locate an installed axe.min.js file if present locally (no network fetch)."""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))

    env_axe = os.environ.get("QAMESH_AXE_SCRIPT_PATH")
    if env_axe:
        candidates.append(Path(env_axe))

    if root_dir is not None:
        candidates.append(root_dir.resolve() / "node_modules" / "axe-core" / "axe.min.js")

    for parent in (Path.cwd().resolve(), *Path(__file__).resolve().parents):
        candidates.append(parent / "node_modules" / "axe-core" / "axe.min.js")

    spec = importlib.util.find_spec("axe_playwright_python")
    if spec is not None and spec.origin is not None:
        pkg_dir = Path(spec.origin).resolve().parent
        candidates.append(pkg_dir / "node_modules" / "axe-core" / "axe.min.js")
        candidates.append(pkg_dir / "axe.min.js")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def audit_playwright_page(
    page: Any,
    *,
    axe_script_path: str | None = None,
    axe_tags: list[str] | None = None,
    include_selectors: list[str] | None = None,
    exclude_selectors: list[str] | None = None,
    thresholds: A11yRuleThresholds | None = None,
    rtl: bool = False,
    min_touch_target_px: int = 24,
) -> dict[str, Any]:
    """Run in-session axe-core (or built-in WCAG evaluator) and geometry checks on Page."""
    resolved_thresholds = thresholds or A11yRuleThresholds()
    resolved_axe_path = resolve_axe_script_path(axe_script_path)

    axe_payload: dict[str, Any]
    if resolved_axe_path is not None:
        has_axe = page.evaluate("() => typeof window.axe !== 'undefined'")
        if not has_axe:
            page.add_script_tag(path=str(resolved_axe_path))
        context_arg: dict[str, Any] = {}
        if include_selectors:
            context_arg["include"] = [[sel] for sel in include_selectors]
        if exclude_selectors:
            context_arg["exclude"] = [[sel] for sel in exclude_selectors]
        run_opts: dict[str, Any] = {}
        if axe_tags:
            run_opts["runOnly"] = {"type": "tag", "values": axe_tags}
        raw_axe = page.evaluate(
            """async ({ctx, opts}) => {
              const target = (ctx.include || ctx.exclude) ? ctx : document;
              const res = await window.axe.run(target, opts);
              return {
                scanner: "axe-core",
                url: window.location.href,
                violations: res.violations || [],
                incomplete: res.incomplete || [],
                passes: (res.passes || []).map(p => ({ id: p.id })),
              };
            }""",
            {"ctx": context_arg, "opts": run_opts},
        )
        axe_payload = raw_axe if isinstance(raw_axe, dict) else {"scanner": "axe-core"}
    else:
        raw_builtin = page.evaluate(BUILTIN_WCAG_EVAL_JS)
        axe_payload = (
            raw_builtin if isinstance(raw_builtin, dict) else {"scanner": "qamesh-builtin-wcag"}
        )

    geometry_payload = run_geometry_checks(
        page,
        thresholds=resolved_thresholds,
        rtl=rtl,
        min_touch_target_px=min_touch_target_px,
    )

    violations = list(axe_payload.get("violations") or [])
    incomplete = list(axe_payload.get("incomplete") or [])
    passes = list(axe_payload.get("passes") or [])
    geom_issues = list(geometry_payload.get("issues") or [])

    return {
        "scanner": axe_payload.get("scanner", "qamesh-builtin-wcag"),
        "url": axe_payload.get("url") or page.url,
        "violations": violations,
        "incomplete": incomplete,
        "passes": passes,
        "geometry": geometry_payload,
        "counts": {
            "violations": len(violations),
            "incomplete": len(incomplete),
            "passes": len(passes),
            "geometry_issues": len(geom_issues),
        },
    }


def filter_blocking_findings(
    audit_report: dict[str, Any],
    thresholds: A11yRuleThresholds,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return blocking (axe_violations, geometry_issues) according to A11yRuleThresholds."""
    impact_set = {imp.lower() for imp in thresholds.fail_on_impacts}
    blocking_axe = [
        v
        for v in (audit_report.get("violations") or [])
        if isinstance(v, dict) and str(v.get("impact") or "").lower() in impact_set
    ]
    geom_issues = list((audit_report.get("geometry") or {}).get("issues") or [])
    blocking_geom = [i for i in geom_issues if thresholds.fail_on_geometry_issues]
    return blocking_axe, blocking_geom
