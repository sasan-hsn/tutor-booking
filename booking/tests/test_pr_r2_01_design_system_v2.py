import re
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse

from accounts.tests.base import RoleTestCase


def _read_style_css() -> str:
    return (Path(settings.BASE_DIR) / "static" / "css" / "style.css").read_text(
        encoding="utf-8"
    )


def _extract_css_block(css: str, selector: str) -> str:
    pattern = re.escape(selector) + r"\s*\{([^}]*)\}"
    match = re.search(pattern, css, re.DOTALL)
    assert match is not None, f"Expected CSS block for {selector!r}"
    return match.group(1)


def _parse_css_vars(block: str) -> dict[str, str]:
    return {
        m.group(1): m.group(2).strip()
        for m in re.finditer(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", block)
    }


def _relative_luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i : i + 2], 16) / 255.0 for i in (1, 3, 5))

    def _linearize(channel: float) -> float:
        return (
            channel / 12.92
            if channel <= 0.03928
            else ((channel + 0.055) / 1.055) ** 2.4
        )

    return 0.2126 * _linearize(r) + 0.7152 * _linearize(g) + 0.0722 * _linearize(b)


def _contrast_ratio(hex_a: str, hex_b: str) -> float:
    lum_a = _relative_luminance(hex_a)
    lum_b = _relative_luminance(hex_b)
    lighter, darker = max(lum_a, lum_b), min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


class DesignSystemV2TokensAndThemesTests(RoleTestCase):
    """PR-R2-01 (#392): Semantic tokens, theme presets, Warm Stone neutrals, WCAG contrast."""

    def test_root_declares_semantic_status_and_alias_tokens(self):
        css = _read_style_css()
        root_vars = _parse_css_vars(_extract_css_block(css, ":root"))
        sage_vars = _parse_css_vars(
            _extract_css_block(css, ':root,\n[data-theme="sage"]')
        )
        combined_root = {**root_vars, **sage_vars}

        required_tokens = (
            "--brand-primary",
            "--brand-primary-rgb",
            "--brand-primary-hover",
            "--brand-primary-active",
            "--brand-primary-soft",
            "--brand-primary-border",
            "--brand-accent",
            "--brand-accent-rgb",
            "--brand-accent-hover",
            "--brand-accent-soft",
            "--bg-canvas",
            "--bg-surface",
            "--bg-subtle",
            "--border-default",
            "--text-main",
            "--text-muted",
            "--status-success",
            "--status-warning",
            "--status-danger",
            "--status-info",
            "--status-live",
        )
        for token in required_tokens:
            self.assertIn(token, combined_root, f"Missing :root token {token}")

        self.assertEqual(combined_root["--brand-accent"].upper(), "#BF5631")
        self.assertEqual(combined_root["--brand-accent-hover"].upper(), "#A94827")
        self.assertEqual(combined_root["--bg-canvas"].upper(), "#FDFBF7")
        self.assertEqual(combined_root["--bg-surface"].upper(), "#FFFFFF")
        self.assertEqual(combined_root["--bg-subtle"].upper(), "#F6F3EC")
        self.assertEqual(combined_root["--border-default"].upper(), "#E6DFD3")

        # Theme-inherited aliases must be re-bound on [data-theme] as well as :root
        self.assertRegex(css, r":root\s*,\s*\[data-theme\]\s*\{")
        alias_vars = _parse_css_vars(_extract_css_block(css, ":root,\n[data-theme]"))
        self.assertEqual(alias_vars.get("--primary-blue"), "var(--brand-primary)")
        self.assertEqual(alias_vars.get("--sage-primary"), "var(--brand-primary)")
        self.assertEqual(alias_vars.get("--bg-main"), "var(--bg-canvas)")
        self.assertEqual(alias_vars.get("--bg-card"), "var(--bg-surface)")
        self.assertEqual(alias_vars.get("--border-soft"), "var(--border-default)")
        self.assertEqual(alias_vars.get("--bs-primary"), "var(--brand-primary)")
        self.assertEqual(alias_vars.get("--bs-primary-rgb"), "var(--brand-primary-rgb)")

        # Status tokens are wired into live status rules
        for status_var in (
            "var(--status-success)",
            "var(--status-warning)",
            "var(--status-danger)",
            "var(--status-info-text)",
            "var(--status-live)",
        ):
            self.assertIn(status_var, css)

    def test_theme_presets_and_wcag_aa_contrast(self):
        css = _read_style_css()
        theme_selectors = {
            "sage": ':root,\n[data-theme="sage"]',
            "ocean": '[data-theme="ocean"]',
            "plum": '[data-theme="plum"]',
            "charcoal": '[data-theme="charcoal"]',
        }
        for slug, selector in theme_selectors.items():
            theme_vars = _parse_css_vars(_extract_css_block(css, selector))
            for key in (
                "--brand-primary",
                "--brand-primary-rgb",
                "--brand-primary-hover",
                "--brand-primary-soft",
                "--brand-primary-border",
                "--brand-accent",
                "--brand-accent-hover",
                "--bg-canvas",
                "--bg-surface",
                "--bg-subtle",
                "--border-default",
                "--text-main",
                "--text-muted",
            ):
                self.assertIn(key, theme_vars, f"Theme {slug} missing token {key}")

            self.assertGreaterEqual(
                _contrast_ratio(theme_vars["--brand-primary"], "#FFFFFF"),
                4.5,
                f"Theme {slug} --brand-primary fails WCAG AA vs #FFFFFF",
            )
            self.assertGreaterEqual(
                _contrast_ratio(theme_vars["--brand-accent"], "#FFFFFF"),
                4.5,
                f"Theme {slug} --brand-accent fails WCAG AA vs #FFFFFF",
            )
            self.assertGreaterEqual(
                _contrast_ratio(theme_vars["--text-main"], theme_vars["--bg-canvas"]),
                4.5,
                f"Theme {slug} --text-main fails WCAG AA vs --bg-canvas",
            )
            self.assertGreaterEqual(
                _contrast_ratio(theme_vars["--text-muted"], theme_vars["--bg-canvas"]),
                4.5,
                f"Theme {slug} --text-muted fails WCAG AA vs --bg-canvas",
            )

    def test_no_hardcoded_sage_rgba_or_cool_slate_neutrals(self):
        css = _read_style_css()
        css_upper = css.upper()
        self.assertNotIn("rgba(79, 122, 98", css)
        self.assertNotIn("rgba(248, 250, 252", css)
        for slate_hex in (
            "#F8FAFC",
            "#FAFBFC",
            "#E5E7EB",
            "#F3F4F6",
            "#F1F5F9",
            "#94A3B8",
            "#CBD5E1",
            "#64748B",
            "#475569",
            "#1E293B",
            "#0F172A",
        ):
            self.assertNotIn(
                slate_hex,
                css_upper,
                f"Found unmigrated cool slate color {slate_hex} in style.css",
            )

        btn_accent_block = _extract_css_block(css, ".btn-accent")
        self.assertIn("var(--brand-accent)", btn_accent_block)

    def test_base_templates_render_default_sage_data_theme(self):
        for client, url_name in (
            (self.client, "portfolio:landing_page"),
            (self.client, "accounts:login"),
            (self.student_client, "booking:student_dashboard"),
            (self.teacher_client, "booking:teacher_dashboard"),
        ):
            resp = client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, '<body data-theme="sage">')

    def test_base_template_accepts_body_theme_slug_override(self):
        for slug in ("sage", "ocean", "plum", "charcoal"):
            rendered = render_to_string("base.html", {"body_theme": slug})
            self.assertIn(f'<body data-theme="{slug}">', rendered)


class GlobalTypographyAndTabularNumsTests(RoleTestCase):
    """PR-R2-01 (#392): Global tabular-nums selectors and standardized h1/h2 scale."""

    def _assert_page_titles(self, client, pages: tuple[tuple[str, str], ...]) -> None:
        for url_name, title_text in pages:
            page = client.get(reverse(url_name))
            self.assertEqual(page.status_code, 200)
            html = page.content.decode("utf-8")
            self.assertRegex(
                html,
                rf'<h1[^>]*class="[^"]*\bpage-title\b[^"]*"[^>]*>\s*{re.escape(title_text)}\s*</h1>',
                f"Expected <h1 class='page-title'>{title_text}</h1> on {url_name}",
            )

    def test_style_css_applies_tabular_nums_across_numeric_components(self):
        css = _read_style_css()
        tnum_match = re.search(
            r"([^{}]*?)\{[^}]*font-variant-numeric:\s*tabular-nums;\s*font-feature-settings:\s*\"tnum\"\s*1;[^}]*\}",
            css,
            re.DOTALL,
        )
        self.assertIsNotNone(
            tnum_match,
            "Expected consolidated tabular-nums rule with tnum feature-setting",
        )
        selectors = tnum_match.group(1)
        for required_selector in (
            ".lesson-card-time",
            ".lesson-card-day",
            ".badge-duration",
            ".calendar-day-number",
            ".calendar-booking-time",
            ".calendar-more-link",
            ".fc-event-time",
            ".fc-daygrid-day-number",
            ".lesson-option-price",
            ".badge-package-credit",
            ".slot-pill",
            ".day-column-date",
            ".mobile-day-date",
            ".week-range-label",
            ".finance-summary-value",
            ".student-picker-count",
            ".student-roster-table td",
        ):
            self.assertIn(
                required_selector,
                selectors,
                f"Expected {required_selector} in global tabular-nums rule",
            )

        self.assertIn(".dashboard-content .page-title", css)
        self.assertIn(".dashboard-content .section-heading", css)

    def test_student_dashboard_pages_standardize_h1_and_section_h2_scale(self):
        resp = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '<h1 class="visually-hidden">Student Dashboard</h1>')
        self.assertContains(
            resp, '<h2 class="section-heading mb-0">Upcoming Lessons</h2>'
        )

        self._assert_page_titles(
            self.student_client,
            (
                ("booking:student_booking", "Book a Lesson"),
                ("booking:student_calendar", "Calendar"),
                ("packages:student_packages", "My Packages"),
                ("wallet:student_wallet", "My Wallet"),
                ("accounts:profile_settings", "Account Settings"),
            ),
        )

    def test_teacher_dashboard_pages_standardize_h1_and_section_h2_scale(self):
        resp = self.teacher_client.get(reverse("booking:teacher_dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '<h1 class="visually-hidden">Teacher Dashboard</h1>')
        self.assertContains(
            resp, '<h2 class="section-heading mb-0">Upcoming Lessons</h2>'
        )

        self._assert_page_titles(
            self.teacher_client,
            (
                ("booking:student_management", "Student Management"),
                ("booking:teacher_calendar", "Calendar"),
                ("packages:teacher_packages", "Packages"),
                ("payments:teacher_finance", "Finance"),
                ("portfolio:teacher_analytics", "Analytics"),
                ("portfolio:teacher_settings_account", "Teacher Settings"),
                ("portfolio:teacher_settings_portfolio", "Teacher Settings"),
                ("portfolio:teacher_settings_booking", "Teacher Settings"),
            ),
        )


class DashboardTopbarAndMobileOverflowTests(RoleTestCase):
    """PR-R2-01 (#392): Compact topbar/content padding and zero mobile overflow."""

    def test_style_css_defines_compact_topbar_and_mobile_wallet_rules(self):
        css = _read_style_css()
        topbar_body = _extract_css_block(css, ".dashboard-topbar")
        self.assertIn("padding: 0.5rem 1.25rem", topbar_body)

        self.assertRegex(
            css,
            r"@media\s*\(max-width:\s*767\.98px\)\s*\{[^}]*\.dashboard-topbar\s*\{[^}]*padding:\s*0\.45rem\s+0\.75rem",
        )
        self.assertRegex(
            css,
            r"\.dashboard-content\s*\{[^}]*padding:\s*1rem;",
        )
        self.assertRegex(
            css,
            r"@media\s*\(min-width:\s*768px\)\s*\{[^}]*\.dashboard-content\s*\{[^}]*padding:\s*1\.25rem\s+1\.5rem",
        )
        self.assertRegex(
            css,
            r"@media\s*\(max-width:\s*419\.98px\)\s*\{[^}]*#navbarWalletTopupBtn[^{]*\{[^}]*display:\s*none\s*!important",
        )
        self.assertRegex(
            css,
            r"@media\s*\(max-width:\s*575\.98px\)\s*\{[^}]*\.navbar-wallet-badge\s*\{",
        )

    def test_dashboard_topbar_uses_responsive_action_group_and_wallet_group(self):
        resp = self.student_client.get(reverse("booking:student_dashboard"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")

        self.assertIn("dashboard-topbar-actions", html)
        self.assertIn("gap-1 gap-sm-2 gap-md-3", html)
        self.assertIn("navbar-wallet-group", html)
        self.assertIn('id="navbarWalletTopupBtn"', html)


class GlobalFormButtonAndPublicLayoutTests(RoleTestCase):
    """PR-R2-01 (#392): select.form-select, btn-group, sage-pill-tabs, testimonials, offcanvas, terms modal."""

    def test_style_css_fixes_form_select_btn_group_and_mobile_pill_tabs(self):
        css = _read_style_css()
        select_body = _extract_css_block(css, "select.form-select")
        self.assertIn("-webkit-appearance: none", select_body)
        self.assertIn("appearance: none", select_body)
        self.assertIn("min-height: 38px", select_body)
        self.assertIn("select.form-select::picker-icon", css)

        self.assertIn(".btn-group > .btn-outline-primary", css)
        self.assertIn(".btn-group-vertical > .btn-outline-primary", css)
        self.assertIn(".btn-outline-primary:not(.btn-sm)", css)

        self.assertRegex(
            css,
            r"@media\s*\(max-width:\s*575\.98px\)\s*\{[\s\S]*?\.sage-pill-tabs\s+\.nav-item[\s\S]*?\{[^}]*flex:\s*1",
        )
        self.assertRegex(
            css,
            r"@media\s*\(max-width:\s*575\.98px\)\s*\{[\s\S]*?\.sage-pill-tabs\s+\.nav-link[\s\S]*?\{[^}]*justify-content:\s*center",
        )

    def test_style_css_fixes_testimonials_arrows_signup_button_and_terms_disabled_contrast(
        self,
    ):
        css = _read_style_css()
        self.assertIn(".testimonials-cards-wrapper", css)
        self.assertIn("padding-inline: 3rem", css)

        offcanvas_signup = _extract_css_block(css, "#landingNavOffcanvas .btn-signup")
        self.assertIn("background-color: var(--brand-primary)", offcanvas_signup)

        disabled_body = _extract_css_block(css, "#acceptTermsContinueBtn:disabled")
        self.assertIn("background-color: var(--bg-subtle)", disabled_body)
        self.assertIn("color: var(--text-muted)", disabled_body)
        self.assertGreaterEqual(_contrast_ratio("#5C6E61", "#F6F3EC"), 4.5)

    def test_landing_offcanvas_testimonials_and_terms_modal_markup(self):
        resp = self.client.get(reverse("portfolio:landing_page"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('id="landingNavOffcanvas"', html)
        self.assertIn('class="d-flex flex-column gap-2"', html)

        wallet_resp = self.student_client.get(reverse("wallet:student_wallet"))
        self.assertEqual(wallet_resp.status_code, 200)
        wallet_html = wallet_resp.content.decode("utf-8")
        self.assertIn('class="form-check terms-accept-check"', wallet_html)
        self.assertIn('id="acceptTermsContinueBtn" disabled', wallet_html)
