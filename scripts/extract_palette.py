#!/usr/bin/env python3
"""Helper CLI for image palette extraction and WCAG 2.x contrast verification.

Modes:
  1. Image palette extraction:
     python scripts/extract_palette.py --image path/to/ui.png --top 8
  2. WCAG contrast ratio check (2 or more HEX colors):
     python scripts/extract_palette.py --contrast "#111827" "#FFFFFF"
"""

from __future__ import annotations

import argparse
from collections import Counter
import colorsys
from dataclasses import dataclass
import itertools
import math
import re
import sys
from typing import Iterable

HEX_PATTERN = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
MAX_TOP = 256
MAX_IMAGE_DIM = 400
FINE_BIN_THRESHOLD = 1500
MERGE_DELTA_E = 7.0
DIVERSITY_DELTA_E = 14.0
ACCENT_DISTINCT_DELTA_E = 18.0
MIN_ACCENT_CHROMA = 25.0
MIN_ACCENT_SATURATION = 0.35
MIN_ACCENT_RATIO = 0.001
MIN_ACCENT_PIXELS = 3
FLAT_PEAK_RATIO = 0.65
MAJOR_SOLID_RATIO = 0.05


@dataclass
class _ColorCluster:
    rep_rgb: tuple[int, int, int]
    lab: tuple[float, float, float]
    count: int
    rep_count: int
    chroma: float
    saturation: float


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


def evaluate_wcag_aa(ratio: float) -> tuple[bool, bool]:
    """Return (passes_normal_text, passes_large_or_ui) for WCAG AA."""
    return ratio >= 4.5, ratio >= 3.0


def _build_candidates(
    exact_counts: Counter[tuple[int, int, int]],
) -> list[tuple[int, tuple[int, int, int], int]]:
    """Build (peak_count, rep_rgb, total_count) candidates preserving exact solid peaks."""
    if len(exact_counts) <= FINE_BIN_THRESHOLD:
        candidates = [(count, rgb, count) for rgb, count in exact_counts.items()]
    else:
        bins: dict[tuple[int, int, int], list[tuple[tuple[int, int, int], int]]] = {}
        for rgb, count in exact_counts.items():
            key = (rgb[0] >> 2, rgb[1] >> 2, rgb[2] >> 2)
            bins.setdefault(key, []).append((rgb, count))

        candidates = []
        for members in bins.values():
            total_bin = sum(count for _rgb, count in members)
            rep_rgb, rep_count = max(members, key=lambda item: (item[1], (-item[0][0], -item[0][1], -item[0][2])))
            candidates.append((rep_count, rep_rgb, total_bin))

    candidates.sort(key=lambda item: (-item[0], -item[2], item[1]))
    return candidates


def _cluster_colors(exact_counts: Counter[tuple[int, int, int]]) -> list[_ColorCluster]:
    """Merge perceptually close shades while anchoring clusters to exact flat peaks."""
    candidates = _build_candidates(exact_counts)
    clusters: list[_ColorCluster] = []

    for rep_count, rgb, count in candidates:
        lab = _rgb_to_lab(rgb)
        best_cluster: _ColorCluster | None = None
        best_dist = MERGE_DELTA_E + 1.0

        for cluster in clusters:
            dist = _delta_e(lab, cluster.lab)
            if dist <= MERGE_DELTA_E and dist < best_dist:
                best_dist = dist
                best_cluster = cluster

        if best_cluster is not None:
            best_cluster.count += count
        else:
            clusters.append(
                _ColorCluster(
                    rep_rgb=rgb,
                    lab=lab,
                    count=count,
                    rep_count=rep_count,
                    chroma=math.hypot(lab[1], lab[2]),
                    saturation=_hsl_saturation(rgb),
                )
            )

    clusters.sort(key=lambda c: (-c.count, c.rep_rgb))
    return clusters


def _select_top_clusters(
    clusters: list[_ColorCluster], top: int, total_pixels: int
) -> list[_ColorCluster]:
    """Select top clusters balancing dominance, gradient deduplication, and small accents."""
    if len(clusters) <= top:
        return sorted(clusters, key=lambda c: (-c.count, rgb_to_hex(c.rep_rgb)))

    min_accent_pixels = max(MIN_ACCENT_PIXELS, int(total_pixels * MIN_ACCENT_RATIO))

    def is_flat_solid(cluster: _ColorCluster) -> bool:
        return (cluster.rep_count / cluster.count) >= FLAT_PEAK_RATIO and cluster.rep_count >= 2

    def is_major_flat(cluster: _ColorCluster) -> bool:
        return is_flat_solid(cluster) and (cluster.count / total_pixels) >= 0.01

    def is_qualifying_accent(cluster: _ColorCluster) -> bool:
        return (
            cluster.count >= min_accent_pixels
            and cluster.chroma >= MIN_ACCENT_CHROMA
            and cluster.saturation >= MIN_ACCENT_SATURATION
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

    # Pass 2: ensure small chromatic UI accents (e.g. 0.5%-2% CTA buttons) are preserved
    if top >= 3:
        accent_quota = max(1, top // 3)
        accent_candidates = [
            (idx, cluster)
            for idx, cluster in enumerate(clusters)
            if idx not in selected_ids and is_qualifying_accent(cluster)
        ]
        accent_candidates.sort(
            key=lambda item: (not is_flat_solid(item[1]), -item[1].count, item[1].rep_rgb)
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

    with Image.open(image_path) as img:
        # Convert to RGBA before downsampling so palette-mode ("P") indexed transparency is preserved
        rgba = img.convert("RGBA")
        # Downsample deterministically without inventing interpolated colors
        if rgba.width > MAX_IMAGE_DIM or rgba.height > MAX_IMAGE_DIM:
            rgba.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM), Image.Resampling.NEAREST)

        raw_pixels = (
            rgba.get_flattened_data()
            if hasattr(rgba, "get_flattened_data")
            else rgba.getdata()
        )
        pixels = list(raw_pixels)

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

    clusters = _cluster_colors(exact_counts)
    selected = _select_top_clusters(clusters, top, total_pixels)
    return [
        (rgb_to_hex(cluster.rep_rgb), (cluster.count / total_pixels) * 100.0, cluster.count)
        for cluster in selected
    ]


def format_contrast_report(colors: Iterable[str]) -> str:
    """Format contrast check output for two or more HEX colors."""
    normalized = [normalize_hex(c) for c in colors]
    if len(normalized) < 2:
        raise ValueError("--contrast membutuhkan minimal 2 kode HEX.")

    lines: list[str] = []
    if len(normalized) == 2:
        pairs = [(normalized[0], normalized[1])]
    else:
        # Preserve input order while deduplicating exact duplicates before pairing
        unique_colors = list(dict.fromkeys(normalized))
        if len(unique_colors) < 2:
            pairs = [(normalized[0], normalized[1])]
        else:
            pairs = list(itertools.combinations(unique_colors, 2))

    lines.append(f"WCAG AA Contrast Check ({len(pairs)} pair{'s' if len(pairs) > 1 else ''}):")
    for fg, bg in pairs:
        ratio = contrast_ratio(fg, bg)
        aa_normal, aa_large = evaluate_wcag_aa(ratio)
        normal_status = "PASS" if aa_normal else "FAIL"
        large_status = "PASS" if aa_large else "FAIL"
        lines.append(
            f"  {fg} vs {bg} -> {ratio:.2f}:1 | "
            f"AA Normal (>=4.5:1): {normal_status} | "
            f"AA Large/UI (>=3.0:1): {large_status}"
        )
    return "\n".join(lines)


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
        help="Dua atau lebih kode HEX (mis. --contrast #111827 #FFFFFF) untuk cek kontras WCAG AA.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=8,
        help=f"Jumlah warna dominan maksimum pada mode --image (1-{MAX_TOP}, default: 8).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.image:
            palette = extract_palette(args.image, args.top)
            print(f"Palette ({args.image}, top {len(palette)}):")
            for idx, (hex_code, pct, count) in enumerate(palette, start=1):
                print(f"  {idx:>2}. {hex_code}  {pct:6.2f}%  ({count} px)")
            return 0

        if args.contrast:
            print(format_contrast_report(args.contrast))
            return 0
    except (ValueError, FileNotFoundError, OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
