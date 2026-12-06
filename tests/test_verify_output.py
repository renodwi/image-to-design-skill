import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import verify_output as vo  # noqa: E402


VALID_DESIGN = """# DESIGN.md: Sample App

## 3. Warna
| Token | Nilai | Peran | Kontras (WCAG) | Status |
|---|---|---|---|---|
| `--color-bg` | `#FFFFFF` | Latar | - | `[Terukur]` |
| `--color-text` | `#111827` | Teks utama | `17.7:1` | `[Terukur]` |
| `--color-accent` | `#2563EB` | Aksen | `5.1:1` | `[Terukur]` |
| `--color-scrim` | `rgba(15, 23, 42, 0.5)` | Overlay | - | `[Turunan]` |
"""

VALID_HTML = """<!DOCTYPE html>
<html lang="id">
<head>
  <meta charset="utf-8">
  <title>Sample App</title>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600&display=swap">
  <style>
    :root {
      --color-bg: #FFFFFF;
      --color-text: #111827;
      --color-accent: #2563EB;
      --color-scrim: rgba(15, 23, 42, 0.5);
    }
    /* Comment mentioning #FF0000 and rgb(1, 2, 3) should be ignored */
    #facade {
      background: var(--color-bg);
      color: var(--color-text);
      filter: url(#abc123);
    }
    .btn {
      background: color-mix(in srgb, var(--color-accent) 12%, transparent);
    }
  </style>
</head>
<body>
  <section aria-label="Komposisi Utama">
    <nav aria-label="Navigasi Aplikasi">
      <a href="#facade">Home</a>
    </nav>
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" aria-hidden="true">
      <defs><filter id="abc123"></filter></defs>
      <path d="M4 12h16" stroke="currentColor" />
    </svg>
  </section>
  <main id="catalog">
    <nav aria-label="Navigasi Katalog Komponen">
      <a href="#tokens">Tokens</a>
    </nav>
  </main>
  <div id="toast-region" aria-live="polite"></div>
</body>
</html>
"""


class TestVerifyOutput(unittest.TestCase):
    def test_valid_design_and_html_passes_cleanly(self) -> None:
        report = vo.verify_output(VALID_HTML, VALID_DESIGN)
        self.assertTrue(report.ok, msg=f"Unexpected errors: {report.errors}")
        self.assertEqual(report.errors, [])
        self.assertEqual(report.warnings, [])
        self.assertEqual(
            report.html_tokens,
            ["--color-accent", "--color-bg", "--color-scrim", "--color-text"],
        )

    def test_token_sync_mismatch_detected(self) -> None:
        extra_design = VALID_DESIGN + "| `--color-ghost` | `#000000` | Extra | - | `[Turunan]` |\n"
        report_extra = vo.verify_output(VALID_HTML, extra_design)
        self.assertFalse(report_extra.ok)
        self.assertTrue(any("--color-ghost" in err for err in report_extra.errors))

        missing_design = VALID_DESIGN.replace("`--color-accent`", "`--color-renamed`")
        report_missing = vo.verify_output(VALID_HTML, missing_design)
        self.assertFalse(report_missing.ok)
        self.assertTrue(any("--color-accent" in err for err in report_missing.errors))

    def test_raw_colors_outside_root_rejected(self) -> None:
        html_raw_style = VALID_HTML.replace(
            "background: var(--color-bg);",
            "background: #FAFAFA; border-color: rgba(0, 0, 0, 0.2);",
        )
        report = vo.verify_output(html_raw_style, VALID_DESIGN)
        self.assertFalse(report.ok)
        self.assertTrue(any("#FAFAFA" in err and "rgba(0, 0, 0, 0.2)" in err for err in report.errors))

        html_raw_inline = VALID_HTML.replace(
            '<main id="catalog">',
            '<main id="catalog" style="color: hsl(220, 90%, 50%)">',
        )
        report_inline = vo.verify_output(html_raw_inline, VALID_DESIGN)
        self.assertFalse(report_inline.ok)
        self.assertTrue(any("hsl(220, 90%, 50%)" in err for err in report_inline.errors))

    def test_landmark_main_and_nav_aria_label_rules(self) -> None:
        # Two active <main> fails
        html_two_mains = VALID_HTML.replace(
            '<section aria-label="Komposisi Utama">',
            '<main aria-label="Komposisi Utama">',
        ).replace("</section>", "</main>", 1)
        report_two = vo.verify_output(html_two_mains, VALID_DESIGN)
        self.assertFalse(report_two.ok)
        self.assertTrue(any("<main>" in err for err in report_two.errors))

        # One active <main> + one <main hidden> passes
        html_hidden_main = VALID_HTML.replace(
            '<section aria-label="Komposisi Utama">',
            '<main hidden aria-label="Komposisi Utama">',
        ).replace("</section>", "</main>", 1)
        report_hidden = vo.verify_output(html_hidden_main, VALID_DESIGN)
        self.assertTrue(report_hidden.ok, msg=f"Unexpected errors: {report_hidden.errors}")

        # Missing aria-label on <nav> fails
        html_missing_nav = VALID_HTML.replace('aria-label="Navigasi Aplikasi"', "")
        report_nav = vo.verify_output(html_missing_nav, VALID_DESIGN)
        self.assertFalse(report_nav.ok)
        self.assertTrue(any("<nav>" in err for err in report_nav.errors))

        # Duplicate aria-label on <nav> fails
        html_dup_nav = VALID_HTML.replace(
            'aria-label="Navigasi Katalog Komponen"',
            'aria-label="Navigasi Aplikasi"',
        )
        report_dup = vo.verify_output(html_dup_nav, VALID_DESIGN)
        self.assertFalse(report_dup.ok)
        self.assertTrue(any("duplikat" in err for err in report_dup.errors))

    def test_external_urls_and_aria_live_polite(self) -> None:
        html_bad_img = VALID_HTML.replace(
            "</main>",
            '<img src="https://images.example.com/photo.jpg" alt="Demo"></main>',
        )
        report_img = vo.verify_output(html_bad_img, VALID_DESIGN)
        self.assertFalse(report_img.ok)
        self.assertTrue(any("images.example.com" in err for err in report_img.errors))

        html_bad_css_url = VALID_HTML.replace(
            ".btn {",
            ".btn { background-image: url('https://cdn.example.com/bg.png');",
        )
        report_css = vo.verify_output(html_bad_css_url, VALID_DESIGN)
        self.assertFalse(report_css.ok)
        self.assertTrue(any("cdn.example.com" in err for err in report_css.errors))

        html_no_live = VALID_HTML.replace('aria-live="polite"', "")
        report_live = vo.verify_output(html_no_live, VALID_DESIGN)
        self.assertFalse(report_live.ok)
        self.assertTrue(any("aria-live" in err for err in report_live.errors))

    def test_overflow_hidden_with_position_sticky_warning_and_strict_mode(self) -> None:
        html_sticky_warn = VALID_HTML.replace(
            ".btn {",
            ".stage { overflow: hidden; } .sticky-bar { position: sticky; top: 0; } .btn {",
        )
        report = vo.verify_output(html_sticky_warn, VALID_DESIGN)
        self.assertTrue(report.ok)
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("overflow: hidden", report.warnings[0])

        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            html_file = tmpdir / "index.html"
            design_file = tmpdir / "DESIGN.md"
            html_file.write_text(html_sticky_warn, encoding="utf-8")
            design_file.write_text(VALID_DESIGN, encoding="utf-8")

            stdout_default = io.StringIO()
            with redirect_stdout(stdout_default):
                code_default = vo.main(
                    ["--design", str(design_file), "--html", str(html_file), "--json"]
                )
            self.assertEqual(code_default, 0)
            data_default = json.loads(stdout_default.getvalue())
            self.assertTrue(data_default["ok"])
            self.assertEqual(len(data_default["warnings"]), 1)

            stdout_strict = io.StringIO()
            with redirect_stdout(stdout_strict):
                code_strict = vo.main(
                    ["--design", str(design_file), "--html", str(html_file), "--strict"]
                )
            self.assertEqual(code_strict, 1)
            self.assertIn("FAIL", stdout_strict.getvalue())

            # Missing file fails cleanly
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code_missing = vo.main(["--html", str(tmpdir / "missing.html")])
            self.assertEqual(code_missing, 1)
            self.assertIn("Error:", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
