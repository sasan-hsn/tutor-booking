const { test, describe, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert');

const mainModule = require('./main.js');

class MockClassList {
    constructor(el) {
        this.el = el;
        this.classes = new Set();
    }
    add(...names) {
        names.forEach(n => this.classes.add(n));
    }
    remove(...names) {
        names.forEach(n => this.classes.delete(n));
    }
    contains(name) {
        return this.classes.has(name);
    }
    toggle(name, force) {
        const shouldAdd = force !== undefined ? Boolean(force) : !this.classes.has(name);
        if (shouldAdd) {
            this.add(name);
        } else {
            this.remove(name);
        }
        return shouldAdd;
    }
}

class MockEl {
    constructor(tagName = 'DIV', id = '') {
        this.tagName = tagName.toUpperCase();
        this.id = id;
        this.dataset = {};
        this.disabled = false;
        this.checked = false;
        this.textContent = '';
        this.innerHTML = '';
        this.attributes = {};
        this.classList = new MockClassList(this);
        this.listeners = {};
    }
    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }
    addEventListener(type, fn) {
        if (!this.listeners[type]) this.listeners[type] = [];
        this.listeners[type].push(fn);
    }
    async dispatchEvent(event) {
        const handlers = this.listeners[event.type] || [];
        for (const fn of handlers) {
            await fn(event);
        }
    }
    closest() {
        return null;
    }
}

describe('Terms Acceptance Modal & Action Resumption', () => {
    let originalDocument;
    let originalWindow;
    let originalFetch;
    let originalBootstrap;
    let elements;
    let modalStates;
    let fetchCalls;
    let reloaded;

    beforeEach(() => {
        originalDocument = global.document;
        originalWindow = global.window;
        originalFetch = global.fetch;
        originalBootstrap = global.bootstrap;

        modalStates = {
            termsAcceptanceModal: { shown: 0, hidden: 0 },
            confirmBookingModal: { shown: 0, hidden: 0 },
        };
        fetchCalls = [];
        reloaded = false;

        elements = {
            termsAcceptanceModal: new MockEl('DIV', 'termsAcceptanceModal'),
            acceptTermsCheckbox: new MockEl('INPUT', 'acceptTermsCheckbox'),
            acceptTermsContinueBtn: new MockEl('BUTTON', 'acceptTermsContinueBtn'),
            termsAcceptanceErrorAlert: new MockEl('DIV', 'termsAcceptanceErrorAlert'),
            dayPicker: new MockEl('DIV', 'dayPicker'),
            confirmBookingModal: new MockEl('DIV', 'confirmBookingModal'),
            confirmBookingBtn: new MockEl('BUTTON', 'confirmBookingBtn'),
            modalVerificationAlert: new MockEl('DIV', 'modalVerificationAlert'),
            modalInsufficientBalanceAlert: new MockEl('DIV', 'modalInsufficientBalanceAlert'),
            modalInsufficientBalanceText: new MockEl('DIV', 'modalInsufficientBalanceText'),
            modalTopupLink: new MockEl('A', 'modalTopupLink'),
        };

        elements.termsAcceptanceModal.dataset.acceptUrl = '/accounts/terms/accept/';
        elements.termsAcceptanceModal.dataset.termsVersion = '2026.1';
        elements.acceptTermsContinueBtn.disabled = true;
        elements.termsAcceptanceErrorAlert.classList.add('d-none');
        elements.modalInsufficientBalanceAlert.classList.add('d-none');

        elements.dayPicker.dataset.bookSlotUrl = '/dashboard/student/book-slot/';
        elements.dayPicker.dataset.topupUrl = '/wallet/?topup=1';
        elements.dayPicker.dataset.termsRequired = 'true';
        elements.dayPicker.dataset.termsAccepted = 'false';

        elements.confirmBookingBtn.dataset.startAt = '2026-12-01T10:00:00+00:00';
        elements.confirmBookingBtn.dataset.lessonOption = 'regular_50';

        const docListeners = {};
        global.document = {
            cookie: 'csrftoken=test-csrf-123',
            getElementById: (id) => elements[id] || null,
            querySelectorAll: (selector) => {
                if (selector === '[data-terms-accepted]') {
                    return [elements.dayPicker];
                }
                return [];
            },
            addEventListener: (type, fn) => {
                if (!docListeners[type]) docListeners[type] = [];
                docListeners[type].push(fn);
            },
            dispatchEvent: async (event) => {
                const listeners = docListeners[event.type] || [];
                for (const fn of listeners) {
                    await fn(event);
                }
            },
        };

        class MockModal {
            constructor(el) {
                this.el = el;
            }
            show() {
                modalStates[this.el.id].shown += 1;
            }
            hide() {
                modalStates[this.el.id].hidden += 1;
            }
            static getOrCreateInstance(el) {
                return new MockModal(el);
            }
        }

        const sessionStore = {};
        global.bootstrap = { Modal: MockModal };
        global.window = {
            bootstrap: global.bootstrap,
            sessionStorage: {
                getItem: (k) => (Object.prototype.hasOwnProperty.call(sessionStore, k) ? sessionStore[k] : null),
                setItem: (k, v) => { sessionStore[k] = String(v); },
                removeItem: (k) => { delete sessionStore[k]; },
            },
            location: {
                reload: () => { reloaded = true; },
            },
        };
    });

    afterEach(() => {
        global.document = originalDocument;
        global.window = originalWindow;
        global.fetch = originalFetch;
        global.bootstrap = originalBootstrap;
    });

    test('checkbox controls disabled state of Accept & Continue button', async () => {
        assert.strictEqual(typeof mainModule.initTermsAcceptanceModal, 'function');
        mainModule.initTermsAcceptanceModal();

        assert.strictEqual(elements.acceptTermsContinueBtn.disabled, true);

        elements.acceptTermsCheckbox.checked = true;
        await elements.acceptTermsCheckbox.dispatchEvent({ type: 'change' });
        assert.strictEqual(elements.acceptTermsContinueBtn.disabled, false);

        elements.acceptTermsCheckbox.checked = false;
        await elements.acceptTermsCheckbox.dispatchEvent({ type: 'change' });
        assert.strictEqual(elements.acceptTermsContinueBtn.disabled, true);
    });

    test('booking confirmation gates on unaccepted terms, submits acceptance without reload, and resumes booking', async () => {
        global.fetch = async (url, options) => {
            fetchCalls.push({ url, options });
            if (url === '/accounts/terms/accept/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ accepted: true, version: '2026.1' }),
                };
            }
            if (url === '/dashboard/student/book-slot/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ success: true, booking_id: 42 }),
                };
            }
            throw new Error(`Unexpected URL: ${url}`);
        };

        mainModule.initTermsAcceptanceModal();
        mainModule.initBookingModal();

        // Click Confirm Booking while terms are not accepted
        await elements.confirmBookingBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(fetchCalls.length, 0);
        assert.strictEqual(modalStates.termsAcceptanceModal.shown, 1);
        assert.strictEqual(reloaded, false);

        // Check mandatory checkbox and click Accept & Continue
        elements.acceptTermsCheckbox.checked = true;
        await elements.acceptTermsCheckbox.dispatchEvent({ type: 'change' });
        await elements.acceptTermsContinueBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(fetchCalls.length, 2);
        assert.strictEqual(fetchCalls[0].url, '/accounts/terms/accept/');
        assert.strictEqual(fetchCalls[0].options.headers['X-CSRFToken'], 'test-csrf-123');
        assert.strictEqual(fetchCalls[1].url, '/dashboard/student/book-slot/');
        assert.strictEqual(elements.dayPicker.dataset.termsAccepted, 'true');
        assert.strictEqual(modalStates.termsAcceptanceModal.hidden, 1);
        assert.strictEqual(reloaded, true);
    });

    test('failed acceptance request displays inline error without closing modal or running callback', async () => {
        let resumed = false;
        global.fetch = async (url) => {
            fetchCalls.push({ url });
            return {
                ok: false,
                status: 400,
                json: async () => ({ error: 'You must accept the Terms of Service.' }),
            };
        };

        mainModule.initTermsAcceptanceModal();
        mainModule.openTermsAcceptanceModal(() => {
            resumed = true;
        });

        elements.acceptTermsCheckbox.checked = true;
        await elements.acceptTermsCheckbox.dispatchEvent({ type: 'change' });
        await elements.acceptTermsContinueBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(resumed, false);
        assert.strictEqual(modalStates.termsAcceptanceModal.hidden, 0);
        assert.strictEqual(elements.termsAcceptanceErrorAlert.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.termsAcceptanceErrorAlert.textContent,
            'You must accept the Terms of Service.'
        );
    });

    test('403 terms_not_accepted for current rendered version triggers terms modal and resumes booking on accept', async () => {
        elements.dayPicker.dataset.termsAccepted = 'true';
        let bookCalls = 0;

        global.fetch = async (url) => {
            fetchCalls.push({ url });
            if (url === '/dashboard/student/book-slot/') {
                bookCalls += 1;
                if (bookCalls === 1) {
                    return {
                        ok: false,
                        status: 403,
                        json: async () => ({ error: 'terms_not_accepted', terms_version: '2026.1' }),
                    };
                }
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ success: true, booking_id: 99 }),
                };
            }
            if (url === '/accounts/terms/accept/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ accepted: true, version: '2026.1' }),
                };
            }
            throw new Error(`Unexpected URL: ${url}`);
        };

        mainModule.initTermsAcceptanceModal();
        mainModule.initBookingModal();

        await elements.confirmBookingBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(bookCalls, 1);
        assert.strictEqual(elements.dayPicker.dataset.termsAccepted, 'false');
        assert.strictEqual(modalStates.termsAcceptanceModal.shown, 1);

        elements.acceptTermsCheckbox.checked = true;
        await elements.acceptTermsCheckbox.dispatchEvent({ type: 'change' });
        await elements.acceptTermsContinueBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(bookCalls, 2);
        assert.strictEqual(elements.dayPicker.dataset.termsAccepted, 'true');
        assert.strictEqual(reloaded, true);
    });

    test('403 terms_not_accepted with bumped version reloads page so student views fresh terms', async () => {
        elements.dayPicker.dataset.termsAccepted = 'true';

        global.fetch = async (url) => {
            fetchCalls.push({ url });
            return {
                ok: false,
                status: 403,
                json: async () => ({ error: 'terms_not_accepted', terms_version: '2026.2' }),
            };
        };

        mainModule.initTermsAcceptanceModal();
        mainModule.initBookingModal();

        await elements.confirmBookingBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(reloaded, true);
        assert.strictEqual(modalStates.termsAcceptanceModal.shown, 0);
    });

    test('402 insufficient balance displays inline alert with top-up modal link', async () => {
        elements.dayPicker.dataset.termsAccepted = 'true';

        global.fetch = async (url) => {
            fetchCalls.push({ url });
            return {
                ok: false,
                status: 402,
                json: async () => ({
                    error: 'Insufficient balance for booking hold',
                    code: 'insufficient_balance',
                    topup_url: '/wallet/?topup=1',
                }),
            };
        };

        mainModule.initBookingModal();

        await elements.confirmBookingBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.modalInsufficientBalanceAlert.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.modalInsufficientBalanceText.textContent,
            'Insufficient balance for booking hold. Add funds to your wallet to book this lesson.'
        );
        assert.strictEqual(elements.modalTopupLink.attributes.href, '/wallet/?topup=1');
        assert.strictEqual(elements.confirmBookingBtn.disabled, false);
        assert.strictEqual(modalStates.confirmBookingModal.shown, 1);
    });

    test('Terms accepted -> booking retry returns 402 -> #confirmBookingModal re-opens with #modalInsufficientBalanceAlert visible', async () => {
        elements.dayPicker.dataset.termsRequired = 'true';
        elements.dayPicker.dataset.termsAccepted = 'false';

        global.fetch = async (url) => {
            fetchCalls.push({ url });
            if (url === '/accounts/terms/accept/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ accepted: true, version: '2026.1' }),
                };
            }
            if (url === '/dashboard/student/book-slot/') {
                return {
                    ok: false,
                    status: 402,
                    json: async () => ({
                        error: 'Insufficient balance for booking hold',
                        code: 'insufficient_balance',
                        topup_url: '/wallet/?topup=1',
                    }),
                };
            }
            throw new Error(`Unexpected URL: ${url}`);
        };

        mainModule.initTermsAcceptanceModal();
        mainModule.initBookingModal();

        await elements.confirmBookingBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(modalStates.confirmBookingModal.hidden, 1);
        assert.strictEqual(modalStates.termsAcceptanceModal.shown, 1);

        elements.acceptTermsCheckbox.checked = true;
        await elements.acceptTermsCheckbox.dispatchEvent({ type: 'change' });
        await elements.acceptTermsContinueBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(modalStates.termsAcceptanceModal.hidden, 1);
        assert.strictEqual(modalStates.confirmBookingModal.shown, 1);
        assert.strictEqual(elements.modalInsufficientBalanceAlert.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.modalInsufficientBalanceText.textContent,
            'Insufficient balance for booking hold. Add funds to your wallet to book this lesson.'
        );
        assert.strictEqual(elements.modalTopupLink.attributes.href, '/wallet/?topup=1');
        assert.strictEqual(elements.confirmBookingBtn.disabled, false);
    });

    test('Source-aware gate: insufficient wallet replaces Next with Add Funds to Book and builds return URL', () => {
        elements.bookingPaymentSourcesData = new MockEl('SCRIPT', 'bookingPaymentSourcesData');
        elements.bookingPaymentSourcesData.textContent = JSON.stringify({
            packages_by_duration: { '25': [], '50': [] },
            payments_enabled: true,
            wallet_available_balance: '5.00',
            price_trial: '10.00',
            price_25: '22.00',
            price_50: '40.00',
            wallet_covers_trial: false,
            wallet_covers_25: false,
            wallet_covers_50: false,
        });
        elements.modalAddFundsBtn = new MockEl('A', 'modalAddFundsBtn');
        elements.modalAddFundsBtn.classList.add('d-none');
        elements.modalLessonPrice = new MockEl('TD', 'modalLessonPrice');
        elements.modalFundingSourceRow = new MockEl('TR', 'modalFundingSourceRow');
        elements.modalFundingSource = new MockEl('DIV', 'modalFundingSource');
        elements.modalFundingSourceHorizon = new MockEl('DIV', 'modalFundingSourceHorizon');
        elements.dayPicker.dataset.currentWeekStart = '2026-12-15';
        elements.dayPicker.dataset.studentBookingUrl = '/dashboard/student/booking/';

        mainModule.updateModalFundingDisplay('$40.00', 'regular_50', 50);

        assert.strictEqual(elements.modalInsufficientBalanceAlert.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.modalInsufficientBalanceText.textContent,
            'You need $40.00 to book this lesson (your available balance is $5.00).'
        );
        assert.strictEqual(elements.confirmBookingBtn.classList.contains('d-none'), true);
        assert.strictEqual(elements.confirmBookingBtn.disabled, true);
        assert.strictEqual(elements.modalAddFundsBtn.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.modalAddFundsBtn.attributes.href,
            '/wallet/?topup=1&next=%2Fdashboard%2Fstudent%2Fbooking%2F&lesson_option=regular_50&week_start=2026-12-15'
        );
    });

    test('Source-aware gate: $0.00 wallet student with eligible package credit defaults to package and can book', () => {
        elements.bookingPaymentSourcesData = new MockEl('SCRIPT', 'bookingPaymentSourcesData');
        elements.bookingPaymentSourcesData.textContent = JSON.stringify({
            packages_by_duration: {
                '25': [],
                '50': [
                    {
                        id: 42,
                        title: '5-Pack 50m',
                        duration_minutes: 50,
                        available_credits: 4,
                        total_credits: 5,
                        deadline_label: 'Expires Jan 10',
                        horizon_label: 'Book lessons up to Jan 17, 2027',
                        option_label: '5-Pack 50m (4 credits left · Expires Jan 10)',
                    },
                ],
            },
            payments_enabled: true,
            wallet_available_balance: '0.00',
            price_trial: '10.00',
            price_25: '22.00',
            price_50: '40.00',
            wallet_covers_trial: false,
            wallet_covers_25: false,
            wallet_covers_50: false,
        });
        elements.modalAddFundsBtn = new MockEl('A', 'modalAddFundsBtn');
        elements.modalAddFundsBtn.classList.add('d-none');
        elements.modalLessonPrice = new MockEl('TD', 'modalLessonPrice');
        elements.modalFundingSourceRow = new MockEl('TR', 'modalFundingSourceRow');
        elements.modalFundingSource = new MockEl('DIV', 'modalFundingSource');
        elements.modalFundingSourceHorizon = new MockEl('DIV', 'modalFundingSourceHorizon');

        mainModule.updateModalFundingDisplay('$40.00', 'regular_50', 50);

        assert.strictEqual(elements.modalInsufficientBalanceAlert.classList.contains('d-none'), true);
        assert.strictEqual(elements.confirmBookingBtn.classList.contains('d-none'), false);
        assert.strictEqual(elements.confirmBookingBtn.disabled, false);
        assert.strictEqual(elements.modalAddFundsBtn.classList.contains('d-none'), true);
        assert.strictEqual(elements.modalLessonPrice.textContent, '1 Package Credit');
        assert.strictEqual(elements.confirmBookingBtn.dataset.studentPackageId, '42');
    });

    test('Return-to-Booking: initBookingModal clears sessionStorage on load, saves context on Add Funds click, and updates modal on tutor:wallet:updated', async () => {
        global.window.sessionStorage.setItem('tutor:returnToBooking', JSON.stringify({
            next: '/dashboard/student/booking/',
            lesson_option: 'regular_50',
            week_start: '2026-12-15',
            required_amount: '40.00',
        }));

        elements.bookingPaymentSourcesData = new MockEl('SCRIPT', 'bookingPaymentSourcesData');
        elements.bookingPaymentSourcesData.textContent = JSON.stringify({
            packages_by_duration: { '25': [], '50': [] },
            payments_enabled: true,
            wallet_available_balance: '5.00',
            price_trial: '10.00',
            price_25: '22.00',
            price_50: '40.00',
            wallet_covers_trial: false,
            wallet_covers_25: false,
            wallet_covers_50: false,
        });
        elements.modalAddFundsBtn = new MockEl('A', 'modalAddFundsBtn');
        elements.modalLessonPrice = new MockEl('TD', 'modalLessonPrice');
        elements.dayPicker.dataset.currentWeekStart = '2026-12-15';
        elements.dayPicker.dataset.studentBookingUrl = '/dashboard/student/booking/';
        elements.dayPicker.dataset.selectedLessonOption = 'regular_50';

        mainModule.initBookingModal();

        // Consumed/cleared on booking page load
        assert.strictEqual(global.window.sessionStorage.getItem('tutor:returnToBooking'), null);

        // Insufficient balance -> Add Funds visible
        mainModule.updateModalFundingDisplay('$40.00', 'regular_50', 50);
        assert.strictEqual(elements.modalAddFundsBtn.classList.contains('d-none'), false);

        // Clicking Add Funds saves return context + required_amount to sessionStorage
        await elements.modalAddFundsBtn.dispatchEvent({ type: 'click' });
        const saved = JSON.parse(global.window.sessionStorage.getItem('tutor:returnToBooking'));
        assert.strictEqual(saved.next, '/dashboard/student/booking/');
        assert.strictEqual(saved.lesson_option, 'regular_50');
        assert.strictEqual(saved.week_start, '2026-12-15');
        assert.strictEqual(saved.required_amount, '40.00');

        // Live wallet_balance_updated event updates sourcesData & unlocks Confirm Booking button
        await global.document.dispatchEvent({
            type: 'tutor:wallet:updated',
            detail: { available_balance: '45.00' },
        });
        assert.strictEqual(elements.modalInsufficientBalanceAlert.classList.contains('d-none'), true);
        assert.strictEqual(elements.confirmBookingBtn.classList.contains('d-none'), false);
        assert.strictEqual(elements.confirmBookingBtn.disabled, false);
        assert.strictEqual(elements.modalAddFundsBtn.classList.contains('d-none'), true);
    });
});
