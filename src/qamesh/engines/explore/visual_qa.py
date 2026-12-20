"""Bounding-box and screenshot Visual QA analyzer for Phase 6 exploration & audits."""

from __future__ import annotations

import hashlib
import struct
import zlib
from collections.abc import Mapping, Sequence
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
  const controlSel =
    'button, a[href], input:not([type="hidden"]), ' +
    'select, textarea, [role="button"], [role="link"]';
  const controls = Array.from(
    document.querySelectorAll(controlSel)
  ).filter((el) => {
    const style = window.getComputedStyle(el);
    return style && style.display !== "none" && style.visibility !== "hidden";
  });
  for (const el of controls.slice(0, 120)) {
    const style = window.getComputedStyle(el);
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


SUPPORTED_PNG_COLOR_TYPES: dict[int, str] = {
    0: "8-bit Grayscale (optional tRNS transparency)",
    2: "8-bit RGB (optional tRNS transparency)",
    3: "8-bit Indexed Palette (requires PLTE, optional tRNS alpha)",
    4: "8-bit Grayscale+Alpha",
    6: "8-bit RGBA",
}
MAX_PNG_DIMENSION = 16384
MAX_PNG_PIXELS = 40_000_000
MAX_PNG_COMPRESSED_BYTES = 50 * 1024 * 1024
MAX_PNG_DECOMPRESSED_BYTES = MAX_PNG_PIXELS * 4 + MAX_PNG_DIMENSION


class UnsupportedPNGError(ValueError):
    """Raised when image bytes are corrupt, oversized, or use unsupported PNG features."""


def read_png_dimensions(png_bytes: bytes) -> tuple[int, int] | None:
    """Parse width and height from a PNG IHDR chunk cleanly in pure Python."""
    if len(png_bytes) < 24 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    if png_bytes[12:16] != b"IHDR":
        return None
    width, height = struct.unpack("!II", png_bytes[16:24])
    return int(width), int(height)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack("!I", len(data)) + chunk_type + data + struct.pack("!I", crc)


def encode_rgba_png(width: int, height: int, rgba: bytes | bytearray) -> bytes:
    """Encode tight RGBA bytes into an uncompressed-filter PNG byte buffer."""
    if width <= 0 or height <= 0:
        raise ValueError("PNG width and height must be positive")
    stride = width * 4
    if len(rgba) != stride * height:
        raise ValueError(f"Expected {stride * height} RGBA bytes, got {len(rgba)}")

    raw = bytearray((stride + 1) * height)
    mv = memoryview(rgba)
    for y in range(height):
        row_out = y * (stride + 1)
        row_in = y * stride
        raw[row_out] = 0
        raw[row_out + 1 : row_out + 1 + stride] = mv[row_in : row_in + stride]

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _unfilter_scanlines(
    raw: bytes,
    width: int,
    height: int,
    bpp: int,
) -> bytearray | None:
    stride = width * bpp
    expected_len = (stride + 1) * height
    if len(raw) < expected_len:
        return None

    out = bytearray(stride * height)
    prev = bytearray(stride)
    for y in range(height):
        in_start = y * (stride + 1)
        ftype = raw[in_start]
        scan = raw[in_start + 1 : in_start + 1 + stride]
        recon = bytearray(stride)

        if ftype == 0:
            recon[:] = scan
        elif ftype == 1:
            for i in range(stride):
                a = recon[i - bpp] if i >= bpp else 0
                recon[i] = (scan[i] + a) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                recon[i] = (scan[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = recon[i - bpp] if i >= bpp else 0
                b = prev[i]
                recon[i] = (scan[i] + ((a + b) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = recon[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                recon[i] = (scan[i] + pr) & 0xFF
        else:
            return None

        out_start = y * stride
        out[out_start : out_start + stride] = recon
        prev = recon
    return out


def _parse_png_chunks(
    png_bytes: bytes,
) -> tuple[int, int, int, int, int, bytes, bytes, list[bytes]]:
    if len(png_bytes) < 33 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        raise UnsupportedPNGError("Input is not a valid PNG signature/container.")

    width = 0
    height = 0
    bit_depth = 0
    color_type = 0
    interlace = 0
    has_ihdr = False
    plte = b""
    trns = b""
    idat_chunks: list[bytes] = []
    compressed_total = 0

    pos = 8
    while pos + 12 <= len(png_bytes):
        length = struct.unpack("!I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        if data_end + 4 > len(png_bytes):
            raise UnsupportedPNGError(
                f"Truncated PNG chunk '{ctype.decode('latin1', errors='replace')}'."
            )
        cdata = png_bytes[data_start:data_end]
        if ctype == b"IHDR":
            if len(cdata) != 13:
                raise UnsupportedPNGError("Invalid PNG IHDR chunk length.")
            width, height, bit_depth, color_type, compression, filter_m, interlace = struct.unpack(
                "!IIBBBBB", cdata
            )
            if compression != 0 or filter_m != 0:
                raise UnsupportedPNGError(
                    f"Unsupported PNG compression={compression} or filter={filter_m}."
                )
            has_ihdr = True
        elif ctype == b"PLTE":
            plte = cdata
        elif ctype == b"tRNS":
            trns = cdata
        elif ctype == b"IDAT":
            compressed_total += length
            if compressed_total > MAX_PNG_COMPRESSED_BYTES:
                raise UnsupportedPNGError(
                    f"Compressed PNG IDAT payload ({compressed_total} bytes) exceeds limit "
                    f"of {MAX_PNG_COMPRESSED_BYTES} bytes."
                )
            idat_chunks.append(cdata)
        elif ctype == b"IEND":
            break
        pos = data_end + 4

    if not has_ihdr or width <= 0 or height <= 0:
        raise UnsupportedPNGError("PNG missing valid positive IHDR dimensions.")
    if width > MAX_PNG_DIMENSION or height > MAX_PNG_DIMENSION:
        raise UnsupportedPNGError(
            f"PNG size {width}x{height} exceeds maximum dimension ({MAX_PNG_DIMENSION})."
        )
    if width * height > MAX_PNG_PIXELS:
        raise UnsupportedPNGError(
            f"PNG pixel count {width * height} exceeds maximum limit of {MAX_PNG_PIXELS} pixels."
        )
    if bit_depth != 8:
        raise UnsupportedPNGError(
            f"Unsupported PNG bit depth {bit_depth}; only 8-bit PNGs are supported."
        )
    if interlace != 0:
        raise UnsupportedPNGError(
            f"Unsupported PNG interlace mode {interlace}; Adam7 interlaced PNGs are not supported."
        )
    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    bpp = bpp_map.get(color_type)
    if bpp is None:
        raise UnsupportedPNGError(
            f"Unsupported PNG color_type={color_type}; supported color types: "
            f"{sorted(SUPPORTED_PNG_COLOR_TYPES)}."
        )
    if color_type == 3 and not plte:
        raise UnsupportedPNGError(
            "Indexed PNG (color_type=3) is missing required PLTE palette chunk."
        )
    if not idat_chunks:
        raise UnsupportedPNGError("PNG contains no IDAT image data chunks.")

    return width, height, color_type, bpp, interlace, plte, trns, idat_chunks


def decode_png_rgba(png_bytes: bytes) -> tuple[int, int, bytearray]:
    """Decode validated non-interlaced 8-bit PNG (color types 0, 2, 3, 4, 6) into RGBA bytes.

    Raises UnsupportedPNGError on non-PNG inputs, unsupported bit depths/interlacing/color types,
    excessive image dimensions, or bounded zlib decompression errors/bombs.
    """
    width, height, color_type, bpp, _interlace, plte, trns, idat_chunks = _parse_png_chunks(
        png_bytes
    )

    expected_raw_bytes = (width * bpp + 1) * height
    if expected_raw_bytes > MAX_PNG_DECOMPRESSED_BYTES:
        raise UnsupportedPNGError(
            f"Decoded PNG scanline buffer ({expected_raw_bytes} bytes) exceeds limit "
            f"({MAX_PNG_DECOMPRESSED_BYTES} bytes)."
        )

    compressed = b"".join(idat_chunks)
    decomp = zlib.decompressobj()
    try:
        raw = decomp.decompress(compressed, expected_raw_bytes)
        if not decomp.eof or decomp.unconsumed_tail:
            raise UnsupportedPNGError(
                "PNG IDAT decompression exceeded scanline bound (decompression bomb)."
            )
    except zlib.error as exc:
        raise UnsupportedPNGError(f"Corrupt PNG IDAT zlib stream: {exc}") from exc

    unfiltered = _unfilter_scanlines(raw, width, height, bpp)
    if unfiltered is None:
        raise UnsupportedPNGError("Unsupported or truncated PNG scanline filter data.")

    if color_type == 6:
        return width, height, unfiltered

    pixel_count = width * height
    rgba = bytearray(pixel_count * 4)
    if color_type == 2:
        has_trns = len(trns) >= 6
        tr_r, tr_g, tr_b = (
            tuple(v & 0xFF for v in struct.unpack("!HHH", trns[:6])) if has_trns else (-1, -1, -1)
        )
        for i in range(pixel_count):
            s = i * 3
            d = i * 4
            r, g, b = unfiltered[s], unfiltered[s + 1], unfiltered[s + 2]
            rgba[d] = r
            rgba[d + 1] = g
            rgba[d + 2] = b
            rgba[d + 3] = 0 if has_trns and (r, g, b) == (tr_r, tr_g, tr_b) else 255
    elif color_type == 0:
        has_trns_gray = len(trns) >= 2
        tr_gray = (struct.unpack("!H", trns[:2])[0] & 0xFF) if has_trns_gray else -1
        for i in range(pixel_count):
            v = unfiltered[i]
            d = i * 4
            rgba[d] = v
            rgba[d + 1] = v
            rgba[d + 2] = v
            rgba[d + 3] = 0 if has_trns_gray and v == tr_gray else 255
    elif color_type == 4:
        for i in range(pixel_count):
            s = i * 2
            d = i * 4
            v = unfiltered[s]
            rgba[d] = v
            rgba[d + 1] = v
            rgba[d + 2] = v
            rgba[d + 3] = unfiltered[s + 1]
    elif color_type == 3:
        plte_entries = len(plte) // 3
        for i in range(pixel_count):
            idx = unfiltered[i]
            d = i * 4
            if idx < plte_entries:
                rgba[d] = plte[idx * 3]
                rgba[d + 1] = plte[idx * 3 + 1]
                rgba[d + 2] = plte[idx * 3 + 2]
                rgba[d + 3] = trns[idx] if idx < len(trns) else 255
            else:
                rgba[d + 3] = 255
    return width, height, rgba


def _build_ignore_mask(
    width: int,
    height: int,
    ignore_regions: Sequence[Mapping[str, float | int]] | None,
) -> tuple[bytearray | None, int]:
    if not ignore_regions:
        return None, 0
    mask = bytearray(width * height)
    for region in ignore_regions:
        raw_x = region.get("x", region.get("left", 0))
        raw_y = region.get("y", region.get("top", 0))
        raw_w = region.get("width", 0)
        raw_h = region.get("height", 0)
        x0 = max(0, min(width, int(float(raw_x))))
        y0 = max(0, min(height, int(float(raw_y))))
        x1 = max(0, min(width, round(float(raw_x) + float(raw_w))))
        y1 = max(0, min(height, round(float(raw_y) + float(raw_h))))
        span = x1 - x0
        if span <= 0 or y1 <= y0:
            continue
        ones = b"\x01" * span
        for y in range(y0, y1):
            start = y * width + x0
            mask[start : start + span] = ones
    return mask, sum(mask)


def _collect_selector_regions(page: Any, selectors: Sequence[str]) -> list[dict[str, float]]:
    if not selectors:
        return []
    try:
        raw = page.evaluate(
            """(selectors) => {
                const dpr = window.devicePixelRatio || 1;
                const sx = window.scrollX || 0;
                const sy = window.scrollY || 0;
                const regions = [];
                for (const sel of selectors) {
                    try {
                        for (const el of document.querySelectorAll(sel)) {
                            const r = el.getBoundingClientRect();
                            if (r.width > 0 && r.height > 0) {
                                regions.push({
                                    x: (r.left + sx) * dpr,
                                    y: (r.top + sy) * dpr,
                                    width: r.width * dpr,
                                    height: r.height * dpr,
                                });
                            }
                        }
                    } catch (_e) {}
                }
                return regions;
            }""",
            list(selectors),
        )
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, float]] = []
    for item in raw:
        if isinstance(item, dict):
            out.append(
                {
                    "x": float(item.get("x", 0.0)),
                    "y": float(item.get("y", 0.0)),
                    "width": float(item.get("width", 0.0)),
                    "height": float(item.get("height", 0.0)),
                }
            )
    return out


def compare_png_screenshots(
    current_png: bytes,
    baseline_path: Path,
    *,
    pixel_threshold: int = 8,
    max_diff_ratio: float = 0.01,
    ignore_regions: Sequence[Mapping[str, float | int]] | None = None,
    diff_output_path: Path | None = None,
) -> dict[str, Any]:
    """Compare PNG screenshots using decoded RGBA pixels, tolerance, and masked regions."""
    if not baseline_path.is_file():
        return {"compared": False, "reason": f"Baseline screenshot not found: {baseline_path}"}

    baseline_png = baseline_path.read_bytes()
    cur_dims = read_png_dimensions(current_png)
    base_dims = read_png_dimensions(baseline_png)
    try:
        _parse_png_chunks(current_png)
        _parse_png_chunks(baseline_png)
    except UnsupportedPNGError as exc:
        return {
            "compared": False,
            "unsupported_format": True,
            "identical": False,
            "dimension_mismatch": False,
            "error_type": type(exc).__name__,
            "reason": str(exc),
            "pixel_threshold": pixel_threshold,
            "max_diff_ratio": max_diff_ratio,
            "current_dimensions": cur_dims,
            "baseline_dimensions": base_dims,
        }

    cur_sha = hashlib.sha256(current_png).hexdigest()
    base_sha = hashlib.sha256(baseline_png).hexdigest()

    if cur_sha == base_sha:
        return {
            "compared": True,
            "identical": True,
            "dimension_mismatch": False,
            "diff_ratio": 0.0,
            "exceeds_threshold": False,
            "pixel_threshold": pixel_threshold,
            "max_diff_ratio": max_diff_ratio,
            "masked_pixels": 0,
            "changed_pixels": 0,
            "current_dimensions": cur_dims,
            "baseline_dimensions": base_dims,
        }

    if cur_dims != base_dims or cur_dims is None:
        return {
            "compared": True,
            "identical": False,
            "dimension_mismatch": True,
            "diff_ratio": 1.0,
            "exceeds_threshold": True,
            "pixel_threshold": pixel_threshold,
            "max_diff_ratio": max_diff_ratio,
            "current_dimensions": cur_dims,
            "baseline_dimensions": base_dims,
        }

    try:
        cur_decoded = decode_png_rgba(current_png)
        base_decoded = decode_png_rgba(baseline_png)
    except UnsupportedPNGError as exc:
        return {
            "compared": False,
            "unsupported_format": True,
            "identical": False,
            "dimension_mismatch": False,
            "error_type": type(exc).__name__,
            "reason": str(exc),
            "pixel_threshold": pixel_threshold,
            "max_diff_ratio": max_diff_ratio,
            "current_dimensions": cur_dims,
            "baseline_dimensions": base_dims,
        }

    width, height, cur_rgba = cur_decoded
    _, _, base_rgba = base_decoded
    total_pixels = width * height
    mask, masked_pixels = _build_ignore_mask(width, height, ignore_regions)
    active_pixels = max(1, total_pixels - masked_pixels)

    changed_pixels = 0
    diff_rgba = bytearray(len(cur_rgba)) if diff_output_path is not None else None
    cur_mv = memoryview(cur_rgba)
    base_mv = memoryview(base_rgba)

    for idx in range(total_pixels):
        off = idx * 4
        if mask is not None and mask[idx]:
            if diff_rgba is not None:
                # Tint masked dynamic regions cyan
                diff_rgba[off] = cur_mv[off] // 3
                diff_rgba[off + 1] = min(255, cur_mv[off + 1] // 2 + 90)
                diff_rgba[off + 2] = min(255, cur_mv[off + 2] // 2 + 120)
                diff_rgba[off + 3] = 255
            continue

        dr = abs(cur_mv[off] - base_mv[off])
        dg = abs(cur_mv[off + 1] - base_mv[off + 1])
        db = abs(cur_mv[off + 2] - base_mv[off + 2])
        da = abs(cur_mv[off + 3] - base_mv[off + 3])
        delta = max(dr, dg, db, da)
        if delta > pixel_threshold:
            changed_pixels += 1
            if diff_rgba is not None:
                diff_rgba[off] = 255
                diff_rgba[off + 1] = 40
                diff_rgba[off + 2] = 120
                diff_rgba[off + 3] = 255
        elif diff_rgba is not None:
            # Dim unchanged regions so regressions stand out visually
            diff_rgba[off] = cur_mv[off] // 3
            diff_rgba[off + 1] = cur_mv[off + 1] // 3
            diff_rgba[off + 2] = cur_mv[off + 2] // 3
            diff_rgba[off + 3] = 255

    ratio = round(changed_pixels / active_pixels, 6)
    identical = changed_pixels == 0
    exceeds = ratio > max_diff_ratio
    diff_path_str: str | None = None
    if diff_rgba is not None and diff_output_path is not None and not identical:
        diff_output_path.parent.mkdir(parents=True, exist_ok=True)
        diff_output_path.write_bytes(encode_rgba_png(width, height, diff_rgba))
        diff_path_str = str(diff_output_path)

    result: dict[str, Any] = {
        "compared": True,
        "identical": identical,
        "dimension_mismatch": False,
        "diff_ratio": 0.0 if identical else ratio,
        "exceeds_threshold": exceeds,
        "pixel_threshold": pixel_threshold,
        "max_diff_ratio": max_diff_ratio,
        "masked_pixels": masked_pixels,
        "changed_pixels": changed_pixels,
        "active_pixels": active_pixels,
        "current_dimensions": cur_dims,
        "baseline_dimensions": base_dims,
    }
    if diff_path_str is not None:
        result["diff_path"] = diff_path_str
    return result


def analyze_page_visual_qa(
    page: Any,
    *,
    screenshot_bytes: bytes | None = None,
    baseline_screenshot_path: Path | None = None,
    rtl: bool = False,
    min_touch_target_px: int = 24,
    ignore_selectors: Sequence[str] | None = None,
    ignore_regions: Sequence[Mapping[str, float | int]] | None = None,
    pixel_threshold: int = 8,
    max_diff_ratio: float = 0.01,
    diff_output_path: Path | None = None,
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
            combined_regions: list[Mapping[str, float | int]] = list(ignore_regions or [])
            if ignore_selectors:
                combined_regions.extend(_collect_selector_regions(page, ignore_selectors))
            shot_comparison = compare_png_screenshots(
                screenshot_bytes,
                baseline_screenshot_path,
                pixel_threshold=pixel_threshold,
                max_diff_ratio=max_diff_ratio,
                ignore_regions=combined_regions,
                diff_output_path=diff_output_path,
            )
            if shot_comparison.get("unsupported_format"):
                combined_issues.append(
                    {
                        "check": "visual_format_error",
                        "severity": "serious",
                        "element": "viewport",
                        "message": str(
                            shot_comparison.get("reason")
                            or "Unsupported screenshot image format for visual comparison"
                        ),
                    }
                )
            elif shot_comparison.get("compared") and (
                shot_comparison.get("exceeds_threshold")
                or shot_comparison.get("dimension_mismatch")
            ):
                regression_issue: dict[str, Any] = {
                    "check": "visual_regression",
                    "severity": "serious",
                    "element": "viewport",
                    "message": (
                        f"Screenshot differs from baseline '{baseline_screenshot_path.name}' "
                        f"(diff_ratio={shot_comparison.get('diff_ratio')}, "
                        f"max_diff_ratio={max_diff_ratio})"
                    ),
                    "diff_ratio": shot_comparison.get("diff_ratio"),
                }
                if shot_comparison.get("diff_path"):
                    regression_issue["diff_path"] = shot_comparison["diff_path"]
                combined_issues.append(regression_issue)
        else:
            shot_comparison = {"compared": False, "dimensions": dims}

    return {
        "url": page.url,
        "viewport": geom.get("viewport", {}),
        "issue_count": len(combined_issues),
        "issues": combined_issues,
        "screenshot_analysis": shot_comparison,
    }
