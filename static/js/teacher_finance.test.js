const { test, describe, beforeEach } = require('node:test');
const assert = require('node:assert');

const {
    generateIdempotencyToken,
    prefillManualTopupForm,
    resetManualTopupForm,
    formatDisputeCountdown,
    formatAddressCountdown,
    initTeacherFinance,
} = require('./teacher_finance.js');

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
        const shouldAdd = typeof force === 'boolean' ? force : !this.classes.has(name);
        if (shouldAdd) {
            this.classes.add(name);
        } else {
            this.classes.delete(name);
        }
        return shouldAdd;
    }
}

class MockEl {
    constructor(tag = 'DIV', id = '') {
        this.tagName = tag.toUpperCase();
        this.id = id;
        this.value = '';
        this.innerHTML = '';
        this.textContent = '';
        this.disabled = false;
        this.dataset = {};
        this.classList = new MockClassList(this);
        this.listeners = {};
        this.children = [];
    }
    addEventListener(type, fn) {
        if (!this.listeners[type]) this.listeners[type] = [];
        this.listeners[type].push(fn);
    }
    dispatchEvent(event) {
        const handlers = this.listeners[event.type] || [];
        for (const h of handlers) {
            h(event);
        }
    }
    appendChild(child) {
        this.children.push(child);
        return child;
    }
    remove() {}
    setAttribute() {}
    closest() {
        return null;
    }
    querySelector() {
        return null;
    }
}

describe('Teacher Finance JS Controller', () => {
    let elements;
    let mockDoc;
    let modalShown;
    let modalHidden;

    beforeEach(() => {
        modalShown = false;
        modalHidden = false;

        elements = {
            openManualTopupBtn: new MockEl('BUTTON', 'openManualTopupBtn'),
            manualTopupModal: new MockEl('DIV', 'manualTopupModal'),
            manualTopupForm: new MockEl('FORM', 'manualTopupForm'),
            manualTopupStudent: new MockEl('SELECT', 'manualTopupStudent'),
            manualTopupAmount: new MockEl('INPUT', 'manualTopupAmount'),
            manualTopupTargetOffer: new MockEl('SELECT', 'manualTopupTargetOffer'),
            manualTopupOfferHint: new MockEl('DIV', 'manualTopupOfferHint'),
            manualTopupOfferData: { textContent: JSON.stringify({ '12': { title: '5-Lesson Pack', total_price: '95.00', currency: 'USD' } }) },
            manualTopupReference: new MockEl('INPUT', 'manualTopupReference'),
            manualTopupNotes: new MockEl('TEXTAREA', 'manualTopupNotes'),
            manualTopupIdempotencyKey: new MockEl('INPUT', 'manualTopupIdempotencyKey'),
            manualTopupErrorAlert: new MockEl('DIV', 'manualTopupErrorAlert'),
            manualTopupSubmitBtn: new MockEl('BUTTON', 'manualTopupSubmitBtn'),
            financeOverviewContainer: new MockEl('SECTION', 'financeOverviewContainer'),
            financeClaimsContainer: new MockEl('DIV', 'financeClaimsContainer'),
            financeLedgerContainer: new MockEl('DIV', 'financeLedgerContainer'),
            notificationToastContainer: new MockEl('DIV', 'notificationToastContainer'),
        };
        elements.manualTopupForm.action = '/dashboard/finance/manual-topup/';
        elements.manualTopupErrorAlert.classList.add('d-none');

        mockDoc = {
            cookie: 'csrftoken=test-csrf-token',
            listeners: {},
            getElementById: (id) => elements[id] || null,
            createElement: (tag) => new MockEl(tag),
            addEventListener: function (type, fn) {
                if (!this.listeners[type]) this.listeners[type] = [];
                this.listeners[type].push(fn);
            },
            dispatchEvent: function (event) {
                const handlers = this.listeners[event.type] || [];
                for (const h of handlers) {
                    h(event);
                }
            },
        };

        global.window = {
            bootstrap: {
                Modal: {
                    getOrCreateInstance: () => ({
                        show: () => { modalShown = true; },
                        hide: () => { modalHidden = true; },
                    }),
                },
                Toast: function () {
                    return { show: () => {} };
                },
            },
        };
    });

    test('generateIdempotencyToken returns valid UUID v4 format', () => {
        const token1 = generateIdempotencyToken();
        const token2 = generateIdempotencyToken();
        assert.match(
            token1,
            /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
        );
        assert.notStrictEqual(token1, token2);
    });

    test('clicking Credit Deposit claim button pre-fills student ID, amount, reference, notes, and UUID', () => {
        initTeacherFinance(mockDoc);

        const claimBtn = new MockEl('BUTTON');
        claimBtn.dataset = {
            studentId: '17',
            amount: '45.00',
            reference: '0xclaimedtxhash999',
            notes: 'Top-up claim for Order #42',
        };

        elements.financeClaimsContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-credit-deposit' ? claimBtn : null),
            },
        });

        assert.strictEqual(elements.manualTopupStudent.value, '17');
        assert.strictEqual(elements.manualTopupAmount.value, '45.00');
        assert.strictEqual(elements.manualTopupReference.value, '0xclaimedtxhash999');
        assert.strictEqual(elements.manualTopupNotes.value, 'Top-up claim for Order #42');
        assert.ok(elements.manualTopupIdempotencyKey.value.length >= 32);
        assert.strictEqual(modalShown, true);
    });

    test('resetManualTopupForm clears fields and sets a fresh UUID', () => {
        elements.manualTopupStudent.value = '17';
        elements.manualTopupAmount.value = '45.00';
        elements.manualTopupReference.value = 'OLD_REF';
        elements.manualTopupNotes.value = 'Old note';
        elements.manualTopupErrorAlert.classList.remove('d-none');

        resetManualTopupForm(elements);

        assert.strictEqual(elements.manualTopupStudent.value, '');
        assert.strictEqual(elements.manualTopupAmount.value, '');
        assert.strictEqual(elements.manualTopupReference.value, '');
        assert.strictEqual(elements.manualTopupNotes.value, '');
        assert.ok(elements.manualTopupIdempotencyKey.value.length >= 32);
        assert.strictEqual(elements.manualTopupErrorAlert.classList.contains('d-none'), true);
    });

    test('submitting form updates overview, claims, and ledger without reload and shows toast', async () => {
        let fetchedUrl = null;
        let fetchedOptions = null;

        global.FormData = function (form) {
            return { _form: form };
        };
        global.fetch = async (url, options) => {
            fetchedUrl = url;
            fetchedOptions = options;
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    message: 'Credited $45.00 USD to Alice.',
                    overview_html: '<div id="updatedOverview">$45.00</div>',
                    claims_html: '<div id="updatedClaims">Empty</div>',
                    ledger_html: '<div id="updatedLedger">CREDIT $45.00</div>',
                }),
            };
        };

        initTeacherFinance(mockDoc);
        prefillManualTopupForm(
            {
                orderId: '42',
                studentId: '17',
                amount: '45.00',
                reference: '0xabc',
                notes: 'Claim #42',
            },
            elements
        );

        let prevented = false;
        const submitHandler = elements.manualTopupForm.listeners.submit[0];
        await submitHandler({
            preventDefault: () => { prevented = true; },
        });

        assert.strictEqual(prevented, true);
        assert.strictEqual(fetchedUrl, '/dashboard/finance/manual-topup/');
        assert.strictEqual(fetchedOptions.method, 'POST');
        assert.strictEqual(fetchedOptions.headers['X-CSRFToken'], 'test-csrf-token');
        assert.strictEqual(
            elements.financeOverviewContainer.innerHTML,
            '<div id="updatedOverview">$45.00</div>'
        );
        assert.strictEqual(
            elements.financeClaimsContainer.innerHTML,
            '<div id="updatedClaims">Empty</div>'
        );
        assert.strictEqual(
            elements.financeLedgerContainer.innerHTML,
            '<div id="updatedLedger">CREDIT $45.00</div>'
        );
        assert.strictEqual(modalHidden, true);
        assert.strictEqual(elements.notificationToastContainer.children.length, 1);
    });

    test('duplicate reference 400 error displays inline alert without closing modal', async () => {
        const expectedErr = 'A manual deposit with this receipt reference has already been credited.';
        global.FormData = function () { return {}; };
        global.fetch = async () => ({
            ok: false,
            json: async () => ({
                success: false,
                error: expectedErr,
                errors: { reference_id: [expectedErr] },
            }),
        });

        initTeacherFinance(mockDoc);
        const submitHandler = elements.manualTopupForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(modalHidden, false);
        assert.strictEqual(elements.manualTopupErrorAlert.textContent, expectedErr);
        assert.strictEqual(elements.manualTopupErrorAlert.classList.contains('d-none'), false);
    });

    test('clicking [data-copy-text] copies reference via clipboard and swaps icon for 1.5s', async () => {
        const copiedTexts = [];
        Object.defineProperty(global, 'navigator', {
            configurable: true,
            value: {
                clipboard: {
                    writeText: async (text) => {
                        copiedTexts.push(text);
                    },
                },
            },
        });

        const scheduledTimeouts = [];
        const origSetTimeout = global.setTimeout;
        global.setTimeout = (fn, delay) => {
            scheduledTimeouts.push({ fn, delay });
            return scheduledTimeouts.length;
        };

        try {
            const iconEl = new MockEl('I');
            iconEl.className = 'bi bi-clipboard';
            const copyBtn = new MockEl('BUTTON');
            copyBtn.dataset = { copyText: '0x1ce39062b6c846ec82368f45988ceb2e033e765cfb434af9a4c86c4a4aefca1c' };
            copyBtn.querySelector = (sel) => (sel === 'i' ? iconEl : null);

            initTeacherFinance(mockDoc);

            mockDoc.dispatchEvent({
                type: 'click',
                target: {
                    closest: (sel) => (sel === '[data-copy-text]' ? copyBtn : null),
                },
            });

            // Flush microtask from async clipboard.writeText
            await Promise.resolve();

            assert.deepStrictEqual(copiedTexts, [
                '0x1ce39062b6c846ec82368f45988ceb2e033e765cfb434af9a4c86c4a4aefca1c',
            ]);
            assert.strictEqual(iconEl.className, 'bi bi-check2 text-success');
            assert.strictEqual(scheduledTimeouts.length, 1);
            assert.strictEqual(scheduledTimeouts[0].delay, 1500);

            scheduledTimeouts[0].fn();
            assert.strictEqual(iconEl.className, 'bi bi-clipboard');
        } finally {
            global.setTimeout = origSetTimeout;
        }
    });

    test('clicking Mark Processing posts to processing endpoint, updates DOM, and shows toast', async () => {
        elements.financePayoutsContainer = new MockEl('DIV', 'financePayoutsContainer');
        elements.completePayoutModal = new MockEl('DIV', 'completePayoutModal');
        elements.completePayoutForm = new MockEl('FORM', 'completePayoutForm');
        elements.completePayoutSummary = new MockEl('DIV', 'completePayoutSummary');
        elements.completePayoutTxhash = new MockEl('INPUT', 'completePayoutTxhash');
        elements.completePayoutErrorAlert = new MockEl('DIV', 'completePayoutErrorAlert');
        elements.completePayoutSubmitBtn = new MockEl('BUTTON', 'completePayoutSubmitBtn');
        elements.rejectPayoutModal = new MockEl('DIV', 'rejectPayoutModal');
        elements.rejectPayoutForm = new MockEl('FORM', 'rejectPayoutForm');
        elements.rejectPayoutSummary = new MockEl('DIV', 'rejectPayoutSummary');
        elements.rejectPayoutReason = new MockEl('TEXTAREA', 'rejectPayoutReason');
        elements.rejectPayoutErrorAlert = new MockEl('DIV', 'rejectPayoutErrorAlert');
        elements.rejectPayoutSubmitBtn = new MockEl('BUTTON', 'rejectPayoutSubmitBtn');

        let fetchedUrl = null;
        let fetchedOptions = null;
        global.fetch = async (url, options) => {
            fetchedUrl = url;
            fetchedOptions = options;
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    message: 'Payout #12 marked as processing.',
                    overview_html: '<div id="ov">Updated</div>',
                    payouts_html: '<div id="pq">PROCESSING</div>',
                    ledger_html: '<div id="lg">Ledger</div>',
                }),
            };
        };

        initTeacherFinance(mockDoc);

        const procBtn = new MockEl('BUTTON');
        procBtn.dataset = {
            actionUrl: '/dashboard/finance/payouts/12/processing/',
            payoutId: '12',
        };

        await elements.financePayoutsContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-mark-payout-processing' ? procBtn : null),
            },
        });

        await Promise.resolve();
        await Promise.resolve();

        assert.strictEqual(fetchedUrl, '/dashboard/finance/payouts/12/processing/');
        assert.strictEqual(fetchedOptions.method, 'POST');
        assert.strictEqual(fetchedOptions.headers['X-CSRFToken'], 'test-csrf-token');
        assert.strictEqual(elements.financePayoutsContainer.innerHTML, '<div id="pq">PROCESSING</div>');
        assert.strictEqual(elements.financeOverviewContainer.innerHTML, '<div id="ov">Updated</div>');
        assert.strictEqual(elements.notificationToastContainer.children.length, 1);
    });

    test('Complete Refund modal opens with target action and updates queues, history, and badge', async () => {
        elements.financePayoutsContainer = new MockEl('DIV', 'financePayoutsContainer');
        elements.financePayoutHistoryContainer = new MockEl('DIV', 'financePayoutHistoryContainer');
        elements.financeNeedsActionBadge = new MockEl('SPAN', 'financeNeedsActionBadge');
        elements.financeNeedsActionBadge.textContent = '1';
        elements.financeNeedsActionEmptyState = new MockEl('DIV', 'financeNeedsActionEmptyState');
        elements.financeNeedsActionEmptyState.classList.add('d-none');
        elements.completePayoutModal = new MockEl('DIV', 'completePayoutModal');
        elements.completePayoutForm = new MockEl('FORM', 'completePayoutForm');
        elements.completePayoutSummary = new MockEl('DIV', 'completePayoutSummary');
        elements.completePayoutTxhash = new MockEl('INPUT', 'completePayoutTxhash');
        elements.completePayoutErrorAlert = new MockEl('DIV', 'completePayoutErrorAlert');
        elements.completePayoutErrorAlert.classList.add('d-none');
        elements.completePayoutSubmitBtn = new MockEl('BUTTON', 'completePayoutSubmitBtn');

        let fetchedUrl = null;
        global.FormData = function (form) { return { _form: form }; };
        global.fetch = async (url) => {
            fetchedUrl = url;
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    message: 'Refund #15 completed.',
                    needs_action_count: 0,
                    overview_html: '<div id="ov">Settled</div>',
                    payouts_html: '',
                    payout_history_html: '<div id="financePayoutHistorySection">Past Refund #15</div>',
                    ledger_html: '<div id="lg">PAYOUT_SETTLE</div>',
                }),
            };
        };

        initTeacherFinance(mockDoc);

        const openBtn = new MockEl('BUTTON');
        openBtn.dataset = {
            actionUrl: '/dashboard/finance/payouts/15/complete/',
            payoutId: '15',
            studentName: 'Alice Student',
            amount: '30.00',
        };

        elements.financePayoutsContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-complete-payout' ? openBtn : null),
            },
        });

        assert.strictEqual(modalShown, true);
        assert.strictEqual(elements.completePayoutForm.action, '/dashboard/finance/payouts/15/complete/');
        assert.ok(elements.completePayoutSummary.textContent.includes('Alice Student'));
        assert.ok(elements.completePayoutSummary.textContent.includes('30.00'));
        assert.ok(elements.completePayoutSummary.textContent.includes('refund'));

        elements.completePayoutTxhash.value = '0xabc123';
        const submitHandler = elements.completePayoutForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(fetchedUrl, '/dashboard/finance/payouts/15/complete/');
        assert.strictEqual(modalHidden, true);
        assert.strictEqual(elements.financePayoutsContainer.innerHTML, '');
        assert.strictEqual(
            elements.financePayoutHistoryContainer.innerHTML,
            '<div id="financePayoutHistorySection">Past Refund #15</div>'
        );
        assert.strictEqual(elements.financeLedgerContainer.innerHTML, '<div id="lg">PAYOUT_SETTLE</div>');
        assert.strictEqual(elements.financeNeedsActionBadge.textContent, '0');
        assert.strictEqual(elements.financeNeedsActionBadge.classList.contains('d-none'), true);
        assert.strictEqual(elements.financeNeedsActionEmptyState.classList.contains('d-none'), false);
    });

    test('Reject Payout modal displays inline validation error without closing on 400', async () => {
        elements.financePayoutsContainer = new MockEl('DIV', 'financePayoutsContainer');
        elements.rejectPayoutModal = new MockEl('DIV', 'rejectPayoutModal');
        elements.rejectPayoutForm = new MockEl('FORM', 'rejectPayoutForm');
        elements.rejectPayoutSummary = new MockEl('DIV', 'rejectPayoutSummary');
        elements.rejectPayoutReason = new MockEl('TEXTAREA', 'rejectPayoutReason');
        elements.rejectPayoutErrorAlert = new MockEl('DIV', 'rejectPayoutErrorAlert');
        elements.rejectPayoutErrorAlert.classList.add('d-none');
        elements.rejectPayoutSubmitBtn = new MockEl('BUTTON', 'rejectPayoutSubmitBtn');

        global.FormData = function () { return {}; };
        global.fetch = async () => ({
            ok: false,
            json: async () => ({
                success: false,
                error: 'Rejection reason is required.',
            }),
        });

        initTeacherFinance(mockDoc);

        const openBtn = new MockEl('BUTTON');
        openBtn.dataset = {
            actionUrl: '/dashboard/finance/payouts/19/reject/',
            payoutId: '19',
            studentName: 'Bob Student',
            amount: '20.00',
        };

        elements.financePayoutsContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-reject-payout' ? openBtn : null),
            },
        });

        assert.strictEqual(modalShown, true);
        assert.strictEqual(elements.rejectPayoutForm.action, '/dashboard/finance/payouts/19/reject/');

        const submitHandler = elements.rejectPayoutForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(modalHidden, false);
        assert.strictEqual(elements.rejectPayoutErrorAlert.textContent, 'Rejection reason is required.');
        assert.strictEqual(elements.rejectPayoutErrorAlert.classList.contains('d-none'), false);
    });

    test('Mark Processing shows error toast when server returns 409 conflict', async () => {
        elements.financePayoutsContainer = new MockEl('DIV', 'financePayoutsContainer');

        global.fetch = async () => ({
            ok: false,
            json: async () => ({
                success: false,
                error: "Cannot mark payout as processing: status is 'PROCESSING', expected 'REQUESTED'.",
            }),
        });

        initTeacherFinance(mockDoc);

        const procBtn = new MockEl('BUTTON');
        procBtn.dataset = {
            actionUrl: '/dashboard/finance/payouts/12/processing/',
            payoutId: '12',
        };

        await elements.financePayoutsContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-mark-payout-processing' ? procBtn : null),
            },
        });

        await Promise.resolve();
        await Promise.resolve();

        assert.strictEqual(elements.notificationToastContainer.children.length, 1);
        assert.strictEqual(procBtn.disabled, false);
    });

    test('formatDisputeCountdown renders remaining days/hours or Expired', () => {
        const nowMs = Date.UTC(2026, 10, 26, 12, 0, 0);
        const deadline3d5h = new Date(nowMs + ((3 * 24 + 5) * 3600 * 1000)).toISOString();
        const deadline4h20m = new Date(nowMs + ((4 * 3600 + 20 * 60) * 1000)).toISOString();
        const pastDeadline = new Date(nowMs - 60000).toISOString();

        assert.strictEqual(formatDisputeCountdown(deadline3d5h, nowMs), '3d 5h left');
        assert.strictEqual(formatDisputeCountdown(deadline4h20m, nowMs), '4h 20m left');
        assert.strictEqual(formatDisputeCountdown(pastDeadline, nowMs), 'Auto-expiring');
    });

    test('Resolve Dispute modal opens for student/teacher favor, suppresses duplicate WS toast, and updates DOM', async () => {
        elements.financeDisputesContainer = new MockEl('DIV', 'financeDisputesContainer');
        elements.resolveDisputeModal = new MockEl('DIV', 'resolveDisputeModal');
        elements.resolveDisputeForm = new MockEl('FORM', 'resolveDisputeForm');
        elements.resolveDisputeSummary = new MockEl('P', 'resolveDisputeSummary');
        elements.resolveDisputeResolution = new MockEl('INPUT', 'resolveDisputeResolution');
        elements.resolveDisputeErrorAlert = new MockEl('DIV', 'resolveDisputeErrorAlert');
        elements.resolveDisputeErrorAlert.classList.add('d-none');
        elements.resolveDisputeSubmitBtn = new MockEl('BUTTON', 'resolveDisputeSubmitBtn');

        const suppressEvents = [];
        mockDoc.addEventListener('tutor:suppress-notification-toast', (e) => {
            suppressEvents.push(e.detail);
        });

        let fetchedUrl = null;
        let sawPreSubmitSuppression = false;
        global.FormData = function (form) { return { _form: form }; };
        global.fetch = async (url) => {
            fetchedUrl = url;
            sawPreSubmitSuppression = suppressEvents.some(
                (d) => d && d.eventType === 'dispute_resolved' && d.durationMs > 0
            );
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    message: 'Dispute resolved in student favor.',
                    overview_html: '<div id="ov">Released</div>',
                    disputes_html: '<div id="dq">Empty</div>',
                    ledger_html: '<div id="lg">RELEASE</div>',
                }),
            };
        };

        initTeacherFinance(mockDoc);

        const openBtn = new MockEl('BUTTON');
        openBtn.dataset = {
            actionUrl: '/dashboard/finance/disputes/42/resolve/',
            bookingId: '42',
            studentName: 'Alice Disputer',
            amount: '25.00',
            resolution: 'STUDENT_FAVOR',
        };

        elements.financeDisputesContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-resolve-dispute' ? openBtn : null),
            },
        });

        assert.strictEqual(modalShown, true);
        assert.strictEqual(elements.resolveDisputeForm.action, '/dashboard/finance/disputes/42/resolve/');
        assert.strictEqual(elements.resolveDisputeResolution.value, 'STUDENT_FAVOR');
        assert.ok(elements.resolveDisputeSummary.textContent.includes('Alice Disputer'));
        assert.ok(elements.resolveDisputeSummary.textContent.includes('25.00'));

        const submitHandler = elements.resolveDisputeForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(fetchedUrl, '/dashboard/finance/disputes/42/resolve/');
        assert.strictEqual(sawPreSubmitSuppression, true);
        assert.strictEqual(modalHidden, true);
        assert.strictEqual(elements.financeDisputesContainer.innerHTML, '<div id="dq">Empty</div>');
        assert.strictEqual(elements.financeOverviewContainer.innerHTML, '<div id="ov">Released</div>');
        assert.strictEqual(elements.financeLedgerContainer.innerHTML, '<div id="lg">RELEASE</div>');
        assert.strictEqual(elements.notificationToastContainer.children.length, 1);
    });

    test('Resolve Dispute modal displays inline error on 409 without closing and clears toast suppression', async () => {
        elements.financeDisputesContainer = new MockEl('DIV', 'financeDisputesContainer');
        elements.resolveDisputeModal = new MockEl('DIV', 'resolveDisputeModal');
        elements.resolveDisputeForm = new MockEl('FORM', 'resolveDisputeForm');
        elements.resolveDisputeSummary = new MockEl('P', 'resolveDisputeSummary');
        elements.resolveDisputeResolution = new MockEl('INPUT', 'resolveDisputeResolution');
        elements.resolveDisputeErrorAlert = new MockEl('DIV', 'resolveDisputeErrorAlert');
        elements.resolveDisputeErrorAlert.classList.add('d-none');
        elements.resolveDisputeSubmitBtn = new MockEl('BUTTON', 'resolveDisputeSubmitBtn');

        const suppressEvents = [];
        mockDoc.addEventListener('tutor:suppress-notification-toast', (e) => {
            suppressEvents.push(e.detail);
        });

        global.FormData = function () { return {}; };
        global.fetch = async () => ({
            ok: false,
            json: async () => ({
                success: false,
                error: 'Booking dispute has already been resolved.',
            }),
        });

        initTeacherFinance(mockDoc);

        const openBtn = new MockEl('BUTTON');
        openBtn.dataset = {
            actionUrl: '/dashboard/finance/disputes/42/resolve/',
            bookingId: '42',
            studentName: 'Alice Disputer',
            amount: '25.00',
            resolution: 'TEACHER_FAVOR',
        };

        elements.financeDisputesContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-resolve-dispute' ? openBtn : null),
            },
        });

        const submitHandler = elements.resolveDisputeForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(modalHidden, false);
        assert.strictEqual(
            elements.resolveDisputeErrorAlert.textContent,
            'Booking dispute has already been resolved.'
        );
        assert.strictEqual(
            elements.resolveDisputeErrorAlert.classList.contains('d-none'),
            false
        );
        assert.deepStrictEqual(
            suppressEvents[suppressEvents.length - 1],
            { eventType: 'dispute_resolved', active: false }
        );
    });

    test('formatAddressCountdown renders remaining hours/minutes or Activating soon', () => {
        const now = Date.UTC(2026, 10, 26, 12, 0, 0);
        const futureIso = new Date(now + (23 * 3600 + 45 * 60) * 1000).toISOString();
        assert.strictEqual(formatAddressCountdown(futureIso, now), '23h 45m left');

        const pastIso = new Date(now - 60000).toISOString();
        assert.strictEqual(formatAddressCountdown(pastIso, now), 'Activating soon');
    });

    test('Receiving Address form submits POST, updates container, collapses form, clears inputs, and shows toast', async () => {
        elements.financeReceivingAddressContainer = new MockEl('DIV', 'financeReceivingAddressContainer');
        elements.receivingAddressFormContainer = new MockEl('DIV', 'receivingAddressFormContainer');
        elements.receivingAddressForm = new MockEl('FORM', 'receivingAddressForm');
        elements.receivingAddressForm.action = '/dashboard/finance/receiving-address/';
        elements.receivingAddressInput = new MockEl('INPUT', 'receivingAddressInput');
        elements.receivingAddressPassword = new MockEl('INPUT', 'receivingAddressPassword');
        elements.receivingAddressErrorAlert = new MockEl('DIV', 'receivingAddressErrorAlert');
        elements.receivingAddressErrorAlert.classList.add('d-none');
        elements.receivingAddressSubmitBtn = new MockEl('BUTTON', 'receivingAddressSubmitBtn');
        elements.cancelChangeAddressBtn = new MockEl('BUTTON', 'cancelChangeAddressBtn');
        elements.cancelChangeAddressBtn.classList.add('d-none');

        const activeCard = new MockEl('DIV', 'activeReceivingAddressCard');
        elements.financeReceivingAddressContainer.querySelector = (sel) => (
            sel === '#activeReceivingAddressCard' ? activeCard : null
        );

        elements.receivingAddressInput.value = '0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359';
        elements.receivingAddressPassword.value = 'password123';

        let fetchedUrl = null;
        global.FormData = function () { return {}; };
        global.fetch = async (url) => {
            fetchedUrl = url;
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    message: 'Deposit wallet address change scheduled.',
                    receiving_address_html: '<div id="pendingReceivingAddressBanner">Pending</div><div id="activeReceivingAddressCard">Active</div>',
                }),
            };
        };

        initTeacherFinance(mockDoc);
        const submitHandler = elements.receivingAddressForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(fetchedUrl, '/dashboard/finance/receiving-address/');
        assert.strictEqual(
            elements.financeReceivingAddressContainer.innerHTML,
            '<div id="pendingReceivingAddressBanner">Pending</div><div id="activeReceivingAddressCard">Active</div>'
        );
        assert.strictEqual(elements.receivingAddressInput.value, '');
        assert.strictEqual(elements.receivingAddressPassword.value, '');
        assert.strictEqual(elements.receivingAddressFormContainer.classList.contains('d-none'), true);
        assert.strictEqual(elements.cancelChangeAddressBtn.classList.contains('d-none'), false);
        assert.strictEqual(elements.notificationToastContainer.children.length, 1);
    });

    test('Change Address and Cancel buttons toggle the collapsed Deposit Wallet Address form', () => {
        elements.financeReceivingAddressContainer = new MockEl('DIV', 'financeReceivingAddressContainer');
        elements.receivingAddressFormContainer = new MockEl('DIV', 'receivingAddressFormContainer');
        elements.receivingAddressFormContainer.classList.add('d-none');
        elements.receivingAddressForm = new MockEl('FORM', 'receivingAddressForm');
        elements.receivingAddressInput = new MockEl('INPUT', 'receivingAddressInput');
        elements.receivingAddressPassword = new MockEl('INPUT', 'receivingAddressPassword');
        elements.receivingAddressErrorAlert = new MockEl('DIV', 'receivingAddressErrorAlert');
        elements.receivingAddressErrorAlert.textContent = 'Old error';
        elements.cancelChangeAddressBtn = new MockEl('BUTTON', 'cancelChangeAddressBtn');

        let focused = false;
        elements.receivingAddressInput.focus = () => { focused = true; };

        const changeBtn = new MockEl('BUTTON', 'changeReceivingAddressBtn');
        const attrs = {};
        changeBtn.setAttribute = (k, v) => { attrs[k] = v; };
        elements.financeReceivingAddressContainer.querySelector = (sel) => (
            sel === '.btn-change-receiving-address' ? changeBtn : null
        );

        initTeacherFinance(mockDoc);

        elements.financeReceivingAddressContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-change-receiving-address' ? changeBtn : null),
            },
        });

        assert.strictEqual(elements.receivingAddressFormContainer.classList.contains('d-none'), false);
        assert.strictEqual(elements.receivingAddressErrorAlert.classList.contains('d-none'), true);
        assert.strictEqual(attrs['aria-expanded'], 'true');
        assert.strictEqual(focused, true);

        elements.receivingAddressInput.value = '0xabc';
        elements.receivingAddressPassword.value = 'secret';
        elements.receivingAddressErrorAlert.classList.remove('d-none');

        elements.cancelChangeAddressBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(elements.receivingAddressFormContainer.classList.contains('d-none'), true);
        assert.strictEqual(elements.receivingAddressInput.value, '');
        assert.strictEqual(elements.receivingAddressPassword.value, '');
        assert.strictEqual(elements.receivingAddressErrorAlert.classList.contains('d-none'), true);
        assert.strictEqual(attrs['aria-expanded'], 'false');
    });

    test('Receiving Address form displays inline error on 403/400 without clearing address input', async () => {
        elements.financeReceivingAddressContainer = new MockEl('DIV', 'financeReceivingAddressContainer');
        elements.receivingAddressForm = new MockEl('FORM', 'receivingAddressForm');
        elements.receivingAddressForm.action = '/dashboard/finance/receiving-address/';
        elements.receivingAddressInput = new MockEl('INPUT', 'receivingAddressInput');
        elements.receivingAddressPassword = new MockEl('INPUT', 'receivingAddressPassword');
        elements.receivingAddressErrorAlert = new MockEl('DIV', 'receivingAddressErrorAlert');
        elements.receivingAddressErrorAlert.classList.add('d-none');
        elements.receivingAddressSubmitBtn = new MockEl('BUTTON', 'receivingAddressSubmitBtn');

        elements.receivingAddressInput.value = '0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359';
        elements.receivingAddressPassword.value = 'wrong-pass';

        global.FormData = function () { return {}; };
        global.fetch = async () => ({
            ok: false,
            json: async () => ({
                success: false,
                error: 'Incorrect password. Please enter your current password to confirm this change.',
            }),
        });

        initTeacherFinance(mockDoc);
        const submitHandler = elements.receivingAddressForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(
            elements.receivingAddressErrorAlert.textContent,
            'Incorrect password. Please enter your current password to confirm this change.'
        );
        assert.strictEqual(
            elements.receivingAddressErrorAlert.classList.contains('d-none'),
            false
        );
        assert.strictEqual(
            elements.receivingAddressInput.value,
            '0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359'
        );
        assert.strictEqual(elements.receivingAddressPassword.value, '');
    });

    test('?claim_id query parameter activates Needs Action tab and pre-fills manual top-up modal', () => {
        let tabShown = false;
        elements.financeNeedsActionTab = new MockEl('BUTTON', 'financeNeedsActionTab');
        global.window.bootstrap.Tab = {
            getOrCreateInstance: (el) => ({
                show: () => {
                    if (el === elements.financeNeedsActionTab) {
                        tabShown = true;
                    }
                },
            }),
        };

        const claimBtn = new MockEl('BUTTON');
        claimBtn.dataset = {
            orderId: '99',
            studentId: '14',
            amount: '55.00',
            reference: '0xverifiedclaimtx',
            notes: 'Top-up claim for Order #99',
        };
        elements.financeClaimsContainer.querySelector = (selector) => {
            if (selector === '.btn-credit-deposit[data-order-id="99"]') {
                return claimBtn;
            }
            return null;
        };
        global.window.location = { search: '?claim_id=99' };

        initTeacherFinance(mockDoc);

        assert.strictEqual(tabShown, true);
        assert.strictEqual(modalShown, true);
        assert.strictEqual(elements.manualTopupStudent.value, '14');
        assert.strictEqual(elements.manualTopupAmount.value, '55.00');
        assert.strictEqual(elements.manualTopupReference.value, '0xverifiedclaimtx');
        assert.strictEqual(elements.manualTopupNotes.value, 'Top-up claim for Order #99');
    });

    test('clicking Approve & Credit or Re-verify On-Chain posts and updates crypto review DOM', async () => {
        elements.financeCryptoReviewContainer = new MockEl('DIV', 'financeCryptoReviewContainer');
        const approveBtn = new MockEl('BUTTON');
        approveBtn.dataset = {
            actionUrl: '/dashboard/finance/crypto-review/12/approve/',
            paymentId: '12',
        };
        const reverifyBtn = new MockEl('BUTTON');
        reverifyBtn.dataset = {
            actionUrl: '/dashboard/finance/crypto-review/13/reverify/',
            paymentId: '13',
        };

        const calls = [];
        global.fetch = async (url) => {
            calls.push(url);
            if (url.includes('/approve/')) {
                return {
                    ok: true,
                    json: async () => ({
                        success: true,
                        message: 'Approved and credited $20.00 USD.',
                        overview_html: '<div>Updated Overview</div>',
                        crypto_review_html: '<div>Updated Crypto Queue</div>',
                        ledger_html: '<div>Updated Ledger</div>',
                    }),
                };
            }
            return {
                ok: false,
                json: async () => ({
                    success: false,
                    error: 'BSC RPC nodes could not complete 2-of-2 verification yet.',
                }),
            };
        };

        initTeacherFinance(mockDoc);

        await elements.financeCryptoReviewContainer.listeners.click[0]({
            target: {
                closest: (sel) => (sel === '.btn-crypto-approve' ? approveBtn : null),
            },
        });

        assert.deepStrictEqual(calls, ['/dashboard/finance/crypto-review/12/approve/']);
        assert.strictEqual(elements.financeOverviewContainer.innerHTML, '<div>Updated Overview</div>');
        assert.strictEqual(elements.financeCryptoReviewContainer.innerHTML, '<div>Updated Crypto Queue</div>');
        assert.strictEqual(elements.financeLedgerContainer.innerHTML, '<div>Updated Ledger</div>');
        assert.strictEqual(elements.notificationToastContainer.children.length, 1);

        await elements.financeCryptoReviewContainer.listeners.click[0]({
            target: {
                closest: (sel) => (sel === '.btn-crypto-reverify' ? reverifyBtn : null),
            },
        });
        assert.strictEqual(calls.length, 2);
        assert.strictEqual(elements.notificationToastContainer.children.length, 2);
    });

    test('Assign Student, Manual Credit / Override, and Reject modals configure and submit cleanly', async () => {
        elements.financeCryptoReviewContainer = new MockEl('DIV', 'financeCryptoReviewContainer');
        elements.assignCryptoModal = new MockEl('DIV', 'assignCryptoModal');
        elements.assignCryptoForm = new MockEl('FORM', 'assignCryptoForm');
        elements.assignCryptoSummary = new MockEl('P', 'assignCryptoSummary');
        elements.assignCryptoStudent = new MockEl('SELECT', 'assignCryptoStudent');
        elements.assignCryptoErrorAlert = new MockEl('DIV', 'assignCryptoErrorAlert');
        elements.assignCryptoErrorAlert.classList.add('d-none');
        elements.assignCryptoSubmitBtn = new MockEl('BUTTON', 'assignCryptoSubmitBtn');

        elements.manualCryptoCreditModal = new MockEl('DIV', 'manualCryptoCreditModal');
        elements.manualCryptoCreditModalLabel = new MockEl('H5', 'manualCryptoCreditModalLabel');
        elements.manualCryptoCreditForm = new MockEl('FORM', 'manualCryptoCreditForm');
        elements.manualCryptoCreditSummary = new MockEl('P', 'manualCryptoCreditSummary');
        elements.manualCryptoCreditWarning = new MockEl('DIV', 'manualCryptoCreditWarning');
        elements.manualCryptoCreditWarning.classList.add('d-none');
        elements.manualCryptoCreditStudentGroup = new MockEl('DIV', 'manualCryptoCreditStudentGroup');
        elements.manualCryptoCreditStudent = new MockEl('SELECT', 'manualCryptoCreditStudent');
        elements.manualCryptoCreditAmount = new MockEl('INPUT', 'manualCryptoCreditAmount');
        elements.manualCryptoCreditNotes = new MockEl('TEXTAREA', 'manualCryptoCreditNotes');
        elements.manualCryptoCreditNotesLabel = new MockEl('LABEL', 'manualCryptoCreditNotesLabel');
        elements.manualCryptoCreditErrorAlert = new MockEl('DIV', 'manualCryptoCreditErrorAlert');
        elements.manualCryptoCreditErrorAlert.classList.add('d-none');
        elements.manualCryptoCreditSubmitBtn = new MockEl('BUTTON', 'manualCryptoCreditSubmitBtn');

        elements.rejectCryptoModal = new MockEl('DIV', 'rejectCryptoModal');
        elements.rejectCryptoForm = new MockEl('FORM', 'rejectCryptoForm');
        elements.rejectCryptoSummary = new MockEl('P', 'rejectCryptoSummary');
        elements.rejectCryptoReason = new MockEl('TEXTAREA', 'rejectCryptoReason');
        elements.rejectCryptoErrorAlert = new MockEl('DIV', 'rejectCryptoErrorAlert');
        elements.rejectCryptoErrorAlert.classList.add('d-none');
        elements.rejectCryptoSubmitBtn = new MockEl('BUTTON', 'rejectCryptoSubmitBtn');

        global.FormData = function () { return {}; };
        global.fetch = async (url) => {
            if (url.includes('/reject/')) {
                return {
                    ok: false,
                    json: async () => ({ success: false, error: 'Rejection reason is required.' }),
                };
            }
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    message: 'Credited successfully.',
                    crypto_review_html: '<div>Empty Queue</div>',
                    overview_html: '<div>New Overview</div>',
                    ledger_html: '<div>New Ledger</div>',
                }),
            };
        };

        initTeacherFinance(mockDoc);

        // 1. Assign Student modal uses plain-English Unclaimed Deposit copy
        const assignBtn = new MockEl('BUTTON');
        assignBtn.dataset = {
            actionUrl: '/dashboard/finance/crypto-review/21/assign/',
            paymentId: '21',
            amount: '30.00',
        };
        elements.financeCryptoReviewContainer.dispatchEvent({
            type: 'click',
            target: { closest: (sel) => (sel === '.btn-crypto-assign' ? assignBtn : null) },
        });
        assert.strictEqual(modalShown, true);
        assert.strictEqual(elements.assignCryptoForm.action, '/dashboard/finance/crypto-review/21/assign/');
        assert.ok(elements.assignCryptoSummary.textContent.toLowerCase().includes('unclaimed deposit'));
        await elements.assignCryptoForm.listeners.submit[0]({ preventDefault: () => {} });
        assert.strictEqual(modalHidden, true);
        assert.strictEqual(elements.financeCryptoReviewContainer.innerHTML, '<div>Empty Queue</div>');

        // 2. Approve Manually modal (unassigned + warning shown, plain-English labels)
        modalShown = false;
        modalHidden = false;
        const overrideBtn = new MockEl('BUTTON');
        overrideBtn.dataset = {
            actionUrl: '/dashboard/finance/crypto-review/22/override/',
            paymentId: '22',
            studentName: 'Unclaimed Deposit',
            hasStudent: 'false',
        };
        elements.financeCryptoReviewContainer.dispatchEvent({
            type: 'click',
            target: { closest: (sel) => (sel === '.btn-crypto-override' ? overrideBtn : null) },
        });
        assert.strictEqual(modalShown, true);
        assert.strictEqual(elements.manualCryptoCreditModalLabel.textContent, 'Approve Deposit Manually');
        assert.strictEqual(elements.manualCryptoCreditNotesLabel.textContent, 'Verification Notes');
        assert.strictEqual(elements.manualCryptoCreditWarning.classList.contains('d-none'), false);
        assert.strictEqual(elements.manualCryptoCreditStudentGroup.classList.contains('d-none'), false);
        assert.strictEqual(elements.manualCryptoCreditStudent.required, true);
        await elements.manualCryptoCreditForm.listeners.submit[0]({ preventDefault: () => {} });
        assert.strictEqual(modalHidden, true);

        // 3. Reject modal displays inline error on 400 without closing
        modalShown = false;
        modalHidden = false;
        const rejectBtn = new MockEl('BUTTON');
        rejectBtn.dataset = {
            actionUrl: '/dashboard/finance/crypto-review/23/reject/',
            paymentId: '23',
            studentName: 'Alice Crypto',
        };
        elements.financeCryptoReviewContainer.dispatchEvent({
            type: 'click',
            target: { closest: (sel) => (sel === '.btn-crypto-reject' ? rejectBtn : null) },
        });
        assert.strictEqual(modalShown, true);
        await elements.rejectCryptoForm.listeners.submit[0]({ preventDefault: () => {} });
        assert.strictEqual(modalHidden, false);
        assert.strictEqual(elements.rejectCryptoErrorAlert.textContent, 'Rejection reason is required.');
        assert.strictEqual(elements.rejectCryptoErrorAlert.classList.contains('d-none'), false);
    });

    test('resolving last crypto review item (1 -> 0) with active RPC outage keeps #cryptoRpcOutageBanner visible while hiding empty queue and badge', async () => {
        elements.financeCryptoReviewContainer = new MockEl('DIV', 'financeCryptoReviewContainer');
        elements.financeCryptoReviewContainer.innerHTML =
            '<div id="cryptoRpcOutageBanner">Delayed</div><div id="financeCryptoReviewSection">1 item</div>';
        elements.financeNeedsActionBadge = new MockEl('SPAN', 'financeNeedsActionBadge');
        elements.financeNeedsActionBadge.textContent = '1';
        elements.financeNeedsActionEmptyState = new MockEl('DIV', 'financeNeedsActionEmptyState');
        elements.financeNeedsActionEmptyState.classList.add('d-none');

        const approveBtn = new MockEl('BUTTON');
        approveBtn.dataset = {
            actionUrl: '/dashboard/finance/crypto-review/77/approve/',
            paymentId: '77',
        };

        global.fetch = async () => ({
            ok: true,
            json: async () => ({
                success: true,
                message: 'Approved and credited $25.00 USD.',
                needs_action_count: 0,
                overview_html: '<div id="financeNeedsAttentionValue" data-needs-action-count="0">0</div>',
                crypto_review_html: '<div id="cryptoRpcOutageBanner">Automatic deposit check is temporarily delayed</div>',
                claims_html: '',
                ledger_html: '<div>CREDIT $25.00</div>',
            }),
        });

        initTeacherFinance(mockDoc);

        await elements.financeCryptoReviewContainer.listeners.click[0]({
            target: {
                closest: (sel) => (sel === '.btn-crypto-approve' ? approveBtn : null),
            },
        });

        assert.strictEqual(elements.financeCryptoReviewContainer.classList.contains('d-none'), false);
        assert.ok(elements.financeCryptoReviewContainer.innerHTML.includes('id="cryptoRpcOutageBanner"'));
        assert.ok(!elements.financeCryptoReviewContainer.innerHTML.includes('id="financeCryptoReviewSection"'));
        assert.strictEqual(elements.financeNeedsActionBadge.textContent, '0');
        assert.strictEqual(elements.financeNeedsActionBadge.classList.contains('d-none'), true);
        assert.strictEqual(elements.financeNeedsActionEmptyState.classList.contains('d-none'), false);
    });

    test('non-queue AJAX update (e.g. Receiving Address) preserves existing Needs Action badge state when needs_action_count is absent', async () => {
        elements.financeReceivingAddressContainer = new MockEl('DIV', 'financeReceivingAddressContainer');
        elements.receivingAddressForm = new MockEl('FORM', 'receivingAddressForm');
        elements.receivingAddressForm.action = '/dashboard/finance/receiving-address/';
        elements.receivingAddressInput = new MockEl('INPUT', 'receivingAddressInput');
        elements.receivingAddressPassword = new MockEl('INPUT', 'receivingAddressPassword');
        elements.receivingAddressErrorAlert = new MockEl('DIV', 'receivingAddressErrorAlert');
        elements.receivingAddressErrorAlert.classList.add('d-none');
        elements.receivingAddressSubmitBtn = new MockEl('BUTTON', 'receivingAddressSubmitBtn');
        elements.financeNeedsActionBadge = new MockEl('SPAN', 'financeNeedsActionBadge');
        elements.financeNeedsActionBadge.textContent = '2';
        elements.financeNeedsActionEmptyState = new MockEl('DIV', 'financeNeedsActionEmptyState');
        elements.financeNeedsActionEmptyState.classList.add('d-none');

        global.FormData = function () { return {}; };
        global.fetch = async () => ({
            ok: true,
            json: async () => ({
                success: true,
                message: 'Deposit wallet address updated.',
                receiving_address_html: '<div id="activeReceivingAddressCard">0x5aAe</div>',
            }),
        });

        initTeacherFinance(mockDoc);
        const submitHandler = elements.receivingAddressForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(elements.financeNeedsActionBadge.textContent, '2');
        assert.strictEqual(elements.financeNeedsActionBadge.classList.contains('d-none'), false);
        assert.strictEqual(elements.financeNeedsActionEmptyState.classList.contains('d-none'), true);
    });

    test('Decline Claim modal opens, submits reason, refreshes overview, claims, empty state, and badge', async () => {
        elements.financeClaimsContainer = new MockEl('DIV', 'financeClaimsContainer');
        elements.financeNeedsActionBadge = new MockEl('SPAN', 'financeNeedsActionBadge');
        elements.financeNeedsActionBadge.textContent = '1';
        elements.financeNeedsActionEmptyState = new MockEl('DIV', 'financeNeedsActionEmptyState');
        elements.financeNeedsActionEmptyState.classList.add('d-none');

        elements.declineClaimModal = new MockEl('DIV', 'declineClaimModal');
        elements.declineClaimForm = new MockEl('FORM', 'declineClaimForm');
        elements.declineClaimSummary = new MockEl('P', 'declineClaimSummary');
        elements.declineClaimReason = new MockEl('TEXTAREA', 'declineClaimReason');
        elements.declineClaimReason.value = 'stale text';
        elements.declineClaimErrorAlert = new MockEl('DIV', 'declineClaimErrorAlert');
        elements.declineClaimErrorAlert.classList.add('d-none');
        elements.declineClaimSubmitBtn = new MockEl('BUTTON', 'declineClaimSubmitBtn');

        let fetchedUrl = null;
        global.FormData = function (form) { return { _form: form }; };
        global.fetch = async (url) => {
            fetchedUrl = url;
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    message: 'Declined payment claim for Order #55 (Alice Student).',
                    needs_action_count: 0,
                    overview_html: '<div id="ov">0 needing attention</div>',
                    claims_html: '',
                }),
            };
        };

        initTeacherFinance(mockDoc);

        const declineBtn = new MockEl('BUTTON');
        declineBtn.dataset = {
            actionUrl: '/dashboard/finance/claims/55/decline/',
            orderId: '55',
            studentName: 'Alice Student',
            amount: '45.00',
        };

        await elements.financeClaimsContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-decline-claim' ? declineBtn : null),
            },
        });

        assert.strictEqual(modalShown, true);
        assert.strictEqual(elements.declineClaimForm.action, '/dashboard/finance/claims/55/decline/');
        assert.ok(elements.declineClaimSummary.textContent.includes('#55'));
        assert.ok(elements.declineClaimSummary.textContent.includes('Alice Student'));
        assert.strictEqual(elements.declineClaimReason.value, '');

        elements.declineClaimReason.value = 'Transfer not found on BscScan';
        const submitHandler = elements.declineClaimForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(fetchedUrl, '/dashboard/finance/claims/55/decline/');
        assert.strictEqual(modalHidden, true);
        assert.strictEqual(elements.declineClaimReason.value, '');
        assert.strictEqual(elements.financeOverviewContainer.innerHTML, '<div id="ov">0 needing attention</div>');
        assert.strictEqual(elements.financeClaimsContainer.innerHTML, '');
        assert.strictEqual(elements.financeNeedsActionBadge.textContent, '0');
        assert.strictEqual(elements.financeNeedsActionBadge.classList.contains('d-none'), true);
        assert.strictEqual(elements.financeNeedsActionEmptyState.classList.contains('d-none'), false);
        assert.strictEqual(elements.notificationToastContainer.children.length, 1);
    });

    test('Decline Claim modal displays inline error on 400/409 without closing', async () => {
        elements.financeClaimsContainer = new MockEl('DIV', 'financeClaimsContainer');
        elements.declineClaimModal = new MockEl('DIV', 'declineClaimModal');
        elements.declineClaimForm = new MockEl('FORM', 'declineClaimForm');
        elements.declineClaimSummary = new MockEl('P', 'declineClaimSummary');
        elements.declineClaimReason = new MockEl('TEXTAREA', 'declineClaimReason');
        elements.declineClaimErrorAlert = new MockEl('DIV', 'declineClaimErrorAlert');
        elements.declineClaimErrorAlert.classList.add('d-none');
        elements.declineClaimSubmitBtn = new MockEl('BUTTON', 'declineClaimSubmitBtn');

        global.FormData = function () { return {}; };
        global.fetch = async () => ({
            ok: false,
            json: async () => ({
                success: false,
                error: 'Only pending top-up claims can be declined.',
            }),
        });

        initTeacherFinance(mockDoc);

        const declineBtn = new MockEl('BUTTON');
        declineBtn.dataset = {
            actionUrl: '/dashboard/finance/claims/55/decline/',
            orderId: '55',
            studentName: 'Alice Student',
            amount: '45.00',
        };
        await elements.financeClaimsContainer.dispatchEvent({
            type: 'click',
            target: {
                closest: (sel) => (sel === '.btn-decline-claim' ? declineBtn : null),
            },
        });

        const submitHandler = elements.declineClaimForm.listeners.submit[0];
        await submitHandler({ preventDefault: () => {} });

        assert.strictEqual(modalHidden, false);
        assert.strictEqual(elements.declineClaimErrorAlert.textContent, 'Only pending top-up claims can be declined.');
        assert.strictEqual(elements.declineClaimErrorAlert.classList.contains('d-none'), false);
    });

    test('restores active finance tab from URL query/hash and updates URL via replaceState without breaking claim_id precedence', () => {
        const shownTabs = [];
        const replacedUrls = [];

        const financeWorkspaceTabs = new MockEl('UL', 'financeWorkspaceTabs');
        const needsTab = new MockEl('BUTTON', 'financeNeedsActionTab');
        needsTab.dataset = { tabKey: 'needs-action' };
        const historyTab = new MockEl('BUTTON', 'financeHistoryTab');
        historyTab.dataset = { tabKey: 'history' };
        const settingsTab = new MockEl('BUTTON', 'financeSettingsTab');
        settingsTab.dataset = { tabKey: 'settings' };

        elements.financeWorkspaceTabs = financeWorkspaceTabs;
        elements.financeNeedsActionTab = needsTab;
        elements.financeHistoryTab = historyTab;
        elements.financeSettingsTab = settingsTab;

        global.window.bootstrap.Tab = {
            getOrCreateInstance: (el) => ({
                show: () => {
                    shownTabs.push(el.id);
                },
            }),
        };
        global.window.location = {
            pathname: '/payments/teacher/finance/',
            search: '?tab=history',
            hash: '',
        };
        global.window.history = {
            replaceState: (_state, _title, url) => {
                replacedUrls.push(url);
            },
        };

        initTeacherFinance(mockDoc, global.window);
        assert.deepStrictEqual(shownTabs, ['financeHistoryTab']);

        // Switching to Settings updates ?tab=settings via replaceState
        financeWorkspaceTabs.dispatchEvent({
            type: 'shown.bs.tab',
            target: settingsTab,
        });
        assert.strictEqual(replacedUrls[replacedUrls.length - 1], '/payments/teacher/finance/?tab=settings');

        // Switching back to Needs Action removes ?tab
        financeWorkspaceTabs.dispatchEvent({
            type: 'shown.bs.tab',
            target: needsTab,
        });
        assert.strictEqual(replacedUrls[replacedUrls.length - 1], '/payments/teacher/finance/');

        // Hash fallback (#settings) activates financeSettingsTab
        shownTabs.length = 0;
        global.window.location = {
            pathname: '/payments/teacher/finance/',
            search: '',
            hash: '#settings',
        };
        initTeacherFinance(mockDoc, global.window);
        assert.deepStrictEqual(shownTabs, ['financeSettingsTab']);

        // ?claim_id= still takes precedence over ?tab=history
        shownTabs.length = 0;
        const claimBtn = new MockEl('BUTTON');
        claimBtn.dataset = {
            orderId: '77',
            studentId: '11',
            amount: '30.00',
            reference: 'ref77',
            notes: 'claim 77',
        };
        elements.financeClaimsContainer.querySelector = (sel) => (
            sel === '.btn-credit-deposit[data-order-id="77"]' ? claimBtn : null
        );
        global.window.location = {
            pathname: '/payments/teacher/finance/',
            search: '?tab=history&claim_id=77',
            hash: '',
        };
        initTeacherFinance(mockDoc, global.window);
        assert.strictEqual(shownTabs[shownTabs.length - 1], 'financeNeedsActionTab');
        assert.strictEqual(modalShown, true);
    });

    test('target_offer select displays offer hint, auto-fills blank amount, and resets cleanly', () => {
        elements.manualTopupOfferHint.classList.add('d-none');
        initTeacherFinance(mockDoc, global.window);

        // Choosing offer with blank amount populates offer price & reveals hint
        elements.manualTopupTargetOffer.value = '12';
        elements.manualTopupTargetOffer.dispatchEvent({ type: 'change' });
        assert.strictEqual(elements.manualTopupAmount.value, '95.00');
        assert.strictEqual(elements.manualTopupOfferHint.classList.contains('d-none'), false);
        assert.match(elements.manualTopupOfferHint.textContent, /95\.00/);

        // Reset clears target offer and hides hint
        resetManualTopupForm(elements);
        assert.strictEqual(elements.manualTopupTargetOffer.value, '');
        assert.strictEqual(elements.manualTopupOfferHint.classList.contains('d-none'), true);

        // Choosing offer when amount already set does not overwrite typed/claimed amount
        elements.manualTopupAmount.value = '15.00';
        elements.manualTopupTargetOffer.value = '12';
        elements.manualTopupTargetOffer.dispatchEvent({ type: 'change' });
        assert.strictEqual(elements.manualTopupAmount.value, '15.00');
    });
});
