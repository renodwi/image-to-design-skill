#!/usr/bin/env python3
"""Helper CLI for image palette extraction and WCAG 2.x contrast verification.

Modes:
  1. Image palette extraction:
     python scripts/extract_palette.py --image path/to/ui.png --top 8
  2. WCAG contrast ratio check (2 or more HEX colors, or fg@alpha over opaque bg):
     python scripts/extract_palette.py --contrast "#111827" "#FFFFFF"
  3. Semi-transparent / color-mix() blend contrast check (100% stdlib):
     python scripts/extract_palette.py --blend "#EF4444" 12% "#FFFFFF" --text "#991B1B"
"""

from __future__ import annotations

import argparse
from collections import Counter
import colorsys
from dataclasses import dataclass
import itertools
import json
import math
import re
import sys
from typing import Any, Iterable
import warnings

HEX_PATTERN = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
HEX_ALPHA_PATTERN = re.compile(r"^#?([0-9a-fA-F]{4}|[0-9a-fA-F]{8})$")
MAX_TOP = 256
MAX_IMAGE_DIM = 400
MAX_SAMPLE_PIXELS = MAX_IMAGE_DIM * MAX_IMAGE_DIM
MAX_INPUT_PIXELS = 50_000_000
MIN_SHORT_DIM = 240
MAX_LONG_DIM = 2000
FINE_BIN_THRESHOLD = 1500
MERGE_DELTA_E = 7.0
DIVERSITY_DELTA_E = 14.0
ACCENT_DISTINCT_DELTA_E = 18.0
MIN_ACCENT_CHROMA = 25.0
MIN_ACCENT_SATURATION = 0.35
MUTED_ACCENT_CHROMA = 14.0
MUTED_ACCENT_SATURATION = 0.18
MUTED_ACCENT_CONTRAST = 3.0
MONOCHROME_ACCENT_CONTRAST = 4.5
MIN_ACCENT_RATIO = 0.001
MIN_ACCENT_PIXELS = 3
FLAT_PEAK_RATIO = 0.65
COARSE_FLAT_PEAK_RATIO = 0.45
MAJOR_SOLID_RATIO = 0.05


@dataclass
class _ColorCluster:
    rep_rgb: tuple[int, int, int]
    lab: tuple[float, float, float]
    count: int
    rep_count: int
    bin_count: int
    chroma: float
    saturation: float
    luminance: float


def _rgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    """Convert sRGB (0..255) tuple to CIELAB (L*, a*, b*)."""
    linear: list[float] = []
    for channel in rgb:
        srgb = channel / 255.0
        linear.append(
            srgb / 12.92 if srgb <= 0.04045 else ((srgb + 0.055) / 1.055) ** 2.4
        )
    r_lin, g_lin, b_lin = linear
    x = (r_lin * 0.4124564 + g_lin * 0.3575761 + b_lin * 0.1804375) / 0.95047
    y = (r_lin * 0.2126729 + g_lin * 0.7151522 + b_lin * 0.0721750) / 1.00000
    z = (r_lin * 0.0193339 + g_lin * 0.1191920 + b_lin * 0.9503041) / 1.08883

    def _f(value: float) -> float:
        return value ** (1.0 / 3.0) if value > 0.008856 else (7.787 * value) + (16.0 / 116.0)

    fx, fy, fz = _f(x), _f(y), _f(z)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def _delta_e(lab_a: tuple[float, float, float], lab_b: tuple[float, float, float]) -> float:
    """Calculate CIE76 Delta E perceptual distance between two CIELAB colors."""
    return math.sqrt(
        (lab_a[0] - lab_b[0]) ** 2
        + (lab_a[1] - lab_b[1]) ** 2
        + (lab_a[2] - lab_b[2]) ** 2
    )


def _hsl_saturation(rgb: tuple[int, int, int]) -> float:
    """Return HSL saturation (0.0..1.0) for an sRGB color."""
    r, g, b = rgb
    _h, _l, sat = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    return sat


def normalize_hex(value: str) -> str:
    """Validate and normalize a 3- or 6-digit HEX color to uppercase #RRGGBB."""
    match = HEX_PATTERN.match(value.strip())
    if not match:
        raise ValueError(f"Kode HEX tidak valid: '{value}'. Gunakan format #RGB atau #RRGGBB.")
    raw = match.group(1).upper()
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    return f"#{raw}"


def parse_alpha(value: str) -> float:
    """Parse opacity/mix ratio as percentage ('12%') or unit float ('0.12') in [0.0, 1.0]."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Nilai opasitas/rasio tidak boleh kosong.")
    is_percent = cleaned.endswith("%")
    num_str = cleaned[:-1].strip() if is_percent else cleaned
    try:
        numeric = float(num_str)
    except ValueError as exc:
        raise ValueError(
            f"Rasio opasitas/campuran tidak valid: '{value}'. Gunakan persen (mis. 12%) atau desimal (0.12)."
        ) from exc
    if not math.isfinite(numeric):
        raise ValueError(f"Rasio opasitas/campuran tidak valid: '{value}'.")
    alpha = numeric / 100.0 if is_percent else numeric
    if alpha < 0.0 or alpha > 1.0:
        raise ValueError(
            f"Rasio opasitas/campuran di luar rentang 0..1 (0%..100%): '{value}'."
        )
    return alpha


def parse_color_with_alpha(value: str) -> tuple[str, float | None]:
    """Parse '#RRGGBB', '#RRGGBBAA'/'#RGBA', or '<hex>@<alpha_or_pct>'."""
    cleaned = value.strip()
    if "@" in cleaned:
        hex_part, alpha_part = cleaned.split("@", 1)
        return normalize_hex(hex_part), parse_alpha(alpha_part)

    alpha_match = HEX_ALPHA_PATTERN.match(cleaned)
    if alpha_match:
        raw = alpha_match.group(1).upper()
        if len(raw) == 4:
            raw = "".join(ch * 2 for ch in raw)
        return f"#{raw[:6]}", int(raw[6:8], 16) / 255.0

    return normalize_hex(cleaned), None


def blend_srgb(fg_hex: str, alpha: float, bg_hex: str) -> str:
    """Composite an sRGB foreground color at alpha (0..1) over an opaque sRGB background."""
    if not math.isfinite(alpha) or alpha < 0.0 or alpha > 1.0:
        raise ValueError(f"Alpha harus berada di antara 0.0 dan 1.0 (diterima: {alpha}).")
    fg_r, fg_g, fg_b = hex_to_rgb(fg_hex)
    bg_r, bg_g, bg_b = hex_to_rgb(bg_hex)
    out_r = max(0, min(255, round(alpha * fg_r + (1.0 - alpha) * bg_r)))
    out_g = max(0, min(255, round(alpha * fg_g + (1.0 - alpha) * bg_g)))
    out_b = max(0, min(255, round(alpha * fg_b + (1.0 - alpha) * bg_b)))
    return rgb_to_hex((out_r, out_g, out_b))


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Convert normalized #RRGGBB string to (r, g, b) integers in 0..255."""
    cleaned = normalize_hex(hex_color).lstrip("#")
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    """Convert (r, g, b) integers in 0..255 to uppercase #RRGGBB."""
    r, g, b = rgb
    return f"#{r:02X}{g:02X}{b:02X}"


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """Calculate WCAG 2.x relative luminance for an sRGB color."""
    channels = []
    for value in rgb:
        srgb = value / 255.0
        linear = srgb / 12.92 if srgb <= 0.04045 else ((srgb + 0.055) / 1.055) ** 2.4
        channels.append(linear)
    r_lin, g_lin, b_lin = channels
    return 0.2126 * r_lin + 0.7152 * g_lin + 0.0722 * b_lin


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    """Calculate exact WCAG contrast ratio between two HEX colors."""
    lum_a = relative_luminance(hex_to_rgb(hex_a))
    lum_b = relative_luminance(hex_to_rgb(hex_b))
    lighter = max(lum_a, lum_b)
    darker = min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


def classify_luminance(luminance: float) -> str:
    """Classify WCAG relative luminance into 'dark', 'mid', or 'light'."""
    if luminance < 0.15:
        return "dark"
    if luminance < 0.55:
        return "mid"
    return "light"


def evaluate_wcag_aa(ratio: float) -> tuple[bool, bool]:
    """Return (passes_normal_text, passes_large_or_ui) for WCAG AA."""
    return ratio >= 4.5, ratio >= 3.0


def _build_candidates(
    exact_counts: Counter[tuple[int, int, int]],
) -> tuple[list[tuple[int, tuple[int, int, int], int]], bool]:
    """Build (peak_count, rep_rgb, bin_count) candidates preserving exact solid peaks."""
    is_coarse = len(exact_counts) > FINE_BIN_THRESHOLD
    if not is_coarse:
        candidates = [(count, rgb, count) for rgb, count in exact_counts.items()]
    else:
        bins: dict[tuple[int, int, int], list[tuple[tuple[int, int, int], int]]] = {}
        for rgb, count in exact_counts.items():
            key = (rgb[0] >> 2, rgb[1] >> 2, rgb[2] >> 2)
            bins.setdefault(key, []).append((rgb, count))

        candidates = []
        for members in bins.values():
            total_bin = sum(count for _rgb, count in members)
            rep_rgb, rep_count = max(
                members, key=lambda item: (item[1], (-item[0][0], -item[0][1], -item[0][2]))
            )
            candidates.append((rep_count, rep_rgb, total_bin))

    candidates.sort(key=lambda item: (-item[0], -item[2], item[1]))
    return candidates, is_coarse


def _cluster_colors(
    exact_counts: Counter[tuple[int, int, int]],
) -> tuple[list[_ColorCluster], bool]:
    """Merge perceptually close shades while anchoring clusters to exact flat peaks."""
    candidates, is_coarse = _build_candidates(exact_counts)
    clusters: list[_ColorCluster] = []

    for rep_count, rgb, bin_count in candidates:
        lab = _rgb_to_lab(rgb)
        best_cluster: _ColorCluster | None = None
        best_dist = MERGE_DELTA_E + 1.0

        for cluster in clusters:
            dist = _delta_e(lab, cluster.lab)
            if dist <= MERGE_DELTA_E and dist < best_dist:
                best_dist = dist
                best_cluster = cluster

        if best_cluster is not None:
            best_cluster.count += bin_count
        else:
            clusters.append(
                _ColorCluster(
                    rep_rgb=rgb,
                    lab=lab,
                    count=bin_count,
                    rep_count=rep_count,
                    bin_count=bin_count,
                    chroma=math.hypot(lab[1], lab[2]),
                    saturation=_hsl_saturation(rgb),
                    luminance=relative_luminance(rgb),
                )
            )

    clusters.sort(key=lambda c: (-c.count, c.rep_rgb))
    return clusters, is_coarse


def _select_top_clusters(
    clusters: list[_ColorCluster],
    top: int,
    total_pixels: int,
    is_coarse: bool = False,
) -> list[_ColorCluster]:
    """Select top clusters balancing dominance, gradient deduplication, and small accents."""
    if len(clusters) <= top:
        return sorted(clusters, key=lambda c: (-c.count, rgb_to_hex(c.rep_rgb)))

    min_accent_pixels = max(MIN_ACCENT_PIXELS, int(total_pixels * MIN_ACCENT_RATIO))
    base_luminance = clusters[0].luminance

    def contrast_vs_base(cluster: _ColorCluster) -> float:
        lighter = max(cluster.luminance, base_luminance)
        darker = min(cluster.luminance, base_luminance)
        return (lighter + 0.05) / (darker + 0.05)

    def is_flat_solid(cluster: _ColorCluster) -> bool:
        if is_coarse:
            return (
                (cluster.bin_count / cluster.count) >= COARSE_FLAT_PEAK_RATIO
                and cluster.bin_count >= 2
            )
        return (cluster.rep_count / cluster.count) >= FLAT_PEAK_RATIO and cluster.rep_count >= 2

    def is_major_flat(cluster: _ColorCluster) -> bool:
        return is_flat_solid(cluster) and (cluster.count / total_pixels) >= 0.01

    def is_chromatic_accent(cluster: _ColorCluster) -> bool:
        return (
            cluster.chroma >= MIN_ACCENT_CHROMA
            and cluster.saturation >= MIN_ACCENT_SATURATION
        )

    def is_muted_accent(cluster: _ColorCluster) -> bool:
        return (
            cluster.chroma >= MUTED_ACCENT_CHROMA
            and cluster.saturation >= MUTED_ACCENT_SATURATION
            and contrast_vs_base(cluster) >= MUTED_ACCENT_CONTRAST
        )

    def is_monochrome_accent(cluster: _ColorCluster) -> bool:
        return is_flat_solid(cluster) and contrast_vs_base(cluster) >= MONOCHROME_ACCENT_CONTRAST

    def is_qualifying_accent(cluster: _ColorCluster) -> bool:
        return cluster.count >= min_accent_pixels and (
            is_chromatic_accent(cluster)
            or is_muted_accent(cluster)
            or is_monochrome_accent(cluster)
        )

    selected: list[tuple[int, _ColorCluster]] = []
    selected_ids: set[int] = set()

    # Pass 1: dominant base + distinct flat blocks + non-redundant gradient representatives
    for idx, cluster in enumerate(clusters):
        if idx == 0 or is_major_flat(cluster) or all(
            _delta_e(cluster.lab, chosen.lab) >= DIVERSITY_DELTA_E for _i, chosen in selected
        ):
            selected.append((idx, cluster))
            selected_ids.add(idx)
            if len(selected) == top:
                break

    # Pass 2: ensure small UI accents (chromatic, muted editorial, or high-contrast monochrome CTAs)
    if top >= 3:
        accent_quota = max(1, top // 3)
        accent_candidates = [
            (idx, cluster)
            for idx, cluster in enumerate(clusters)
            if idx not in selected_ids and is_qualifying_accent(cluster)
        ]
        accent_candidates.sort(
            key=lambda item: (
                not is_flat_solid(item[1]),
                not is_chromatic_accent(item[1]),
                not is_muted_accent(item[1]),
                -item[1].count,
                item[1].rep_rgb,
            )
        )

        promoted = 0
        for idx, accent in accent_candidates:
            if any(_delta_e(accent.lab, chosen.lab) < ACCENT_DISTINCT_DELTA_E for _i, chosen in selected):
                continue

            if len(selected) < top:
                selected.append((idx, accent))
                selected_ids.add(idx)
                promoted += 1
                continue

            if promoted >= accent_quota:
                break

            # Prefer evicting a non-flat gradient slice; otherwise a minor (<5%) non-accent cluster
            non_flat_slots = [
                (pos, chosen)
                for pos, (_c_idx, chosen) in enumerate(selected[1:], start=1)
                if not is_flat_solid(chosen)
                and (is_flat_solid(accent) or not is_qualifying_accent(chosen))
            ]
            evict_pos: int | None = None
            if non_flat_slots:
                evict_pos = min(non_flat_slots, key=lambda item: item[1].count)[0]
            else:
                minor_slots = [
                    (pos, chosen)
                    for pos, (_c_idx, chosen) in enumerate(selected[1:], start=1)
                    if not is_qualifying_accent(chosen)
                    and (chosen.count / total_pixels) < MAJOR_SOLID_RATIO
                ]
                if minor_slots:
                    evict_pos = min(minor_slots, key=lambda item: item[1].count)[0]

            if evict_pos is not None:
                old_idx, _old_cluster = selected[evict_pos]
                selected_ids.remove(old_idx)
                selected[evict_pos] = (idx, accent)
                selected_ids.add(idx)
                promoted += 1

    # Pass 3: fill any remaining slots by raw pixel count
    if len(selected) < top:
        for idx, cluster in enumerate(clusters):
            if idx not in selected_ids:
                selected.append((idx, cluster))
                selected_ids.add(idx)
                if len(selected) == top:
                    break

    chosen_clusters = [cluster for _idx, cluster in selected]
    chosen_clusters.sort(key=lambda c: (-c.count, rgb_to_hex(c.rep_rgb)))
    return chosen_clusters


def _compute_sample_size(width: int, height: int) -> tuple[int, int]:
    """Compute resize dimensions that bound pixels while preserving thin UI strokes on tall screenshots."""
    if width <= 0 or height <= 0:
        raise ValueError("Dimensi gambar tidak valid.")
    if width <= MAX_IMAGE_DIM and height <= MAX_IMAGE_DIM:
        return width, height

    long_side = max(width, height)
    short_side = min(width, height)
    if width * height <= MAX_SAMPLE_PIXELS and long_side <= MAX_LONG_DIM:
        return width, height

    scale = math.sqrt(MAX_SAMPLE_PIXELS / (width * height))
    target_short = min(short_side, MIN_SHORT_DIM)
    if short_side * scale < target_short:
        scale = target_short / short_side

    scale = min(scale, MAX_LONG_DIM / long_side, 1.0)
    return max(1, round(width * scale)), max(1, round(height * scale))


def extract_palette(image_path: str, top: int) -> list[tuple[str, float, int]]:
    """Extract top dominant HEX colors and percentages deterministically."""
    if top < 1 or top > MAX_TOP:
        raise ValueError(f"--top harus berada di antara 1 dan {MAX_TOP} (diterima: {top}).")

    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "Dependensi 'Pillow' belum terpasang. Pasang terlebih dahulu dengan: pip install pillow"
        ) from exc

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(image_path) as img:
                if img.width <= 0 or img.height <= 0:
                    raise ValueError("Dimensi gambar tidak valid.")
                pixel_count = img.width * img.height
                if pixel_count > MAX_INPUT_PIXELS:
                    raise ValueError(
                        f"Dimensi gambar terlalu besar ({img.width}x{img.height} = {pixel_count:,} piksel); "
                        f"batas aman maksimum adalah {MAX_INPUT_PIXELS:,} piksel (decompression bomb guard). "
                        "Perkecil resolusi gambar terlebih dahulu."
                    )

                # Convert to RGBA before downsampling so palette-mode ("P") indexed transparency is preserved
                rgba = img.convert("RGBA")
                # Downsample deterministically without inventing interpolated colors, preserving short-side strokes
                target_size = _compute_sample_size(rgba.width, rgba.height)
                if target_size != (rgba.width, rgba.height):
                    rgba = rgba.resize(target_size, Image.Resampling.NEAREST)

                raw_pixels = (
                    rgba.get_flattened_data()
                    if hasattr(rgba, "get_flattened_data")
                    else rgba.getdata()
                )
                pixels = list(raw_pixels)
    except Image.DecompressionBombError as exc:
        raise ValueError(
            f"Gambar ditolak karena melebihi batas aman ukuran piksel (decompression bomb): {exc}"
        ) from exc

    # Filter out mostly transparent pixels; fall back to all pixels if image is fully transparent
    opaque_rgb = [(r, g, b) for (r, g, b, a) in pixels if a >= 128]
    if not opaque_rgb:
        opaque_rgb = [(r, g, b) for (r, g, b, _a) in pixels]

    total_pixels = len(opaque_rgb)
    if total_pixels == 0:
        raise ValueError("Gambar tidak memiliki piksel untuk dianalisis.")

    exact_counts = Counter(opaque_rgb)
    if len(exact_counts) <= top:
        sorted_items = sorted(exact_counts.items(), key=lambda item: (-item[1], item[0]))
        return [
            (rgb_to_hex(rgb), (count / total_pixels) * 100.0, count)
            for rgb, count in sorted_items
        ]

    clusters, is_coarse = _cluster_colors(exact_counts)
    selected = _select_top_clusters(clusters, top, total_pixels, is_coarse=is_coarse)
    return [
        (rgb_to_hex(cluster.rep_rgb), (cluster.count / total_pixels) * 100.0, cluster.count)
        for cluster in selected
    ]


def _evaluate_pairs(pairs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Evaluate WCAG AA contrast metrics for (fg, bg) HEX pairs."""
    results: list[dict[str, Any]] = []
    for fg, bg in pairs:
        ratio = contrast_ratio(fg, bg)
        aa_normal, aa_large = evaluate_wcag_aa(ratio)
        results.append(
            {
                "fg": fg,
                "bg": bg,
                "ratio": round(ratio, 4),
                "aa_normal": aa_normal,
                "aa_large": aa_large,
            }
        )
    return results


def _format_contrast_pairs(pairs: list[tuple[str, str]]) -> list[str]:
    """Format WCAG AA contrast lines for one or more (fg, bg) HEX pairs."""
    evaluated = _evaluate_pairs(pairs)
    lines = [f"WCAG AA Contrast Check ({len(evaluated)} pair{'s' if len(evaluated) > 1 else ''}):"]
    for item in evaluated:
        normal_status = "PASS" if item["aa_normal"] else "FAIL"
        large_status = "PASS" if item["aa_large"] else "FAIL"
        lines.append(
            f"  {item['fg']} vs {item['bg']} -> {item['ratio']:.2f}:1 | "
            f"AA Normal (>=4.5:1): {normal_status} | "
            f"AA Large/UI (>=3.0:1): {large_status}"
        )
    return lines


def _compute_contrast_data(colors: Iterable[str]) -> dict[str, Any]:
    """Compute structured contrast data for two or more HEX colors."""
    parsed = [parse_color_with_alpha(c) for c in colors]
    if len(parsed) < 2:
        raise ValueError("--contrast membutuhkan minimal 2 kode HEX.")

    blended: dict[str, Any] | None = None
    if len(parsed) == 2:
        (fg_hex, fg_alpha), (bg_hex, bg_alpha) = parsed[0], parsed[1]
        if bg_alpha is not None and bg_alpha < 1.0:
            raise ValueError(
                "Warna latar kedua pada --contrast harus solid (tanpa alpha); "
                "gunakan --blend <fg> <rasio> <bg> untuk menghitung campuran."
            )
        if fg_alpha is not None:
            effective_fg = blend_srgb(fg_hex, fg_alpha, bg_hex)
            blended = {
                "fg": fg_hex,
                "alpha": round(fg_alpha, 6),
                "bg": bg_hex,
                "effective": effective_fg,
            }
            pairs = [(effective_fg, bg_hex)]
        else:
            pairs = [(fg_hex, bg_hex)]
    else:
        if any(alpha is not None for _hex, alpha in parsed):
            raise ValueError(
                "Mode batch --contrast (>2 warna) hanya menerima HEX solid; "
                "gunakan 2 argumen (<fg>@<rasio> <bg>) atau --blend untuk warna semi-transparan."
            )
        normalized = [hex_code for hex_code, _alpha in parsed]
        # Preserve input order while deduplicating exact duplicates before pairing
        unique_colors = list(dict.fromkeys(normalized))
        if len(unique_colors) < 2:
            pairs = [(normalized[0], normalized[1])]
        else:
            pairs = list(itertools.combinations(unique_colors, 2))

    return {"blended": blended, "pairs": _evaluate_pairs(pairs)}


def format_contrast_report(colors: Iterable[str]) -> str:
    """Format contrast check output for two or more HEX colors (or fg@alpha over opaque bg)."""
    data = _compute_contrast_data(colors)
    lines: list[str] = []
    if data["blended"] is not None:
        b = data["blended"]
        lines.append(
            f"Blended: {b['fg']} @ {b['alpha'] * 100:.1f}% over {b['bg']} -> {b['effective']}"
        )
    lines.extend(_format_contrast_pairs([(p["fg"], p["bg"]) for p in data["pairs"]]))
    return "\n".join(lines)


def _compute_blend_data(
    overlay: str,
    ratio_or_pct: str,
    base_bg: str,
    text_colors: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Compute structured sRGB blend and WCAG AA contrast data."""
    overlay_hex, overlay_alpha = parse_color_with_alpha(overlay)
    if overlay_alpha is not None:
        raise ValueError(
            "Tentukan rasio campuran sebagai argumen kedua pada --blend, bukan di dalam kode HEX pertama."
        )
    alpha = parse_alpha(ratio_or_pct)
    base_hex = normalize_hex(base_bg)
    effective = blend_srgb(overlay_hex, alpha, base_hex)

    text_list = list(text_colors) if text_colors else []
    if text_list:
        pairs: list[tuple[str, str]] = []
        for text_item in text_list:
            text_hex, text_alpha = parse_color_with_alpha(text_item)
            resolved_text = (
                blend_srgb(text_hex, text_alpha, effective)
                if text_alpha is not None
                else text_hex
            )
            pairs.append((resolved_text, effective))
    else:
        pairs = [(effective, base_hex)]

    return {
        "blended": {
            "fg": overlay_hex,
            "alpha": round(alpha, 6),
            "bg": base_hex,
            "effective": effective,
        },
        "pairs": _evaluate_pairs(pairs),
    }


def format_blend_report(
    overlay: str,
    ratio_or_pct: str,
    base_bg: str,
    text_colors: Iterable[str] | None = None,
) -> str:
    """Compute effective sRGB blend over base_bg and check WCAG AA contrast."""
    data = _compute_blend_data(overlay, ratio_or_pct, base_bg, text_colors)
    b = data["blended"]
    lines = [
        f"Blended: {b['fg']} @ {b['alpha'] * 100:.1f}% over {b['bg']} -> {b['effective']}"
    ]
    lines.extend(_format_contrast_pairs([(p["fg"], p["bg"]) for p in data["pairs"]]))
    return "\n".join(lines)


def build_palette_payload(image_path: str, top: int) -> dict[str, Any]:
    """Build structured palette payload including relative luminance and tone metadata."""
    palette = extract_palette(image_path, top)
    colors: list[dict[str, Any]] = []
    for hex_code, pct, count in palette:
        lum = relative_luminance(hex_to_rgb(hex_code))
        colors.append(
            {
                "hex": hex_code,
                "percentage": round(pct, 4),
                "pixels": count,
                "luminance": round(lum, 4),
                "tone": classify_luminance(lum),
            }
        )
    return {"image": image_path, "top": len(colors), "colors": colors}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ekstraksi palet warna dominan dari gambar dan kalkulasi rasio kontras WCAG AA."
    )
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--image",
        metavar="PATH",
        help="Path file gambar referensi untuk diekstrak warna dominannya.",
    )
    mode_group.add_argument(
        "--contrast",
        nargs="+",
        metavar="HEX",
        help=(
            "Dua atau lebih kode HEX (mis. --contrast #111827 #FFFFFF) atau "
            "<hex>@<rasio> atas latar solid (mis. #111827@70%% #FFFFFF) untuk cek kontras WCAG AA."
        ),
    )
    mode_group.add_argument(
        "--blend",
        nargs=3,
        metavar=("FG", "RATIO", "BG"),
        help=(
            "Hitung warna efektif campuran sRGB / color-mix() di atas latar solid "
            "(mis. --blend #EF4444 12%% #FFFFFF) beserta rasio kontras WCAG AA."
        ),
    )
    parser.add_argument(
        "--top",
        type=int,
        default=8,
        help=f"Jumlah warna dominan maksimum pada mode --image (1-{MAX_TOP}, default: 8).",
    )
    parser.add_argument(
        "--text",
        nargs="+",
        metavar="HEX",
        help="Opsional untuk --blend: daftar warna teks yang diuji kontrasnya di atas warna hasil campuran.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Cetak hasil dalam format JSON terstruktur.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.text and not args.blend:
            raise ValueError("--text hanya dapat digunakan bersama --blend.")

        if args.image:
            payload = build_palette_payload(args.image, args.top)
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                print(f"Palette ({payload['image']}, top {payload['top']}):")
                for idx, entry in enumerate(payload["colors"], start=1):
                    print(
                        f"  {idx:>2}. {entry['hex']}  {entry['percentage']:6.2f}%  "
                        f"({entry['pixels']} px)  [L={entry['luminance']:.3f} {entry['tone']}]"
                    )
            return 0

        if args.contrast:
            if args.json:
                print(json.dumps(_compute_contrast_data(args.contrast), indent=2))
            else:
                print(format_contrast_report(args.contrast))
            return 0

        if args.blend:
            fg, ratio_or_pct, bg = args.blend
            if args.json:
                print(json.dumps(_compute_blend_data(fg, ratio_or_pct, bg, args.text), indent=2))
            else:
                print(format_blend_report(fg, ratio_or_pct, bg, args.text))
            return 0
    except (ValueError, FileNotFoundError, OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
