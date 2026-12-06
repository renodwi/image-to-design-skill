![image-to-design](./image-to-design.png)

# image-to-design-skill

A deterministic AI coding-agent skill that analyzes a reference image (UI screenshot, mockup, wireframe, sketch, poster, or photo) and produces two **1:1 synchronized** deliverables:

1. **`DESIGN.md`** — Narrative design system specification (visual archetype, color & WCAG AA contrast audit, typography, spacing/grid, shape/depth, component specs, do/don't rules, and AI-executable handoff rules).
2. **`index.html`** — Self-contained HTML/CSS/Vanilla JS implementation combining a faithful reconstruction of the reference layout (**Main Composition**) with an interactive **Component Catalog** sharing the exact `:root` CSS custom properties documented in `DESIGN.md`.

> **Language Note:** The internal instructions inside [SKILL.md](./SKILL.md) are written in Indonesian, while the skill explicitly adapts all generated explanations, headings, component catalog UI, and summaries to **match the user's prompt language** (e.g., English, Indonesian, or other languages) while preserving the UI copy seen in the reference image.

---

## Key Capabilities

- **Epistemic Transparency:** Distinguishes `[Teramati]` / `[Observed]` and `[Terukur]` / `[Measured]` values from `[Perkiraan]` / `[Estimated]` and `[Turunan]` / `[Derived]` decisions.
- **Deterministic Palette & WCAG AA Tooling:** Includes [scripts/extract_palette.py](./scripts/extract_palette.py) for clustering dominant UI colors (preserving tiny high-contrast CTAs and accents) and verifying WCAG AA contrast (`>= 4.5:1` normal text, `>= 3.0:1` large text / non-text UI) including `color-mix(in srgb, ...)` / semi-transparent blends.
- **Automated 1:1 & Security Verification:** Includes [scripts/verify_output.py](./scripts/verify_output.py) to validate token sync between `DESIGN.md` and `:root`, forbid raw colors outside `:root`, enforce HTML5 landmark & `aria-live="polite"` accessibility invariants, block disallowed external URLs (only Google Fonts is allowed), and statically catch XSS/unsafe DOM patterns.
- **100% Local & Offline Scripts:** All scripts run locally without network requests, `subprocess`, `os.system`, or `eval`/`exec`.

---

## Prerequisites

- **Python 3.10+**
- **Pillow (`pillow>=10.0.0`)** — **only** required if you run `scripts/extract_palette.py --image <path>` to sample pixels from an image.
- **Zero-dependency stdlib mode:** `extract_palette.py --contrast`, `extract_palette.py --blend`, and the entire `scripts/verify_output.py` validator use **100% Python standard library** with no third-party dependencies.

Install the optional image-extraction dependency:

```bash
pip install -r requirements.txt
```

---

## Installation

Clone or copy this repository into the skills directory used by your coding agent:

### Antigravity

- **Workspace-scoped** (shared with a project):
  ```bash
  git clone https://github.com/renodwi/image-to-design-skill.git .agents/skills/image-to-design
  ```
- **Global** (available across all workspaces):
  ```bash
  git clone https://github.com/renodwi/image-to-design-skill.git ~/.gemini/config/skills/image-to-design
  ```

### Claude Code

- **Personal (global):**
  ```bash
  git clone https://github.com/renodwi/image-to-design-skill.git ~/.claude/skills/image-to-design
  ```
- **Project-scoped:**
  ```bash
  git clone https://github.com/renodwi/image-to-design-skill.git .claude/skills/image-to-design
  ```

### Codex & Cursor

- **Codex:**
  ```bash
  git clone https://github.com/renodwi/image-to-design-skill.git ~/.codex/skills/image-to-design
  ```
- **Cursor:**
  ```bash
  git clone https://github.com/renodwi/image-to-design-skill.git .cursor/skills/image-to-design
  ```

---

## Example Prompts

Attach or provide a reference image and prompt your agent, for example:

- *"Turn this screenshot into a 1:1 synchronized `DESIGN.md` and self-contained `index.html` design system."*
- *"Extract design tokens from this UI mockup and build an interactive living styleguide in HTML/CSS."*
- *"Build a full design system (complete component catalog) from these desktop and mobile screenshots."*
- *"Buatkan `DESIGN.md` dan `index.html` styleguide interaktif dari screenshot UI ini."*

---

## CLI Usage & Verification

### 1. Palette Extraction & WCAG AA Contrast (`scripts/extract_palette.py`)

Extract dominant colors from an image (requires `Pillow`):

```bash
python scripts/extract_palette.py --image path/to/screenshot.png --top 8
python scripts/extract_palette.py --image path/to/screenshot.png --top 8 --json
```

Check WCAG AA contrast ratios for two or more HEX colors (100% stdlib):

```bash
python scripts/extract_palette.py --contrast "#111827" "#FFFFFF" "#2563EB"
python scripts/extract_palette.py --contrast "#111827@70%" "#FFFFFF"
```

Evaluate `color-mix(in srgb, ...)` / semi-transparent tint blends over a background (100% stdlib):

```bash
python scripts/extract_palette.py --blend "#EF4444" 12% "#FFFFFF" --text "#991B1B" --json
```

### 2. Output Validator (`scripts/verify_output.py`)

Validate `DESIGN.md` and `index.html` synchronization, CSS token hygiene, accessibility landmarks, external URL restrictions, and static XSS/DOM safety rules (100% stdlib):

```bash
python scripts/verify_output.py --design DESIGN.md --html index.html
python scripts/verify_output.py --design DESIGN.md --html index.html --strict --json
```

With `--strict`, any warnings (such as `overflow: hidden` combined with `position: sticky`, or missing active `<main>`) cause a non-zero exit code (`1`).

### 3. Run Unit Tests

```bash
python -m unittest discover -s tests -v
```

---

## Repository Structure

```text
image-to-design-skill/
├── SKILL.md                    # Core skill specification and workflow rules
├── README.md                   # Public documentation and usage guide
├── LICENSE                     # MIT License
├── requirements.txt            # Optional Pillow dependency for --image mode
├── scripts/
│   ├── extract_palette.py      # Image palette extractor & WCAG AA contrast/blend CLI
│   └── verify_output.py        # Deterministic DESIGN.md & index.html validator
└── tests/
    ├── test_extract_palette.py # Unit tests for palette, contrast, blend, and safety guards
    └── test_verify_output.py   # Unit tests for token sync, layout, a11y, URL, and XSS checks
```

---

## License

Released under the [MIT License](./LICENSE).
