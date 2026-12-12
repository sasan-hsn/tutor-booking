# PR-R2-02: Unshipped PR-05 Checkout/Top-Up Polish, Settings Auto-Scroll & Deactivation UX

**Spec:** [ui-ux-audit-round-2.md](../../specs/ui-ux-audit-round-2.md#2-unshipped-pr-05-polish-settings-auto-scroll--deactivation-ux-pr-r2-02)  
**Blocked by:** `PR-R2-01`

## What to Build
1. **Fix Settings Auto-Scroll Bug (`accounts/forms.py`):**
   - Strip `"autofocus"` from `old_password` (and any fields) in `StyledPasswordChangeForm.__init__` so opening `/accounts/settings/` or `/teacher/settings/account/` keeps scroll position at `y = 0` on both Desktop and Mobile.
2. **Student-Friendly Deactivation Blockers (`accounts/services.py`, `templates/accounts/profile_settings.html`):**
   - Replace raw technical blocker strings (`"Cannot deactivate user: wallet #4 has an available balance..."` + duplicate `"non-zero settled balance..."`) in Student Settings UI with a single clear, plain-English bullet per category (e.g., *"Your wallet still has $125.00 available. Please request a refund or use your balance before deactivating."*) plus a direct link to `wallet:student_wallet`. Keep backend validation intact.
3. **Complete Unshipped PR-05 Top-Up & Checkout Polish (`templates/wallet/partials/_topup_modal.html`, `templates/packages/partials/_checkout_modal.html`, `static/js/package_checkout.js`, `static/js/student_wallet.js`):**
   - `_topup_modal.html`: Replace `"More payment methods & lesson packages coming soon"` with `"Don't use USDT? Message your teacher to add balance directly."` linking to `chat:inbox`; add concise `1. Confirm network`, `2. Send exact amount`, `3. Verify transfer` step labels; rename amount copy button to `Copy amount`.
   - `_checkout_modal.html` & `package_checkout.js`: Rename modal heading to **`Ready to Book`** when `wallet_covers_full` is true for Single-Lesson checkout; make `$20.00` tip copy conditional (`single` vs. `package`); add partial-checkout balance reassurance (*"Your available wallet balance ($X.XX) will be applied automatically once the transfer confirms."*).
   - Clean up `Package Activated!` success state by hiding the redundant modal header title and bottom `Close` button while keeping `Book a Lesson` and `My Packages`.

## Exact Files
- `accounts/forms.py`
- `accounts/services.py`
- `accounts/tests/` (add Settings `autofocus` & blocker UX tests)
- `portfolio/tests/` (add Teacher Settings `autofocus` regression test)
- `templates/accounts/profile_settings.html`
- `templates/wallet/partials/_topup_modal.html`
- `templates/packages/partials/_checkout_modal.html`
- `static/js/package_checkout.js`
- `static/js/package_checkout.test.js`
- `static/js/student_wallet.js`

## Acceptance Criteria
- [ ] Opening `/accounts/settings/` or `/teacher/settings/account/` renders `#id_old_password` without `autofocus` and loads at `window.scrollY === 0` on Desktop and Mobile.
- [ ] Student Settings Danger Zone displays clean, non-technical deactivation blockers with no duplicate wallet balance text or internal IDs (`wallet #...`).
- [ ] `_topup_modal.html` no longer shows `"coming soon"`, displays `1-2-3` step cues, links to `chat:inbox`, and labels the amount copy button `Copy amount`.
- [ ] `_checkout_modal.html` displays `Ready to Book` for wallet-covered single lessons, single-lesson-specific `$20.00` tip text, partial balance application note, and clean `Package Activated!` footer without duplicate title/Close.

## Test Impact
- Django: `python manage.py test --settings=tutor_booking.settings_test --noinput`
- JS: `node --test static/js/*.test.js`
