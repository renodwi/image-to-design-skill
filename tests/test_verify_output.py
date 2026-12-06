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

## 3. Colors
| Token | Value | Role | Contrast (WCAG) | Status |
|---|---|---|---|---|
| `--color-bg` | `#FFFFFF` | Background | - | `[Measured]` |
| `--color-text` | `#111827` | Primary text | `17.7:1` | `[Measured]` |
| `--color-accent` | `#2563EB` | Accent | `5.1:1` | `[Measured]` |
| `--color-scrim` | `rgba(15, 23, 42, 0.5)` | Overlay | - | `[Derived]` |
"""

VALID_HTML = """<!DOCTYPE html>
<html lang="en">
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
  <section aria-label="Main Composition">
    <nav aria-label="Application Navigation">
      <a href="#facade">Home</a>
    </nav>
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" aria-hidden="true">
      <defs><filter id="abc123"></filter></defs>
      <path d="M4 12h16" stroke="currentColor" />
    </svg>
  </section>
  <main id="catalog">
    <nav aria-label="Component Catalog Navigation">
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
        extra_design = VALID_DESIGN + "| `--color-ghost` | `#000000` | Extra | - | `[Derived]` |\n"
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
            '<section aria-label="Main Composition">',
            '<main aria-label="Main Composition">',
        ).replace("</section>", "</main>", 1)
        report_two = vo.verify_output(html_two_mains, VALID_DESIGN)
        self.assertFalse(report_two.ok)
        self.assertTrue(any("<main>" in err for err in report_two.errors))

        # One active <main> + one <main hidden> passes
        html_hidden_main = VALID_HTML.replace(
            '<section aria-label="Main Composition">',
            '<main hidden aria-label="Main Composition">',
        ).replace("</section>", "</main>", 1)
        report_hidden = vo.verify_output(html_hidden_main, VALID_DESIGN)
        self.assertTrue(report_hidden.ok, msg=f"Unexpected errors: {report_hidden.errors}")

        # Missing aria-label on <nav> fails
        html_missing_nav = VALID_HTML.replace('aria-label="Application Navigation"', "")
        report_nav = vo.verify_output(html_missing_nav, VALID_DESIGN)
        self.assertFalse(report_nav.ok)
        self.assertTrue(any("<nav>" in err for err in report_nav.errors))

        # Duplicate aria-label on <nav> fails
        html_dup_nav = VALID_HTML.replace(
            'aria-label="Component Catalog Navigation"',
            'aria-label="Application Navigation"',
        )
        report_dup = vo.verify_output(html_dup_nav, VALID_DESIGN)
        self.assertFalse(report_dup.ok)
        self.assertTrue(any("duplicate" in err for err in report_dup.errors))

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

    def test_cli_flags_in_design_md_not_misclassified_as_missing_css_tokens(self) -> None:
        design_with_cli_flags = (
            VALID_DESIGN
            + "\n## 12. Execution Instructions for Other AI\n"
            + "Extract colors with `--image`, check contrast `--contrast`, blend `--blend` + `--text`, "
            + "and validate `--design` `--html` `--strict` `--json` (`--top 8`).\n"
            + "```bash\n"
            + "python scripts/extract_palette.py --image screen.png --top 8 --json\n"
            + "python scripts/verify_output.py --design DESIGN.md --html index.html --strict --full-page\n"
            + "```\n"
        )
        report = vo.verify_output(VALID_HTML, design_with_cli_flags)
        self.assertTrue(report.ok, msg=f"Unexpected errors: {report.errors}")
        self.assertEqual(
            report.design_tokens,
            ["--color-accent", "--color-bg", "--color-scrim", "--color-text"],
        )

        # If a real CSS token happens to share a name with a CLI flag (e.g. --text), it is still synced
        html_with_text_token = VALID_HTML.replace(
            "--color-scrim: rgba(15, 23, 42, 0.5);",
            "--color-scrim: rgba(15, 23, 42, 0.5);\n      --text: #111827;",
        )
        report_missing_text = vo.verify_output(html_with_text_token, VALID_DESIGN)
        self.assertFalse(report_missing_text.ok)
        self.assertTrue(any("--text" in err for err in report_missing_text.errors))

        design_with_text_token = VALID_DESIGN + "| `--text` | `#111827` | Text alias | `17.7:1` | `[Measured]` |\n"
        report_synced_text = vo.verify_output(html_with_text_token, design_with_text_token)
        self.assertTrue(report_synced_text.ok, msg=f"Unexpected errors: {report_synced_text.errors}")

    def test_xss_and_unsafe_dom_patterns_rejected(self) -> None:
        # Safe JS comments and safe DOM APIs must pass
        safe_script = """
        <script>
          // Avoid innerHTML, outerHTML, insertAdjacentHTML, document.write(, eval(, new Function(
          /* javascript: and onclick= are forbidden */
          const node = document.createElement("span");
          node.textContent = "Safe";
          const calc = { evaluate: (x) => x + 1 };
          calc.evaluate(1);
        </script>
        </body>"""
        report_safe = vo.verify_output(VALID_HTML.replace("</body>", safe_script), VALID_DESIGN)
        self.assertTrue(report_safe.ok, msg=f"Unexpected errors: {report_safe.errors}")

        unsafe_snippets = [
            ("innerHTML", "<script>el.innerHTML = userText;</script>"),
            ("outerHTML", "<script>el.outerHTML = '<p>x</p>';</script>"),
            ("insertAdjacentHTML", "<script>el.insertAdjacentHTML('beforeend', data);</script>"),
            ("document.write(", "<script>document.write('<p>hi</p>');</script>"),
            ("eval(", "<script>eval('1 + 1');</script>"),
            ("eval(", "<script>window.eval('1 + 1');</script>"),
            ("new Function(", "<script>const fn = new Function('return 1');</script>"),
            ("javascript:", "<script>const url = 'javascript:alert(1)';</script>"),
        ]
        for expected_label, snippet in unsafe_snippets:
            with self.subTest(snippet=snippet):
                html_bad = VALID_HTML.replace("</body>", f"{snippet}\n</body>")
                report = vo.verify_output(html_bad, VALID_DESIGN)
                self.assertFalse(report.ok)
                self.assertTrue(
                    any(expected_label in err for err in report.errors),
                    msg=f"Expected {expected_label} in errors, got: {report.errors}",
                )

        # Inline HTML event handlers (onclick=, onerror=, onload=, onmouseover=)
        for handler_attr in ('onclick="doIt()"', 'onerror="alert(1)"', 'onload="init()"', 'onmouseover="x()"'):
            with self.subTest(handler_attr=handler_attr):
                html_evt = VALID_HTML.replace(
                    '<div id="toast-region" aria-live="polite"></div>',
                    f'<div id="toast-region" aria-live="polite" {handler_attr}></div>',
                )
                report_evt = vo.verify_output(html_evt, VALID_DESIGN)
                self.assertFalse(report_evt.ok)
                self.assertTrue(any("inline HTML event handler" in err for err in report_evt.errors))

        # javascript: URLs in HTML attributes and CSS
        js_url_cases = [
            VALID_HTML.replace('<a href="#facade">', '<a href="javascript:alert(1)">'),
            VALID_HTML.replace('<a href="#facade">', '<a href="  JaVaScRiPt:alert(1)">'),
            VALID_HTML.replace("</main>", '<form action="javascript:void(0)"></form></main>'),
            VALID_HTML.replace(".btn {", ".btn { background-image: url('javascript:alert(1)');"),
            VALID_HTML.replace("/* Comment", '@import "javascript:alert(1)";\n    /* Comment'),
        ]
        for case_html in js_url_cases:
            with self.subTest(case_html=case_html[:120]):
                report_js_url = vo.verify_output(case_html, VALID_DESIGN)
                self.assertFalse(report_js_url.ok)
                self.assertTrue(
                    any("javascript:" in err for err in report_js_url.errors),
                    msg=f"Expected javascript: error, got: {report_js_url.errors}",
                )

    def test_disallowed_external_urls_in_script_iframe_and_css_import(self) -> None:
        # <script src> disallowed (even Google Fonts host must not be loaded via <script>)
        for script_url in ("https://cdn.example.com/app.js", "https://fonts.googleapis.com/css2?family=Inter"):
            html_script = VALID_HTML.replace("</body>", f'<script src="{script_url}"></script></body>')
            report_script = vo.verify_output(html_script, VALID_DESIGN)
            self.assertFalse(report_script.ok)
            self.assertTrue(any("<script src>" in err for err in report_script.errors))

        # <iframe> disallowed
        html_iframe = VALID_HTML.replace("</main>", '<iframe src="https://evil.example.com/frame"></iframe></main>')
        report_iframe = vo.verify_output(html_iframe, VALID_DESIGN)
        self.assertFalse(report_iframe.ok)
        self.assertTrue(any("<iframe src>" in err for err in report_iframe.errors))

        # CSS @import disallowed for external hosts (both quoted and url() forms)
        for import_rule in (
            '@import "https://cdn.example.com/styles.css";',
            "@import url('https://cdn.example.com/styles.css');",
            "@import url(//cdn.example.com/styles.css);",
        ):
            html_import = VALID_HTML.replace("/* Comment", f"{import_rule}\n    /* Comment")
            report_import = vo.verify_output(html_import, VALID_DESIGN)
            self.assertFalse(report_import.ok)
            self.assertTrue(any("CSS @import" in err for err in report_import.errors))

        # CSS @import for Google Fonts (including semicolon in weights) must still be allowed
        html_gfont_import = VALID_HTML.replace(
            "/* Comment",
            "@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600&display=swap');\n    /* Comment",
        )
        report_gfont = vo.verify_output(html_gfont_import, VALID_DESIGN)
        self.assertTrue(report_gfont.ok, msg=f"Unexpected errors: {report_gfont.errors}")


if __name__ == "__main__":
    unittest.main()
