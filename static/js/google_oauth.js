/**
 * google_oauth.js - Populate hidden browser IANA timezone inputs on
 * "Continue with Google" POST forms prior to redirect to Google.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        const api = factory();
        root.GoogleOAuthHelper = api;
        if (typeof document !== 'undefined') {
            if (document.readyState === 'loading') {
                document.addEventListener('DOMContentLoaded', function () {
                    api.initGoogleOAuthForms(document, root);
                });
            } else {
                api.initGoogleOAuthForms(document, root);
            }
        }
    }
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    function loadAliases(doc) {
        if (!doc || typeof doc.getElementById !== 'function') return {};
        const el = doc.getElementById('timezone-aliases-data');
        if (!el || !el.textContent) return {};
        try {
            const parsed = JSON.parse(el.textContent);
            return parsed && typeof parsed === 'object' ? parsed : {};
        } catch (_) {
            return {};
        }
    }

    function normalizeTimezone(rawZone, aliases, intlCtor) {
        const aliasMap = aliases && typeof aliases === 'object' ? aliases : {};
        const aliasLower = Object.fromEntries(
            Object.entries(aliasMap).map(function (entry) {
                return [String(entry[0]).toLowerCase(), entry[1]];
            })
        );
        const cleaned = typeof rawZone === 'string' ? rawZone.trim() : '';
        if (!cleaned) return 'UTC';

        const mapped = aliasMap[cleaned] || aliasLower[cleaned.toLowerCase()] || cleaned;
        const DateTimeFormat = intlCtor || (typeof Intl !== 'undefined' ? Intl.DateTimeFormat : null);
        if (typeof DateTimeFormat !== 'function') return mapped || 'UTC';
        try {
            new DateTimeFormat('en-US', { timeZone: mapped });
            return mapped;
        } catch (_) {
            return 'UTC';
        }
    }

    function detectTimezone(doc, win) {
        const intlObj = win && win.Intl ? win.Intl : (typeof Intl !== 'undefined' ? Intl : null);
        const dtf = intlObj && typeof intlObj.DateTimeFormat === 'function' ? intlObj.DateTimeFormat : null;
        if (win && typeof win.detectBrowserTimezone === 'function') {
            try {
                const detected = win.detectBrowserTimezone([], loadAliases(doc));
                if (detected) return detected;
            } catch (_) {
                // Fall through to local detection
            }
        }
        let raw = '';
        try {
            if (dtf) {
                raw = dtf().resolvedOptions().timeZone || '';
            }
        } catch (_) {
            raw = '';
        }
        return normalizeTimezone(raw, loadAliases(doc), dtf);
    }

    function populateGoogleTimezoneInputs(doc, win) {
        if (!doc || typeof doc.querySelectorAll !== 'function') return '';
        const inputs = doc.querySelectorAll('[data-google-tz-input]');
        if (!inputs || inputs.length === 0) return '';
        const tz = detectTimezone(doc, win);
        inputs.forEach(function (input) {
            input.value = tz;
        });
        return tz;
    }

    function initGoogleOAuthForms(doc, win) {
        const documentRef = doc || (typeof document !== 'undefined' ? document : null);
        const windowRef = win || (typeof window !== 'undefined' ? window : null);
        if (!documentRef) return;

        populateGoogleTimezoneInputs(documentRef, windowRef);

        if (typeof documentRef.querySelectorAll === 'function') {
            documentRef.querySelectorAll('form[data-google-oauth-form]').forEach(function (form) {
                if (form.dataset && form.dataset.googleTzBound === '1') return;
                if (form.dataset) form.dataset.googleTzBound = '1';
                form.addEventListener('submit', function () {
                    const input = form.querySelector('[data-google-tz-input]');
                    if (input) {
                        input.value = detectTimezone(documentRef, windowRef);
                    }
                });
            });
        }
    }

    return {
        normalizeTimezone: normalizeTimezone,
        detectTimezone: detectTimezone,
        populateGoogleTimezoneInputs: populateGoogleTimezoneInputs,
        initGoogleOAuthForms: initGoogleOAuthForms,
    };
}));
