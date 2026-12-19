const test = require('node:test');
const assert = require('node:assert/strict');
const {
    normalizeTimezone,
    populateGoogleTimezoneInputs,
    initGoogleOAuthForms,
} = require('./google_oauth.js');

function makeDoc({ tzInput = null, aliasJson = '', form = null } = {}) {
    return {
        getElementById(id) {
            if (id === 'timezone-aliases-data' && aliasJson) {
                return { textContent: aliasJson };
            }
            return null;
        },
        querySelectorAll(selector) {
            if (selector === '[data-google-tz-input]') {
                return tzInput ? [tzInput] : [];
            }
            if (selector === 'form[data-google-oauth-form]') {
                return form ? [form] : [];
            }
            return [];
        },
    };
}

function makeFakeIntl(resolvedZone) {
    function FakeDateTimeFormat(_locale, options) {
        if (options && options.timeZone) {
            if (options.timeZone === 'Invalid/Zone') {
                throw new RangeError('Invalid time zone specified');
            }
            return {};
        }
        return {
            resolvedOptions() {
                return { timeZone: resolvedZone };
            },
        };
    }
    return FakeDateTimeFormat;
}

test('normalizeTimezone maps legacy aliases and falls back safely to UTC', () => {
    const dtf = makeFakeIntl('Asia/Saigon');
    const aliases = { 'Asia/Saigon': 'Asia/Ho_Chi_Minh' };

    assert.equal(normalizeTimezone('Asia/Saigon', aliases, dtf), 'Asia/Ho_Chi_Minh');
    assert.equal(normalizeTimezone('asia/saigon', aliases, dtf), 'Asia/Ho_Chi_Minh');
    assert.equal(normalizeTimezone('Invalid/Zone', aliases, dtf), 'UTC');
    assert.equal(normalizeTimezone('', aliases, dtf), 'UTC');
});

test('populateGoogleTimezoneInputs sets hidden input using browser Intl and aliases', () => {
    const tzInput = { value: '' };
    const doc = makeDoc({
        tzInput,
        aliasJson: JSON.stringify({ 'Asia/Saigon': 'Asia/Ho_Chi_Minh' }),
    });
    const win = { Intl: { DateTimeFormat: makeFakeIntl('Asia/Saigon') } };

    const detected = populateGoogleTimezoneInputs(doc, win);
    assert.equal(detected, 'Asia/Ho_Chi_Minh');
    assert.equal(tzInput.value, 'Asia/Ho_Chi_Minh');
});

test('initGoogleOAuthForms binds submit listener once and refreshes hidden timezone', () => {
    let currentZone = 'Europe/London';
    const tzInput = { value: '' };
    const listeners = [];
    const form = {
        dataset: {},
        querySelector(selector) {
            return selector === '[data-google-tz-input]' ? tzInput : null;
        },
        addEventListener(eventName, fn) {
            if (eventName === 'submit') listeners.push(fn);
        },
    };
    const doc = makeDoc({ tzInput, form });
    function FakeDateTimeFormat(_locale, options) {
        if (options && options.timeZone) return {};
        return { resolvedOptions: () => ({ timeZone: currentZone }) };
    }
    const win = {
        Intl: {
            DateTimeFormat: FakeDateTimeFormat,
        },
    };

    initGoogleOAuthForms(doc, win);
    initGoogleOAuthForms(doc, win);
    assert.equal(tzInput.value, 'Europe/London');
    assert.equal(listeners.length, 1);

    currentZone = 'Asia/Tokyo';
    listeners[0]();
    assert.equal(tzInput.value, 'Asia/Tokyo');
});
