#!/usr/bin/env python3
"""Deterministic validator for DESIGN.md and index.html (100% Python stdlib).

Checks:
  1. 1:1 CSS custom property (--*) token sync between :root in index.html and DESIGN.md
     (without misclassifying CLI flags like --image, --contrast, --blend, --strict).
  2. No raw colors (#HEX, rgb(), rgba(), hsl(), hsla()) in CSS rules outside :root.
  3. HTML5 & accessibility invariants:
     - At most one active (visible) <main> element.
     - Every <nav> has a non-empty, unique aria-label.
     - No external asset/resource URLs other than Google Fonts (fonts.googleapis.com / fonts.gstatic.com),
       including <script src>, <iframe>, and CSS @import / url().
     - Presence of an aria-live="polite" container in the initial DOM.
  4. Static XSS / unsafe DOM & JS execution checks:
     - Rejects innerHTML, outerHTML, insertAdjacentHTML, document.write(, eval(, new Function(,
       javascript: URLs, and inline HTML event handler attributes (onclick=, onerror=, onload=, etc.).
  5. Warning when overflow: hidden co-occurs with position: sticky.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import urlparse

ALLOWED_EXTERNAL_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com"}
KNOWN_CLI_FLAGS = frozenset(
    {
        "--image",
        "--contrast",
        "--blend",
        "--top",
        "--text",
        "--json",
        "--html",
        "--design",
        "--strict",
        "--help",
        "--version",
    }
)

CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
SHELL_FENCED_BLOCK_RE = re.compile(
    r"```(?:bash|sh|shell|zsh|console|powershell|pwsh|cmd|bat)\b[^\n]*\n.*?```",
    re.IGNORECASE | re.DOTALL,
)
ROOT_BLOCK_RE = re.compile(r":root\s*\{([^{}]*)\}")
TOKEN_DECL_RE = re.compile(r"(?:^|[;\s])(--[a-zA-Z][a-zA-Z0-9_-]*)\s*:")
DESIGN_TOKEN_RE = re.compile(r"(?:^|[^a-zA-Z0-9_-])(--[a-zA-Z][a-zA-Z0-9_-]*)")
INNER_BLOCK_RE = re.compile(r"\{([^{}]+)\}")
CSS_URL_RE = re.compile(
    r"url\s*\(\s*(?:(['\"])([^'\"]+)\1|([^)'\"\s]+))\s*\)",
    re.IGNORECASE,
)
CSS_IMPORT_RE = re.compile(
    r"""@import\s+(?:url\s*\(\s*)?(?:(['"])([^'"]+)\1|([^\s;'"()]+))""",
    re.IGNORECASE,
)
INLINE_EVENT_ATTR_RE = re.compile(r"^on[a-z]+$")
JS_UNSAFE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("innerHTML", re.compile(r"\binnerHTML\b")),
    ("outerHTML", re.compile(r"\bouterHTML\b")),
    ("insertAdjacentHTML", re.compile(r"\binsertAdjacentHTML\b")),
    ("document.write(", re.compile(r"\bdocument\s*\.\s*writ(?:e|eln)\s*\(")),
    (
        "eval(",
        re.compile(r"(?:^|[^.\w$]|\b(?:window|self|globalThis)\s*\.\s*)eval\s*\("),
    ),
    ("new Function(", re.compile(r"\bnew\s+Function\s*\(")),
    ("javascript:", re.compile(r"""(['"`])\s*javascript\s*:""", re.IGNORECASE)),
)
RAW_HEX_RE = re.compile(
    r"(?:^|[:,\s(])(#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8}))(?![a-zA-Z0-9_-])"
)
RAW_FUNC_COLOR_RE = re.compile(r"\b(?:rgba?|hsla?)\s*\([^)]*\)", re.IGNORECASE)
OVERFLOW_HIDDEN_RE = re.compile(
    r"\boverflow(?:-[xy])?\s*:\s*[^;{}]*\bhidden\b", re.IGNORECASE
)
POSITION_STICKY_RE = re.compile(
    r"\bposition\s*:\s*(?:-webkit-)?sticky\b", re.IGNORECASE
)


@dataclass
class VerificationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    html_tokens: list[str] = field(default_factory=list)
    design_tokens: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": self.errors,
            "warnings": self.warnings,
            "html_token_count": len(self.html_tokens),
            "design_token_count": len(self.design_tokens),
        }


class _HTMLInspector(HTMLParser):
    """Extract <style>/<script> contents, landmarks, aria-live, URLs, and inline handlers."""

    RESOURCE_ATTRS: dict[str, tuple[str, ...]] = {
        "link": ("href",),
        "script": ("src",),
        "img": ("src", "srcset"),
        "source": ("src", "srcset"),
        "video": ("src", "poster"),
        "audio": ("src",),
        "iframe": ("src",),
        "object": ("data",),
        "embed": ("src",),
    }
    URL_CHECK_ATTRS: frozenset[str] = frozenset(
        {"href", "src", "srcset", "poster", "data", "action", "formaction", "cite", "xlink:href"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_style = False
        self._current_style: list[str] = []
        self._in_script = False
        self._current_script: list[str] = []
        self.style_blocks: list[str] = []
        self.script_blocks: list[str] = []
        self.inline_styles: list[str] = []
        self.active_main_count = 0
        self.total_main_count = 0
        self.nav_labels: list[str | None] = []
        self.has_aria_live_polite = False
        self.resource_urls: list[tuple[str, str, bool]] = []
        self.inline_event_handlers: list[tuple[str, str]] = []
        self.javascript_urls: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}

        if tag_lower == "style":
            self._in_style = True
            self._current_style = []
        elif tag_lower == "script":
            self._in_script = True
            self._current_script = []

        if "style" in attr_map and attr_map["style"].strip():
            self.inline_styles.append(attr_map["style"])

        for attr_name in attr_map:
            if INLINE_EVENT_ATTR_RE.match(attr_name):
                self.inline_event_handlers.append((f"<{tag_lower}>", attr_name))

        for attr_name in self.URL_CHECK_ATTRS:
            val = attr_map.get(attr_name, "").strip()
            if not val:
                continue
            candidates = (
                [part.strip().split()[0] for part in val.split(",") if part.strip()]
                if attr_name == "srcset"
                else [val]
            )
            for candidate in candidates:
                if _is_javascript_url(candidate):
                    self.javascript_urls.append((f"<{tag_lower} {attr_name}>", candidate))

        if attr_map.get("aria-live", "").strip().lower() == "polite":
            self.has_aria_live_polite = True

        if tag_lower == "main":
            self.total_main_count += 1
            is_hidden = "hidden" in attr_map or bool(
                re.search(r"\bdisplay\s*:\s*none\b", attr_map.get("style", ""), re.IGNORECASE)
            )
            if not is_hidden:
                self.active_main_count += 1

        if tag_lower == "nav":
            raw_label = attr_map.get("aria-label")
            self.nav_labels.append(raw_label.strip() if raw_label is not None else None)

        if tag_lower in self.RESOURCE_ATTRS:
            allow_google_fonts = tag_lower == "link"
            for attr_name in self.RESOURCE_ATTRS[tag_lower]:
                val = attr_map.get(attr_name, "").strip()
                if not val:
                    continue
                if attr_name == "srcset":
                    for part in val.split(","):
                        candidate = part.strip().split()[0] if part.strip() else ""
                        if candidate:
                            self.resource_urls.append(
                                (f"<{tag_lower} {attr_name}>", candidate, allow_google_fonts)
                            )
                else:
                    self.resource_urls.append(
                        (f"<{tag_lower} {attr_name}>", val, allow_google_fonts)
                    )

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower == "style" and self._in_style:
            self.style_blocks.append("".join(self._current_style))
            self._in_style = False
            self._current_style = []
        elif tag_lower == "script" and self._in_script:
            self.script_blocks.append("".join(self._current_script))
            self._in_script = False
            self._current_script = []

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._current_style.append(data)
        elif self._in_script:
            self._current_script.append(data)


def _is_javascript_url(url: str) -> bool:
    normalized = re.sub(r"[\s\x00-\x1f]+", "", url).lower()
    return normalized.startswith("javascript:")


def _is_disallowed_external_url(url: str, allow_google_fonts: bool = True) -> bool:
    cleaned = url.strip()
    lowered = cleaned.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://") or lowered.startswith("//")):
        return False
    if not allow_google_fonts:
        return True
    parsed = urlparse("https:" + cleaned if lowered.startswith("//") else cleaned)
    host = (parsed.hostname or "").lower()
    return host not in ALLOWED_EXTERNAL_HOSTS


def _strip_js_comments(js_code: str) -> str:
    """Strip JS // and /* */ comments outside string/template literals."""
    out: list[str] = []
    i = 0
    n = len(js_code)
    while i < n:
        ch = js_code[i]
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                cur = js_code[i]
                out.append(cur)
                if cur == "\\" and i + 1 < n:
                    out.append(js_code[i + 1])
                    i += 2
                    continue
                if cur == quote:
                    i += 1
                    break
                i += 1
        elif ch == "/" and i + 1 < n and js_code[i + 1] == "*":
            i += 2
            while i + 1 < n and not (js_code[i] == "*" and js_code[i + 1] == "/"):
                i += 1
            i += 2
            out.append(" ")
        elif ch == "/" and i + 1 < n and js_code[i + 1] == "/":
            i += 2
            while i < n and js_code[i] != "\n":
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _extract_design_tokens(design_text: str, html_token_set: set[str]) -> set[str]:
    """Extract CSS custom property names from DESIGN.md, ignoring CLI flags."""
    without_shell_blocks = SHELL_FENCED_BLOCK_RE.sub("", design_text)
    raw_tokens = set(DESIGN_TOKEN_RE.findall(without_shell_blocks))
    return {
        tok
        for tok in raw_tokens
        if tok in html_token_set or tok not in KNOWN_CLI_FLAGS
    }


def _find_raw_colors_in_decl_block(decl_block: str) -> list[str]:
    without_urls = re.sub(r"url\s*\([^)]*\)", "url()", decl_block, flags=re.IGNORECASE)
    found: list[str] = []
    found.extend(RAW_HEX_RE.findall(without_urls))
    found.extend(RAW_FUNC_COLOR_RE.findall(without_urls))
    return found


def verify_output(html_text: str, design_text: str | None = None) -> VerificationReport:
    """Validate index.html and (optionally) DESIGN.md against skill invariants."""
    report = VerificationReport()
    inspector = _HTMLInspector()
    inspector.feed(html_text)
    inspector.close()

    all_css_raw = "\n".join(inspector.style_blocks)
    all_css = CSS_COMMENT_RE.sub("", all_css_raw)

    # 1. Extract :root tokens and compare against DESIGN.md if provided
    html_token_set: set[str] = set()
    root_matches = list(ROOT_BLOCK_RE.finditer(all_css))
    if not root_matches:
        report.errors.append("Tidak ditemukan blok `:root { ... }` pada <style> di index.html.")
    else:
        for match in root_matches:
            html_token_set.update(TOKEN_DECL_RE.findall(match.group(1)))
        if not html_token_set:
            report.errors.append("Blok `:root` di index.html tidak mendefinisikan token CSS (`--*`).")

    report.html_tokens = sorted(html_token_set)

    if design_text is not None:
        design_token_set = _extract_design_tokens(design_text, html_token_set)
        report.design_tokens = sorted(design_token_set)

        missing_in_design = sorted(html_token_set - design_token_set)
        extra_in_design = sorted(design_token_set - html_token_set)
        if missing_in_design:
            report.errors.append(
                "Token di `:root` index.html tidak tercatat di DESIGN.md: "
                + ", ".join(missing_in_design)
            )
        if extra_in_design:
            report.errors.append(
                "Token tercatat di DESIGN.md tetapi tidak didefinisikan di `:root` index.html: "
                + ", ".join(extra_in_design)
            )

    # 2. Check for raw colors outside :root
    css_outside_root = ROOT_BLOCK_RE.sub("", all_css)
    raw_colors_found: list[str] = []
    for block_match in INNER_BLOCK_RE.finditer(css_outside_root):
        raw_colors_found.extend(_find_raw_colors_in_decl_block(block_match.group(1)))
    for inline_css in inspector.inline_styles:
        raw_colors_found.extend(_find_raw_colors_in_decl_block(inline_css))

    if raw_colors_found:
        unique_raw = list(dict.fromkeys(raw_colors_found))
        report.errors.append(
            "Ditemukan warna mentah di aturan CSS di luar `:root`: " + ", ".join(unique_raw)
        )

    # 3. HTML5 & accessibility checks
    if inspector.active_main_count > 1:
        report.errors.append(
            f"Ditemukan {inspector.active_main_count} elemen `<main>` aktif; "
            "hanya boleh ada satu `<main>` yang terlihat."
        )
    elif inspector.active_main_count == 0:
        report.warnings.append(
            "Tidak ditemukan elemen `<main>` yang terlihat di index.html."
        )

    seen_nav_labels: set[str] = set()
    for idx, label in enumerate(inspector.nav_labels, start=1):
        if not label:
            report.errors.append(
                f"Elemen `<nav>` ke-{idx} tidak memiliki `aria-label` yang deskriptif."
            )
        else:
            normalized_label = label.casefold()
            if normalized_label in seen_nav_labels:
                report.errors.append(
                    f"Elemen `<nav>` memiliki `aria-label` duplikat: '{label}'."
                )
            seen_nav_labels.add(normalized_label)

    if not inspector.has_aria_live_polite:
        report.errors.append(
            "Tidak ditemukan kontainer `aria-live=\"polite\"` pada DOM awal untuk Toast/notifikasi."
        )

    # External URL checks (HTML attributes + CSS @import + CSS url())
    disallowed_urls: list[str] = []
    js_url_findings: list[str] = [
        f"{source_label}: {url}" for source_label, url in inspector.javascript_urls
    ]

    for source_label, url, allow_google_fonts in inspector.resource_urls:
        if _is_disallowed_external_url(url, allow_google_fonts=allow_google_fonts):
            disallowed_urls.append(f"{source_label}: {url}")

    seen_css_disallowed: set[str] = set()
    for css_src in [all_css, *inspector.inline_styles]:
        for _quote, quoted_import, unquoted_import in CSS_IMPORT_RE.findall(css_src):
            import_url = quoted_import or unquoted_import
            if _is_javascript_url(import_url):
                js_url_findings.append(f"CSS @import: {import_url}")
            elif _is_disallowed_external_url(import_url, allow_google_fonts=True):
                if import_url not in seen_css_disallowed:
                    seen_css_disallowed.add(import_url)
                    disallowed_urls.append(f"CSS @import: {import_url}")

        for _quote, quoted_url, unquoted_url in CSS_URL_RE.findall(css_src):
            css_url = quoted_url or unquoted_url
            if _is_javascript_url(css_url):
                js_url_findings.append(f"CSS url(): {css_url}")
            elif _is_disallowed_external_url(css_url, allow_google_fonts=True):
                if css_url not in seen_css_disallowed:
                    seen_css_disallowed.add(css_url)
                    disallowed_urls.append(f"CSS url(): {css_url}")

    if disallowed_urls:
        report.errors.append(
            "Ditemukan URL eksternal selain Google Fonts: " + "; ".join(disallowed_urls)
        )

    # 4. Static XSS / unsafe DOM & JS execution checks
    if inspector.inline_event_handlers:
        formatted_handlers = list(
            dict.fromkeys(f"{tag} {attr}=" for tag, attr in inspector.inline_event_handlers)
        )
        report.errors.append(
            "Ditemukan atribut event handler inline berbahaya di HTML: "
            + ", ".join(formatted_handlers)
        )

    if js_url_findings:
        report.errors.append(
            "Ditemukan URL `javascript:` berbahaya: "
            + "; ".join(dict.fromkeys(js_url_findings))
        )

    unsafe_js_hits: list[str] = []
    for script_src in inspector.script_blocks:
        stripped_js = _strip_js_comments(script_src)
        for label, pattern in JS_UNSAFE_PATTERNS:
            if pattern.search(stripped_js):
                unsafe_js_hits.append(label)

    if unsafe_js_hits:
        unique_hits = list(dict.fromkeys(unsafe_js_hits))
        report.errors.append(
            "Ditemukan pola JS/DOM berisiko XSS atau eksekusi kode dinamis: "
            + ", ".join(unique_hits)
        )

    # 5. Warning when overflow: hidden co-occurs with position: sticky
    combined_css = "\n".join([all_css, *inspector.inline_styles])
    if OVERFLOW_HIDDEN_RE.search(combined_css) and POSITION_STICKY_RE.search(combined_css):
        report.warnings.append(
            "Ditemukan `overflow: hidden` bersamaan dengan `position: sticky`; "
            "pastikan `overflow: hidden` tidak membungkus elemen sticky (gunakan `overflow: clip`)."
        )

    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validator deterministik sinkronisasi token, CSS, aksesibilitas, dan URL untuk DESIGN.md & index.html."
    )
    parser.add_argument(
        "--html",
        required=True,
        metavar="PATH",
        help="Path ke file index.html yang akan divalidasi.",
    )
    parser.add_argument(
        "--design",
        metavar="PATH",
        help="Opsional: path ke file DESIGN.md untuk memverifikasi sinkronisasi token 1:1.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Perlakukan peringatan (warning) sebagai kegagalan (exit code 1).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Cetak hasil validasi dalam format JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        html_path = Path(args.html)
        html_text = html_path.read_text(encoding="utf-8")

        design_text: str | None = None
        if args.design:
            design_path = Path(args.design)
            design_text = design_path.read_text(encoding="utf-8")

        report = verify_output(html_text, design_text)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    has_failure = (not report.ok) or (args.strict and len(report.warnings) > 0)

    if args.json:
        payload = report.to_dict()
        if args.strict and len(report.warnings) > 0:
            payload["ok"] = False
        print(json.dumps(payload, indent=2))
    else:
        status = "FAIL" if has_failure else "PASS"
        print(
            f"Verification: {status} "
            f"({len(report.errors)} error(s), {len(report.warnings)} warning(s), "
            f"{len(report.html_tokens)} token(s) in :root)"
        )
        for err in report.errors:
            print(f"  [ERROR] {err}")
        for warn in report.warnings:
            print(f"  [WARN]  {warn}")

    return 1 if has_failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
