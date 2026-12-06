import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

# Ensure scripts/ can be imported cleanly regardless of test runner CWD
REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import extract_palette as ep  # noqa: E402

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = None
    ImageDraw = None


class TestHexAndContrast(unittest.TestCase):
    def test_normalize_hex_valid(self) -> None:
        self.assertEqual(ep.normalize_hex("#111827"), "#111827")
        self.assertEqual(ep.normalize_hex("  a1b2c3 "), "#A1B2C3")
        self.assertEqual(ep.normalize_hex("#fff"), "#FFFFFF")
        self.assertEqual(ep.normalize_hex("0f8"), "#00FF88")

    def test_normalize_hex_invalid(self) -> None:
        for bad in ["", "#", "#12", "#12345", "#1234567", "#GGGGGG", "rgb(0,0,0)"]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ep.normalize_hex(bad)

    def test_contrast_ratio_and_wcag_aa(self) -> None:
        self.assertAlmostEqual(ep.contrast_ratio("#000000", "#FFFFFF"), 21.0, places=5)
        self.assertAlmostEqual(ep.contrast_ratio("#FFFFFF", "#000000"), 21.0, places=5)
        self.assertAlmostEqual(ep.contrast_ratio("#FFFFFF", "#FFFFFF"), 1.0, places=5)

        # #767676 on #FFFFFF is ~4.54:1 (passes AA normal), #777777 is ~4.48:1 (fails AA normal)
        self.assertEqual(ep.evaluate_wcag_aa(ep.contrast_ratio("#767676", "#FFFFFF")), (True, True))
        self.assertEqual(ep.evaluate_wcag_aa(ep.contrast_ratio("#777777", "#FFFFFF")), (False, True))

        # Exact thresholds
        self.assertEqual(ep.evaluate_wcag_aa(4.5), (True, True))
        self.assertEqual(ep.evaluate_wcag_aa(4.49), (False, True))
        self.assertEqual(ep.evaluate_wcag_aa(3.0), (False, True))
        self.assertEqual(ep.evaluate_wcag_aa(2.99), (False, False))

    def test_format_contrast_report_two_colors(self) -> None:
        report = ep.format_contrast_report(["#111827", "#fff"])
        self.assertIn("WCAG AA Contrast Check (1 pair):", report)
        self.assertIn("#111827 vs #FFFFFF", report)
        self.assertIn("AA Normal (>=4.5:1): PASS", report)
        self.assertIn("AA Large/UI (>=3.0:1): PASS", report)

    def test_format_contrast_report_batch_and_duplicates(self) -> None:
        batch = ep.format_contrast_report(["#111827", "#FFFFFF", "#3B82F6"])
        self.assertIn("WCAG AA Contrast Check (3 pairs):", batch)
        self.assertIn("#111827 vs #FFFFFF", batch)
        self.assertIn("#111827 vs #3B82F6", batch)
        self.assertIn("#FFFFFF vs #3B82F6", batch)

        dedup_batch = ep.format_contrast_report(["#111827", "#FFFFFF", "#111827", "#fff"])
        self.assertIn("WCAG AA Contrast Check (1 pair):", dedup_batch)
        self.assertIn("#111827 vs #FFFFFF", dedup_batch)

        all_same = ep.format_contrast_report(["#fff", "#FFFFFF", "#ffffff"])
        self.assertIn("WCAG AA Contrast Check (1 pair):", all_same)
        self.assertIn("#FFFFFF vs #FFFFFF -> 1.00:1", all_same)
        self.assertIn("AA Normal (>=4.5:1): FAIL", all_same)

    def test_format_contrast_report_invalid(self) -> None:
        with self.assertRaises(ValueError):
            ep.format_contrast_report(["#FFFFFF"])
        with self.assertRaises(ValueError):
            ep.format_contrast_report(["#FFFFFF", "INVALID"])

    def test_contrast_mode_works_without_pillow(self) -> None:
        stdout = io.StringIO()
        with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None}):
            with redirect_stdout(stdout):
                exit_code = ep.main(["--contrast", "#111827", "#FFFFFF"])
        self.assertEqual(exit_code, 0)
        self.assertIn("WCAG AA Contrast Check (1 pair):", stdout.getvalue())

    def test_parse_alpha_and_blend_srgb(self) -> None:
        self.assertAlmostEqual(ep.parse_alpha("12%"), 0.12, places=6)
        self.assertAlmostEqual(ep.parse_alpha("0.5"), 0.5, places=6)
        self.assertAlmostEqual(ep.parse_alpha("0%"), 0.0, places=6)
        self.assertAlmostEqual(ep.parse_alpha("1"), 1.0, places=6)

        for bad in ["", " ", "120%", "-5%", "1.5", "-0.1", "abc", "nan", "inf"]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    ep.parse_alpha(bad)

        # 50% black over white -> #808080 (round(127.5) = 128)
        self.assertEqual(ep.blend_srgb("#000000", 0.5, "#FFFFFF"), "#808080")
        # 12% #EF4444 (239, 68, 68) over #FFFFFF (255, 255, 255) -> (253, 233, 233) = #FDE9E9
        self.assertEqual(ep.blend_srgb("#EF4444", 0.12, "#FFFFFF"), "#FDE9E9")
        self.assertEqual(ep.blend_srgb("#EF4444", 0.0, "#FFFFFF"), "#FFFFFF")
        self.assertEqual(ep.blend_srgb("#EF4444", 1.0, "#FFFFFF"), "#EF4444")

    def test_contrast_with_alpha_and_blend_cli_without_pillow(self) -> None:
        # fg@pct and #RRGGBBAA in --contrast
        report_pct = ep.format_contrast_report(["#000000@60%", "#FFFFFF"])
        self.assertIn("Blended: #000000 @ 60.0% over #FFFFFF -> #666666", report_pct)
        self.assertIn("#666666 vs #FFFFFF", report_pct)
        self.assertIn("AA Normal (>=4.5:1): PASS", report_pct)

        report_hex8 = ep.format_contrast_report(["#00000080", "#FFFFFF"])
        self.assertIn("#7F7F7F vs #FFFFFF", report_hex8)

        report_half = ep.format_contrast_report(["#000000@50%", "#FFFFFF"])
        self.assertIn("#808080 vs #FFFFFF", report_half)

        # Error when second color has alpha in --contrast or alpha used in batch >2
        with self.assertRaises(ValueError):
            ep.format_contrast_report(["#111827", "#EF4444@12%"])
        with self.assertRaises(ValueError):
            ep.format_contrast_report(["#111827@80%", "#FFFFFF", "#3B82F6"])

        # --blend works 100% without Pillow, both with and without --text
        stdout = io.StringIO()
        with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None}):
            with redirect_stdout(stdout):
                exit_code = ep.main(
                    ["--blend", "#EF4444", "12%", "#FFFFFF", "--text", "#991B1B", "#EF4444"]
                )
        self.assertEqual(exit_code, 0)
        out = stdout.getvalue()
        self.assertIn("Blended: #EF4444 @ 12.0% over #FFFFFF -> #FDE9E9", out)
        self.assertIn("WCAG AA Contrast Check (2 pairs):", out)
        self.assertIn("#991B1B vs #FDE9E9", out)
        self.assertIn("AA Normal (>=4.5:1): PASS", out)
        self.assertIn("#EF4444 vs #FDE9E9", out)
        self.assertIn("AA Normal (>=4.5:1): FAIL", out)

        # --text without --blend fails cleanly
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = ep.main(["--contrast", "#111827", "#FFFFFF", "--text", "#111827"])
        self.assertEqual(code, 1)
        self.assertIn("Error:", stderr.getvalue())

    def test_contrast_and_blend_json_output_without_pillow(self) -> None:
        self.assertEqual(ep.classify_luminance(0.01), "dark")
        self.assertEqual(ep.classify_luminance(0.25), "mid")
        self.assertEqual(ep.classify_luminance(0.85), "light")

        stdout_contrast = io.StringIO()
        with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None}):
            with redirect_stdout(stdout_contrast):
                code_c = ep.main(["--contrast", "#111827", "#FFFFFF", "--json"])
        self.assertEqual(code_c, 0)
        contrast_data = json.loads(stdout_contrast.getvalue())
        self.assertIsNone(contrast_data["blended"])
        self.assertEqual(len(contrast_data["pairs"]), 1)
        self.assertTrue(contrast_data["pairs"][0]["aa_normal"])

        stdout_blend = io.StringIO()
        with mock.patch.dict(sys.modules, {"PIL": None, "PIL.Image": None}):
            with redirect_stdout(stdout_blend):
                code_b = ep.main(
                    ["--blend", "#EF4444", "12%", "#FFFFFF", "--text", "#991B1B", "--json"]
                )
        self.assertEqual(code_b, 0)
        blend_data = json.loads(stdout_blend.getvalue())
        self.assertEqual(blend_data["blended"]["effective"], "#FDE9E9")
        self.assertEqual(blend_data["pairs"][0]["fg"], "#991B1B")
        self.assertTrue(blend_data["pairs"][0]["aa_normal"])

        # --help renders cleanly without argparse formatting error
        help_out = io.StringIO()
        with redirect_stdout(help_out):
            with self.assertRaises(SystemExit) as ctx:
                ep.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("--json", help_out.getvalue())


@unittest.skipIf(Image is None, "Pillow is not available to generate synthetic test images.")
class TestExtractPalette(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_flat_ui_exact_hex_and_percentages(self) -> None:
        # 100x100 = 10,000 pixels with 4 crisp flat blocks
        img = Image.new("RGB", (100, 100), (255, 255, 255))  # #FFFFFF base
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 99, 19], fill=(17, 24, 39))     # #111827: 20% (2000 px)
        draw.rectangle([10, 30, 59, 69], fill=(243, 244, 246))  # #F3F4F6: 50x40 = 20% (2000 px)
        draw.rectangle([70, 30, 89, 54], fill=(37, 99, 235))  # #2563EB: 20x25 = 5% (500 px)
        # Remaining #FFFFFF: 55% (5500 px)

        path = self.tmpdir / "flat_ui.png"
        img.save(path)

        palette = ep.extract_palette(str(path), top=8)
        result_map = {hex_code: (pct, count) for hex_code, pct, count in palette}

        self.assertEqual(len(palette), 4)
        self.assertEqual(result_map["#FFFFFF"][1], 5500)
        self.assertAlmostEqual(result_map["#FFFFFF"][0], 55.0, places=4)
        self.assertEqual(result_map["#111827"][1], 2000)
        self.assertAlmostEqual(result_map["#111827"][0], 20.0, places=4)
        self.assertEqual(result_map["#F3F4F6"][1], 2000)
        self.assertAlmostEqual(result_map["#F3F4F6"][0], 20.0, places=4)
        self.assertEqual(result_map["#2563EB"][1], 500)
        self.assertAlmostEqual(result_map["#2563EB"][0], 5.0, places=4)
        self.assertAlmostEqual(sum(pct for _h, pct, _c in palette), 100.0, places=4)

    def test_synthetic_gradient_ui_preserves_solid_and_tiny_accent(self) -> None:
        # 400x400 image with smooth gradient + solid dark navbar + multi-color blocks + 0.5% CTA
        width, height = 400, 400
        img = Image.new("RGB", (width, height))
        for y in range(height):
            t = y / (height - 1)
            r = round(248 + (148 - 248) * t)
            g = round(250 + (163 - 250) * t)
            b = round(252 + (184 - 252) * t)
            for x in range(width):
                img.putpixel((x, y), (r, g, b))

        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 399, 47], fill=(15, 23, 42))       # #0F172A dark navbar (12%)
        draw.rectangle([40, 80, 279, 239], fill=(255, 255, 255))  # #FFFFFF main card (24%)
        draw.rectangle([290, 80, 369, 239], fill=(59, 130, 246))  # #3B82F6 blue block (8%)
        draw.rectangle([40, 260, 159, 339], fill=(16, 185, 129))  # #10B981 green block (6%)
        draw.rectangle([180, 280, 219, 299], fill=(249, 115, 22))  # #F97316 CTA button (0.5%)

        path = self.tmpdir / "synthetic_gradient_ui.png"
        img.save(path)

        palette_6 = ep.extract_palette(str(path), top=6)
        hexes_6 = [h for h, _pct, _cnt in palette_6]

        # Key solid colors and tiny 0.5% accent must appear exactly without fake averaging
        for expected_hex in ("#FFFFFF", "#0F172A", "#3B82F6", "#10B981", "#F97316"):
            self.assertIn(expected_hex, hexes_6)

        # Near-identical gradient shades must not dominate all slots
        self.assertLessEqual(
            len([h for h in hexes_6 if h not in {"#FFFFFF", "#0F172A", "#3B82F6", "#10B981", "#F97316"}]),
            1,
        )

        # Verify CTA accent percentage stays true (~0.5%) and is not artificially inflated
        accent_pct = dict((h, pct) for h, pct, _cnt in palette_6)["#F97316"]
        self.assertAlmostEqual(accent_pct, 0.5, delta=0.25)

        # Verify determinism across repeated runs and default top=8
        palette_8_a = ep.extract_palette(str(path), top=8)
        palette_8_b = ep.extract_palette(str(path), top=8)
        self.assertEqual(palette_8_a, palette_8_b)
        self.assertIn("#F97316", [h for h, _pct, _cnt in palette_8_a])
        self.assertIn("#0F172A", [h for h, _pct, _cnt in palette_8_a])

    def test_colorful_gradient_still_preserves_tiny_accent_and_dark_navbar(self) -> None:
        width, height = 400, 400
        img = Image.new("RGB", (width, height))
        for y in range(height):
            t = y / (height - 1)
            r = round(59 + (236 - 59) * t)
            g = round(130 + (72 - 130) * t)
            b = round(246 + (153 - 246) * t)
            for x in range(width):
                img.putpixel((x, y), (r, g, b))

        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 399, 47], fill=(15, 23, 42))        # #0F172A navbar (12%)
        draw.rectangle([40, 80, 279, 239], fill=(255, 255, 255))  # #FFFFFF card (24%)
        draw.rectangle([40, 260, 159, 339], fill=(16, 185, 129))  # #10B981 block (6%)
        draw.rectangle([180, 280, 219, 299], fill=(249, 115, 22)) # #F97316 CTA (0.5%)

        path = self.tmpdir / "colorful_gradient_ui.png"
        img.save(path)

        palette_6 = ep.extract_palette(str(path), top=6)
        hexes_6 = [h for h, _pct, _cnt in palette_6]
        for expected_hex in ("#FFFFFF", "#0F172A", "#10B981", "#F97316"):
            self.assertIn(expected_hex, hexes_6)

        palette_8 = ep.extract_palette(str(path), top=8)
        self.assertIn("#F97316", [h for h, _pct, _cnt in palette_8])

    def test_top_bounds_and_missing_file_validation(self) -> None:
        img = Image.new("RGB", (10, 10), (255, 255, 255))
        valid_path = self.tmpdir / "tiny.png"
        img.save(valid_path)

        for bad_top in (0, -1, 257, 500):
            with self.subTest(bad_top=bad_top):
                with self.assertRaises(ValueError):
                    ep.extract_palette(str(valid_path), top=bad_top)

                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    code = ep.main(["--image", str(valid_path), "--top", str(bad_top)])
                self.assertEqual(code, 1)
                self.assertIn("Error:", stderr.getvalue())

        missing_path = self.tmpdir / "does_not_exist.png"
        with self.assertRaises(FileNotFoundError):
            ep.extract_palette(str(missing_path), top=8)

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = ep.main(["--image", str(missing_path), "--top", "8"])
        self.assertEqual(code, 1)
        self.assertIn("Error:", stderr.getvalue())

    def test_coarse_binning_2d_gradient_preserves_solid_and_accent(self) -> None:
        # 200x200 2D gradient produces >> FINE_BIN_THRESHOLD (1500) unique colors
        width, height = 200, 200
        img = Image.new("RGB", (width, height))
        for y in range(height):
            ty = y / (height - 1)
            g = round(40 + (210 - 40) * ty)
            for x in range(width):
                tx = x / (width - 1)
                r = round(30 + (220 - 30) * tx)
                b = round(80 + (200 - 80) * ((tx + ty) * 0.5))
                img.putpixel((x, y), (r, g, b))

        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 199, 23], fill=(15, 23, 42))        # #0F172A navbar (12%)
        draw.rectangle([20, 40, 139, 119], fill=(255, 255, 255))  # #FFFFFF card (24%)
        draw.rectangle([90, 140, 109, 149], fill=(249, 115, 22)) # #F97316 CTA (0.5%)

        raw_data = img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()
        unique_colors = len(set(raw_data))
        self.assertGreater(unique_colors, ep.FINE_BIN_THRESHOLD)

        path = self.tmpdir / "coarse_2d_gradient.png"
        img.save(path)

        palette = ep.extract_palette(str(path), top=6)
        hexes = [h for h, _pct, _cnt in palette]
        for expected_hex in ("#FFFFFF", "#0F172A", "#F97316"):
            self.assertIn(expected_hex, hexes)

    def test_rgba_transparency_filtering_and_full_transparent_fallback(self) -> None:
        # Part A: pixels with alpha < 128 must be ignored
        img = Image.new("RGBA", (100, 100), (255, 0, 0, 0))  # 100% transparent red base
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 99, 19], fill=(255, 0, 0, 127))    # semi-transparent (<128), ignored
        draw.rectangle([0, 20, 99, 49], fill=(255, 255, 255, 255))  # 3000 opaque px (#FFFFFF)
        draw.rectangle([0, 50, 99, 59], fill=(37, 99, 235, 128))    # 1000 opaque px (#2563EB, alpha == 128)

        partial_path = self.tmpdir / "partial_alpha.png"
        img.save(partial_path)

        palette = ep.extract_palette(str(partial_path), top=8)
        result_map = {h: (pct, cnt) for h, pct, cnt in palette}
        self.assertNotIn("#FF0000", result_map)
        self.assertEqual(result_map["#FFFFFF"][1], 3000)
        self.assertAlmostEqual(result_map["#FFFFFF"][0], 75.0, places=4)
        self.assertEqual(result_map["#2563EB"][1], 1000)
        self.assertAlmostEqual(result_map["#2563EB"][0], 25.0, places=4)

        # Part B: fallback to all pixels when image is fully transparent (all alpha < 128)
        full_trans = Image.new("RGBA", (40, 40), (15, 23, 42, 0))
        draw_ft = ImageDraw.Draw(full_trans)
        draw_ft.rectangle([0, 0, 19, 39], fill=(16, 185, 129, 64))

        full_trans_path = self.tmpdir / "full_transparent.png"
        full_trans.save(full_trans_path)

        ft_palette = ep.extract_palette(str(full_trans_path), top=8)
        ft_hexes = {h for h, _pct, _cnt in ft_palette}
        self.assertEqual(ft_hexes, {"#0F172A", "#10B981"})

    def test_palette_mode_p_png_with_transparency(self) -> None:
        # 500x500 (> MAX_IMAGE_DIM=400) palette-mode ("P") PNG with indexed transparency at index 0
        img_p = Image.new("P", (500, 500), 0)
        palette_data = [
            255, 0, 255,   # index 0: magenta (marked transparent)
            255, 255, 255, # index 1: #FFFFFF
            15, 23, 42,    # index 2: #0F172A
            249, 115, 22,  # index 3: #F97316
        ] + [0, 0, 0] * 252
        img_p.putpalette(palette_data)

        draw = ImageDraw.Draw(img_p)
        draw.rectangle([0, 0, 499, 99], fill=2)     # #0F172A
        draw.rectangle([50, 120, 449, 399], fill=1) # #FFFFFF
        draw.rectangle([200, 420, 299, 459], fill=3) # #F97316

        p_path = self.tmpdir / "palette_transparent.png"
        img_p.save(p_path, transparency=0)

        palette = ep.extract_palette(str(p_path), top=8)
        result_map = {h: (pct, cnt) for h, pct, cnt in palette}
        self.assertNotIn("#FF00FF", result_map)
        self.assertIn("#FFFFFF", result_map)
        self.assertIn("#0F172A", result_map)
        self.assertIn("#F97316", result_map)

    def test_compute_sample_size_and_tall_full_page_screenshot(self) -> None:
        # Standard sizes remain bounded and square preserves 400x400
        self.assertEqual(ep._compute_sample_size(400, 400), (400, 400))
        self.assertEqual(ep._compute_sample_size(500, 500), (400, 400))
        self.assertEqual(ep._compute_sample_size(100, 1000), (100, 1000))

        # Tall desktop full-page screenshot preserves at least MIN_SHORT_DIM (240)
        w_tall, h_tall = ep._compute_sample_size(1440, 7200)
        self.assertGreaterEqual(w_tall, ep.MIN_SHORT_DIM)
        self.assertLessEqual(h_tall, ep.MAX_LONG_DIM)

        # Mobile full-page screenshot (390x3200) keeps fine UI CTA & stroke visible
        img = Image.new("RGB", (390, 3200), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 389, 160], fill=(15, 23, 42))        # dark header
        draw.rectangle([24, 600, 365, 648], fill=(249, 115, 22))   # #F97316 CTA (~1.3%)
        draw.rectangle([24, 1400, 365, 1405], fill=(37, 99, 235)) # thin 6px #2563EB accent bar

        tall_path = self.tmpdir / "mobile_fullpage.png"
        img.save(tall_path)

        palette = ep.extract_palette(str(tall_path), top=6)
        hexes = [h for h, _pct, _cnt in palette]
        self.assertIn("#FFFFFF", hexes)
        self.assertIn("#0F172A", hexes)
        self.assertIn("#F97316", hexes)
        self.assertIn("#2563EB", hexes)

    def test_monochrome_and_muted_high_contrast_accents_preserved(self) -> None:
        # Case A: Light UI with 2D gradient photo + white card + tiny crisp monochrome black CTA (#18181B, 0.5%)
        width, height = 200, 200
        img_light = Image.new("RGB", (width, height))
        for y in range(height):
            for x in range(width):
                r = round(210 + 40 * (x / (width - 1)))
                g = round(215 + 35 * (y / (height - 1)))
                b = round(220 + 30 * ((x + y) / (width + height - 2)))
                img_light.putpixel((x, y), (r, g, b))

        draw_l = ImageDraw.Draw(img_light)
        draw_l.rectangle([10, 10, 189, 139], fill=(255, 255, 255))   # #FFFFFF card
        draw_l.rectangle([20, 20, 179, 49], fill=(244, 244, 245))    # #F4F4F5 subtle bar
        draw_l.rectangle([20, 155, 39, 164], fill=(24, 24, 27))      # #18181B black CTA (200 px = 0.5%)

        light_path = self.tmpdir / "mono_cta_light.png"
        img_light.save(light_path)

        palette_light = ep.extract_palette(str(light_path), top=4)
        self.assertIn("#18181B", [h for h, _pct, _cnt in palette_light])

        # Case B: Dark UI with gradient + #09090B background + tiny crisp white CTA (#FFFFFF, 0.5%)
        img_dark = Image.new("RGB", (width, height))
        for y in range(height):
            for x in range(width):
                r = round(20 + 60 * (x / (width - 1)))
                g = round(25 + 65 * (y / (height - 1)))
                b = round(35 + 80 * ((x + y) / (width + height - 2)))
                img_dark.putpixel((x, y), (r, g, b))

        draw_d = ImageDraw.Draw(img_dark)
        draw_d.rectangle([0, 0, 199, 119], fill=(9, 9, 11))          # #09090B dark bg (60%)
        draw_d.rectangle([20, 155, 39, 164], fill=(255, 255, 255))   # #FFFFFF white CTA (0.5%)

        dark_path = self.tmpdir / "mono_cta_dark.png"
        img_dark.save(dark_path)

        palette_dark = ep.extract_palette(str(dark_path), top=4)
        self.assertIn("#FFFFFF", [h for h, _pct, _cnt in palette_dark])

        # Case C: Editorial UI with warm paper #FBF8F3 + muted terracotta accent #8C5E4A (0.6%)
        img_editorial = Image.new("RGB", (width, height))
        for y in range(height):
            for x in range(width):
                v = round(180 + 50 * ((x + y) / (width + height - 2)))
                img_editorial.putpixel((x, y), (v, v - 4, v - 10))

        draw_e = ImageDraw.Draw(img_editorial)
        draw_e.rectangle([0, 0, 199, 129], fill=(251, 248, 243))     # #FBF8F3 paper bg (65%)
        draw_e.rectangle([20, 155, 43, 164], fill=(140, 94, 74))     # #8C5E4A muted accent (0.6%)

        editorial_path = self.tmpdir / "muted_editorial.png"
        img_editorial.save(editorial_path)

        palette_ed = ep.extract_palette(str(editorial_path), top=4)
        self.assertIn("#8C5E4A", [h for h, _pct, _cnt in palette_ed])

    def test_jpeg_compressed_flat_blocks_and_cta_preserved(self) -> None:
        # 300x300 UI with gradient hero + solid blocks saved as JPEG (> FINE_BIN_THRESHOLD unique colors)
        width, height = 300, 300
        img = Image.new("RGB", (width, height), (255, 255, 255))
        for y in range(70, 210):
            ty = (y - 70) / 139.0
            for x in range(24, 276):
                tx = (x - 24) / 251.0
                img.putpixel(
                    (x, y),
                    (round(120 + 110 * tx), round(140 + 90 * ty), round(170 + 70 * (1 - tx))),
                )
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 299, 44], fill=(15, 23, 42))        # #0F172A dark header (15%)
        draw.rectangle([24, 225, 275, 285], fill=(241, 245, 249))  # #F1F5F9 card
        draw.rectangle([40, 242, 84, 256], fill=(37, 99, 235))     # #2563EB tiny CTA (~0.75%)

        jpg_path = self.tmpdir / "compressed_ui.jpg"
        img.save(jpg_path, format="JPEG", quality=82)

        with Image.open(jpg_path) as reopened:
            raw_pixels = list(
                reopened.get_flattened_data()
                if hasattr(reopened, "get_flattened_data")
                else reopened.getdata()
            )
        self.assertGreater(len(set(raw_pixels)), ep.FINE_BIN_THRESHOLD)

        palette = ep.extract_palette(str(jpg_path), top=6)
        labs = [ep._rgb_to_lab(ep.hex_to_rgb(h)) for h, _pct, _cnt in palette]

        # All 4 key UI colors (#FFFFFF, #0F172A, #F1F5F9, #2563EB) must be recovered within Delta E < 5
        for target_rgb in ((255, 255, 255), (15, 23, 42), (241, 245, 249), (37, 99, 235)):
            target_lab = ep._rgb_to_lab(target_rgb)
            min_dist = min(ep._delta_e(target_lab, lab) for lab in labs)
            self.assertLess(min_dist, 5.0, msg=f"Target {target_rgb} missing from JPEG palette {palette}")

        # Verify noisy coarse-binning flat block straddling >>2 boundary is still classified as flat
        noisy_flat_counts = ep.Counter()
        # 1800 gradient pixels (> FINE_BIN_THRESHOLD) + 1000 noisy solid pixels near (64, 128, 192)
        for i in range(1800):
            noisy_flat_counts[(10 + (i % 12) * 15, 10 + ((i // 12) % 12) * 15, 10 + (i // 144) * 15)] = 1
        noisy_flat_counts[(64, 128, 192)] = 550
        noisy_flat_counts[(63, 128, 192)] = 250
        noisy_flat_counts[(65, 129, 191)] = 200
        clusters, is_coarse = ep._cluster_colors(noisy_flat_counts)
        self.assertTrue(is_coarse)
        selected = ep._select_top_clusters(clusters, top=4, total_pixels=2800, is_coarse=is_coarse)
        self.assertIn("#4080C0", [ep.rgb_to_hex(c.rep_rgb) for c in selected])

    def test_image_cli_luminance_metadata_and_json_output(self) -> None:
        img = Image.new("RGB", (100, 100), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, 99, 19], fill=(17, 24, 39))     # #111827 (dark)
        draw.rectangle([10, 30, 39, 49], fill=(37, 99, 235))  # #2563EB (mid)

        path = self.tmpdir / "luminance_cli.png"
        img.save(path)

        stdout_text = io.StringIO()
        with redirect_stdout(stdout_text):
            code_text = ep.main(["--image", str(path), "--top", "4"])
        self.assertEqual(code_text, 0)
        text_out = stdout_text.getvalue()
        self.assertIn("[L=1.000 light]", text_out)
        self.assertIn("dark]", text_out)
        self.assertIn("mid]", text_out)

        stdout_json = io.StringIO()
        with redirect_stdout(stdout_json):
            code_json = ep.main(["--image", str(path), "--top", "4", "--json"])
        self.assertEqual(code_json, 0)
        payload = json.loads(stdout_json.getvalue())
        self.assertEqual(payload["top"], 3)
        tones = {item["hex"]: item["tone"] for item in payload["colors"]}
        self.assertEqual(tones["#FFFFFF"], "light")
        self.assertEqual(tones["#111827"], "dark")
        self.assertEqual(tones["#2563EB"], "mid")
        self.assertAlmostEqual(payload["colors"][0]["luminance"], 1.0, places=3)

    def test_decompression_bomb_and_oversized_pixel_limit(self) -> None:
        img = Image.new("RGB", (20, 20), (255, 255, 255))
        path = self.tmpdir / "small_for_limit_test.png"
        img.save(path)

        # Case 1: MAX_INPUT_PIXELS guard rejects oversized images before convert("RGBA")
        with mock.patch.object(ep, "MAX_INPUT_PIXELS", 100):
            with self.assertRaises(ValueError) as ctx:
                ep.extract_palette(str(path), top=4)
            self.assertIn("decompression bomb", str(ctx.exception).lower())

            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = ep.main(["--image", str(path), "--top", "4"])
            self.assertEqual(code, 1)
            self.assertIn("Error:", stderr.getvalue())

        # Case 2: Pillow Image.DecompressionBombError is caught cleanly and turned into ValueError / exit 1
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            with self.assertRaises(ValueError) as ctx_bomb:
                ep.extract_palette(str(path), top=4)
            self.assertIn("decompression bomb", str(ctx_bomb.exception).lower())

            stderr_bomb = io.StringIO()
            with redirect_stderr(stderr_bomb):
                code_bomb = ep.main(["--image", str(path), "--top", "4"])
            self.assertEqual(code_bomb, 1)
            self.assertIn("Error:", stderr_bomb.getvalue())


if __name__ == "__main__":
    unittest.main()
