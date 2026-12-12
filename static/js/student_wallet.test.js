const { test, describe, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert');

const studentWallet = require('./student_wallet.js');

class MockClassList {
    constructor() {
        this.classes = new Set();
    }
    add(...names) {
        names.forEach((n) => this.classes.add(n));
    }
    remove(...names) {
        names.forEach((n) => this.classes.delete(n));
    }
    contains(name) {
        return this.classes.has(name);
    }
    toggle(name, force) {
        const shouldAdd = force === undefined ? !this.classes.has(name) : Boolean(force);
        if (shouldAdd) {
            this.classes.add(name);
        } else {
            this.classes.delete(name);
        }
        return shouldAdd;
    }
}

class MockEl {
    constructor(tagName = 'DIV', id = '') {
        this.tagName = tagName.toUpperCase();
        this.id = id;
        this.className = '';
        this.dataset = {};
        this.disabled = false;
        this.checked = false;
        this.value = '';
        this.src = '';
        this.type = '';
        this._textContent = '';
        this.innerHTML = '';
        this.classList = new MockClassList();
        this.listeners = {};
        this.children = [];
        this.parentNode = null;
        this.attributes = {};
        this.tabIndex = 0;
    }
    get textContent() {
        if (this._textContent) return this._textContent;
        return this.children.map((c) => c.textContent).join('');
    }
    set textContent(val) {
        this._textContent = val === null || val === undefined ? '' : String(val);
    }
    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }
    getAttribute(name) {
        return this.attributes[name];
    }
    appendChild(child) {
        if (child) {
            child.parentNode = this;
            this.children.push(child);
        }
        return child;
    }
    remove() {
        if (this.parentNode && Array.isArray(this.parentNode.children)) {
            this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
        }
        this.parentNode = null;
    }
    addEventListener(type, fn) {
        if (!this.listeners[type]) this.listeners[type] = [];
        this.listeners[type].push(fn);
    }
    async dispatchEvent(event) {
        const evt = event || { type: 'click' };
        if (!evt.target) evt.target = this;
        if (!evt.preventDefault) evt.preventDefault = () => {};
        let cur = this;
        while (cur) {
            const handlers = cur.listeners[evt.type] || [];
            for (const fn of handlers) {
                await fn(evt);
            }
            cur = evt.bubbles === false ? null : cur.parentNode;
        }
    }
    closest(selector) {
        let cur = this;
        while (cur) {
            if (selector.startsWith('#') && cur.id === selector.slice(1)) return cur;
            if (selector.startsWith('.') && cur.classList.contains(selector.slice(1))) return cur;
            cur = cur.parentNode;
        }
        return null;
    }
    querySelector(selector) {
        if (selector === 'span') {
            if (this._spanChild) return this._spanChild;
        }
        const matchFn = (node) => {
            if (selector.startsWith('#')) return node.id === selector.slice(1);
            if (selector.startsWith('.')) return node.classList.contains(selector.slice(1));
            return node.tagName && node.tagName.toLowerCase() === selector.toLowerCase();
        };
        const queue = [...this.children];
        while (queue.length > 0) {
            const node = queue.shift();
            if (matchFn(node)) return node;
            if (Array.isArray(node.children) && node.children.length > 0) {
                queue.push(...node.children);
            }
        }
        return null;
    }
}

describe('Student Wallet Top-Up Modal Controller', () => {
    let originalDocument;
    let originalWindow;
    let originalFetch;
    let originalBootstrap;
    let originalNavigator;
    let elements;
    let modalStates;
    let fetchCalls;
    let clipboardWrites;
    let termsModalOpenedWith;
    let reloaded;

    function buildEnv(options = {}) {
        modalStates = {
            topUpModal: { shown: 0, hidden: 0 },
        };
        fetchCalls = [];
        clipboardWrites = [];
        termsModalOpenedWith = null;
        reloaded = false;

        const copySpan = new MockEl('SPAN');
        copySpan.textContent = 'Copy';
        const copyAmountSpan = new MockEl('SPAN');
        copyAmountSpan.textContent = 'Copy';

        elements = {
            topUpModal: new MockEl('DIV', 'topUpModal'),
            topupModalDialog: new MockEl('DIV', 'topupModalDialog'),
            topupErrorAlert: new MockEl('DIV', 'topupErrorAlert'),
            topupStepAmount: new MockEl('DIV', 'topupStepAmount'),
            topupStepInstructions: new MockEl('DIV', 'topupStepInstructions'),
            topupStepConfirmed: new MockEl('DIV', 'topupStepConfirmed'),
            topupInitiateForm: new MockEl('FORM', 'topupInitiateForm'),
            topupAmountInput: new MockEl('INPUT', 'topupAmountInput'),
            initiateTopupBtn: new MockEl('BUTTON', 'initiateTopupBtn'),
            topupOrderLabel: new MockEl('SPAN', 'topupOrderLabel'),
            topupOrderAmountDisplay: new MockEl('SPAN', 'topupOrderAmountDisplay'),
            topupOrderUsdtDisplay: new MockEl('DIV', 'topupOrderUsdtDisplay'),
            topupOrderExpiresDisplay: new MockEl('SPAN', 'topupOrderExpiresDisplay'),
            topupOrderReusedNote: new MockEl('DIV', 'topupOrderReusedNote'),
            changeTopupAmountBtn: new MockEl('BUTTON', 'changeTopupAmountBtn'),
            copyTopupAmountBtn: new MockEl('BUTTON', 'copyTopupAmountBtn'),
            bep20AckCheckbox: new MockEl('INPUT', 'bep20AckCheckbox'),
            topupStep2Grid: new MockEl('DIV', 'topupStep2Grid'),
            topupQrAmountSurface: new MockEl('DIV', 'topupQrAmountSurface'),
            topupQrPreview: new MockEl('DIV', 'topupQrPreview'),
            topupQrLockOverlay: new MockEl('DIV', 'topupQrLockOverlay'),
            topupStep2Divider: new MockEl('HR', 'topupStep2Divider'),
            topupDepositPreview: new MockEl('DIV', 'topupDepositPreview'),
            topupDepositLockOverlay: new MockEl('DIV', 'topupDepositLockOverlay'),
            topupDepositDetails: new MockEl('DIV', 'topupDepositDetails'),
            topupQrImg: new MockEl('IMG', 'topupQrImg'),
            topupDepositAddressText: new MockEl('INPUT', 'topupDepositAddressText'),
            copyTopupAddressBtn: new MockEl('BUTTON', 'copyTopupAddressBtn'),
            showClaimFormBtn: new MockEl('BUTTON', 'showClaimFormBtn'),
            topupClaimForm: new MockEl('FORM', 'topupClaimForm'),
            claimTxhashInput: new MockEl('INPUT', 'claimTxhashInput'),
            claimPaidAtInput: new MockEl('INPUT', 'claimPaidAtInput'),
            submitClaimBtn: new MockEl('BUTTON', 'submitClaimBtn'),
            topupClaimConfirmationMsg: new MockEl('P', 'topupClaimConfirmationMsg'),
            topupClaimConfirmationMeta: new MockEl('DIV', 'topupClaimConfirmationMeta'),
            navbarWalletTopupBtn: new MockEl('A', 'navbarWalletTopupBtn'),
            termsAcceptanceModal: new MockEl('DIV', 'termsAcceptanceModal'),
            activeTopupOrderContainer: new MockEl('DIV', 'activeTopupOrderContainer'),
            returnToBookingBanner: new MockEl('DIV', 'returnToBookingBanner'),
            returnToBookingText: new MockEl('SPAN', 'returnToBookingText'),
            returnToBookingCta: new MockEl('A', 'returnToBookingCta'),
            topupUsdtGuideToggleBtn: new MockEl('BUTTON', 'topupUsdtGuideToggleBtn'),
            topupUsdtGuideCloseBtn: new MockEl('BUTTON', 'topupUsdtGuideCloseBtn'),
            topupUsdtGuidePanel: new MockEl('DIV', 'topupUsdtGuidePanel'),
        };

        if (options.ingestionEnabled) {
            Object.assign(elements, {
                topupBep20Gate: new MockEl('DIV', 'topupBep20Gate'),
                topupWithdrawalFeeNote: new MockEl('DIV', 'topupWithdrawalFeeNote'),
                topupExactOrderAmountNote: new MockEl('STRONG', 'topupExactOrderAmountNote'),
                topupTxidSection: new MockEl('DIV', 'topupTxidSection'),
                topupTxidForm: new MockEl('FORM', 'topupTxidForm'),
                txidInput: new MockEl('INPUT', 'txidInput'),
                txidValidationHint: new MockEl('DIV', 'txidValidationHint'),
                topupAttemptsRemainingBadge: new MockEl('SPAN', 'topupAttemptsRemainingBadge'),
                submitTxidBtn: new MockEl('BUTTON', 'submitTxidBtn'),
                manualFallbackToggleWrap: new MockEl('DIV', 'manualFallbackToggleWrap'),
                showManualClaimFallbackBtn: new MockEl('BUTTON', 'showManualClaimFallbackBtn'),
                backToTxidFormBtn: new MockEl('BUTTON', 'backToTxidFormBtn'),
                topupConfirmedTitle: new MockEl('H6', 'topupConfirmedTitle'),
                topupStepVerifying: new MockEl('DIV', 'topupStepVerifying'),
                topupVerifyingSpinner: new MockEl('DIV', 'topupVerifyingSpinner'),
                topupVerifyingIcon: new MockEl('DIV', 'topupVerifyingIcon'),
                topupVerifyingTitle: new MockEl('H6', 'topupVerifyingTitle'),
                topupVerifyingMessage: new MockEl('P', 'topupVerifyingMessage'),
                topupVerifyingMeta: new MockEl('DIV', 'topupVerifyingMeta'),
                topupVerifyingBscscanLink: new MockEl('A', 'topupVerifyingBscscanLink'),
            });
            elements.txidInput.disabled = true;
            elements.submitTxidBtn.disabled = true;
            elements.showManualClaimFallbackBtn.disabled = true;
            elements.txidValidationHint.classList.add('d-none');
            elements.topupAttemptsRemainingBadge.classList.add('d-none');
            elements.topupStepVerifying.classList.add('d-none');
            elements.topupVerifyingIcon.classList.add('d-none');
            elements.topupVerifyingBscscanLink.classList.add('d-none');
        }

        elements.copyTopupAddressBtn._spanChild = copySpan;
        elements.copyTopupAddressBtn.disabled = true;
        elements.copyTopupAmountBtn._spanChild = copyAmountSpan;
        elements.showClaimFormBtn.disabled = true;

        elements.topUpModal.dataset.initiateUrl = '/wallet/topup/initiate/';
        elements.topUpModal.dataset.hasActiveAddress = options.hasActiveAddress ?? 'true';
        elements.topUpModal.dataset.ingestionEnabled = options.ingestionEnabled ? 'true' : 'false';
        elements.topUpModal.dataset.maxTxidAttempts = '5';
        elements.topUpModal.dataset.minAmount = options.minAmount ?? '20.00';
        elements.topUpModal.dataset.currency = 'USD';
        elements.topUpModal.dataset.termsRequired = options.termsRequired ?? 'true';
        elements.topUpModal.dataset.termsAccepted = options.termsAccepted ?? 'true';
        elements.termsAcceptanceModal.dataset.termsVersion = '2026.1';

        elements.topupAmountInput.value = '20.00';
        elements.topupErrorAlert.classList.add('d-none');
        elements.topupStepInstructions.classList.add('d-none');
        elements.topupStepConfirmed.classList.add('d-none');
        elements.topupOrderReusedNote.classList.add('d-none');
        elements.topupDepositPreview.classList.add('topup-deposit-blurred');
        elements.topupQrPreview.classList.add('topup-deposit-blurred');
        elements.topupClaimForm.classList.add('d-none');
        elements.returnToBookingBanner.classList.add('d-none');
        elements.returnToBookingCta.classList.add('btn-outline-secondary');
        elements.returnToBookingCta.textContent = 'Back to Booking';
        elements.topupUsdtGuidePanel.classList.add('d-none');
        elements.topupUsdtGuideToggleBtn.setAttribute('aria-expanded', 'false');

        if (options.activeOrder) {
            const scriptEl = new MockEl('SCRIPT', 'topupActiveOrderData');
            scriptEl.textContent = JSON.stringify(options.activeOrder);
            elements.topupActiveOrderData = scriptEl;
        }

        const docListeners = {};
        const queryAllMap = options.querySelectorAllMap || {};
        function findInTree(rootNode, id) {
            if (!rootNode) return null;
            if (rootNode.id === id) return rootNode;
            for (const child of rootNode.children || []) {
                const found = findInTree(child, id);
                if (found) return found;
            }
            return null;
        }
        global.document = {
            cookie: 'csrftoken=csrf-wallet-token',
            createElement: (tag) => new MockEl(tag),
            getElementById: (id) => {
                if (elements[id]) return elements[id];
                return findInTree(elements.activeTopupOrderContainer, id);
            },
            querySelectorAll: (sel) => queryAllMap[sel] || [],
            addEventListener: (type, fn) => {
                if (!docListeners[type]) docListeners[type] = [];
                docListeners[type].push(fn);
            },
            dispatchEvent: async (event) => {
                const handlers = docListeners[event.type] || [];
                for (const fn of handlers) {
                    await fn(event);
                }
            },
        };

        class MockModal {
            constructor(el) {
                this.el = el;
            }
            show() {
                if (!modalStates[this.el.id]) modalStates[this.el.id] = { shown: 0, hidden: 0 };
                modalStates[this.el.id].shown += 1;
            }
            hide() {
                if (!modalStates[this.el.id]) modalStates[this.el.id] = { shown: 0, hidden: 0 };
                modalStates[this.el.id].hidden += 1;
            }
            static getOrCreateInstance(el) {
                return new MockModal(el);
            }
        }

        global.bootstrap = { Modal: MockModal };
        const sessionStore = Object.assign({}, options.sessionStorage || {});
        global.window = {
            bootstrap: global.bootstrap,
            sessionStorage: {
                getItem: (k) => (Object.prototype.hasOwnProperty.call(sessionStore, k) ? sessionStore[k] : null),
                setItem: (k, v) => { sessionStore[k] = String(v); },
                removeItem: (k) => { delete sessionStore[k]; },
            },
            navigator: {
                clipboard: {
                    writeText: async (text) => {
                        clipboardWrites.push(text);
                    },
                },
            },
            location: {
                search: options.search || '',
                reload: () => {
                    reloaded = true;
                },
            },
            openTermsAcceptanceModal: (cb) => {
                termsModalOpenedWith = cb;
                return true;
            },
        };
    }

    beforeEach(() => {
        originalDocument = global.document;
        originalWindow = global.window;
        originalFetch = global.fetch;
        originalBootstrap = global.bootstrap;
        originalNavigator = global.navigator;
    });

    afterEach(() => {
        global.document = originalDocument;
        global.window = originalWindow;
        global.fetch = originalFetch;
        global.bootstrap = originalBootstrap;
        global.navigator = originalNavigator;
    });

    test('BEP-20 checkbox gates address, QR code, and copy button until checked', async () => {
        buildEnv();
        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    reused: false,
                    order_id: 12,
                    amount: '30.00',
                    currency: 'USD',
                    address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                    qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                    expires_at_display: 'Nov 28, 2026 10:00',
                    already_claimed: false,
                    claim_url: '/wallet/topup/12/claim/',
                }),
            };
        };

        studentWallet.initStudentWallet(global.document, global.window);
        elements.topupAmountInput.value = '30.00';
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });

        assert.strictEqual(fetchCalls.length, 1);
        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupModalDialog.classList.contains('modal-topup-wide'), true);
        assert.strictEqual(elements.topupOrderAmountDisplay.textContent, '$30.00 USD');
        assert.strictEqual(elements.topupOrderUsdtDisplay.textContent, '30.00 USDT (BEP-20)');

        // Before BEP-20 checkbox is toggled: blurred preview visible with overlay, copy & claim disabled
        assert.strictEqual(elements.bep20AckCheckbox.checked, false);
        assert.strictEqual(elements.topupDepositDetails.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
            true
        );
        assert.strictEqual(
            elements.topupQrPreview.classList.contains('topup-deposit-blurred'),
            true
        );
        assert.strictEqual(elements.topupDepositPreview.getAttribute('aria-hidden'), 'true');
        assert.strictEqual(elements.topupDepositLockOverlay.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupQrLockOverlay.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.topupDepositAddressText.value,
            '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed'
        );
        assert.strictEqual(
            elements.topupQrImg.src,
            'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4='
        );
        assert.strictEqual(elements.topupDepositAddressText.tabIndex, -1);
        assert.strictEqual(elements.copyTopupAddressBtn.disabled, true);
        assert.strictEqual(elements.showClaimFormBtn.disabled, true);

        await elements.copyTopupAddressBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(clipboardWrites.length, 0);
        await elements.showClaimFormBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.topupClaimForm.classList.contains('d-none'), true);

        // Check BEP-20 acknowledgment checkbox: unblurs preview, removes overlay, enables copy & claim
        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });

        assert.strictEqual(
            elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
            false
        );
        assert.strictEqual(
            elements.topupQrPreview.classList.contains('topup-deposit-blurred'),
            false
        );
        assert.strictEqual(elements.topupDepositPreview.getAttribute('aria-hidden'), 'false');
        assert.strictEqual(elements.topupDepositLockOverlay.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupQrLockOverlay.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupDepositAddressText.tabIndex, 0);
        assert.strictEqual(elements.copyTopupAddressBtn.disabled, false);
        assert.strictEqual(elements.showClaimFormBtn.disabled, false);

        await elements.copyTopupAddressBtn.dispatchEvent({ type: 'click' });
        assert.deepStrictEqual(clipboardWrites, ['0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed']);
        assert.strictEqual(elements.copyTopupAddressBtn._spanChild.textContent, 'Copied!');

        // Unchecking re-blurs preview, restores overlay, and re-disables copy & claim
        elements.bep20AckCheckbox.checked = false;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        assert.strictEqual(
            elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
            true
        );
        assert.strictEqual(elements.topupDepositLockOverlay.classList.contains('d-none'), false);
        assert.strictEqual(elements.copyTopupAddressBtn.disabled, true);
        assert.strictEqual(elements.showClaimFormBtn.disabled, true);
    });

    test('reused order displays actual backend order amount and minimum validation blocks low amounts', async () => {
        buildEnv();
        global.fetch = async (url) => {
            fetchCalls.push({ url });
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    reused: true,
                    order_id: 77,
                    amount: '25.00',
                    currency: 'USD',
                    address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                    qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                    expires_at_display: 'Nov 28, 2026 10:00',
                    already_claimed: false,
                    claim_url: '/wallet/topup/77/claim/',
                }),
            };
        };

        studentWallet.initStudentWallet(global.document, global.window);

        // Client-side minimum check blocks < $20.00
        elements.topupAmountInput.value = '10.00';
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(fetchCalls.length, 0);
        assert.strictEqual(elements.topupErrorAlert.classList.contains('d-none'), false);
        assert.ok(elements.topupErrorAlert.textContent.includes('20.00'));

        // Student enters 50.00, backend reuses existing 25.00 order -> UI shows $25.00 USD
        elements.topupAmountInput.value = '50.00';
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(fetchCalls.length, 1);
        assert.strictEqual(elements.topupOrderAmountDisplay.textContent, '$25.00 USD');
        assert.strictEqual(elements.topupOrderReusedNote.classList.contains('d-none'), false);
    });

    test('terms gate intercepts unaccepted initiation and resumes after acceptance', async () => {
        buildEnv({ termsRequired: 'true', termsAccepted: 'false' });
        global.fetch = async (url) => {
            fetchCalls.push({ url });
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    reused: false,
                    order_id: 91,
                    amount: '20.00',
                    currency: 'USD',
                    address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                    qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                    expires_at_display: 'Nov 28, 2026 10:00',
                    already_claimed: false,
                    claim_url: '/wallet/topup/91/claim/',
                }),
            };
        };

        studentWallet.initStudentWallet(global.document, global.window);
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });

        assert.strictEqual(fetchCalls.length, 0);
        assert.strictEqual(modalStates.topUpModal.hidden, 1);
        assert.strictEqual(typeof termsModalOpenedWith, 'function');

        // Simulate terms modal acceptance callback resuming top-up initiation
        elements.topUpModal.dataset.termsAccepted = 'true';
        await termsModalOpenedWith();
        assert.strictEqual(fetchCalls.length, 1);
        assert.strictEqual(modalStates.topUpModal.shown, 1);
        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), false);
    });

    test('I Have Paid flow submits claim and displays confirmation state', async () => {
        buildEnv();
        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            if (url === '/wallet/topup/initiate/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        reused: false,
                        order_id: 55,
                        amount: '40.00',
                        currency: 'USD',
                        address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                        qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                        expires_at_display: 'Nov 28, 2026 10:00',
                        already_claimed: false,
                        claim_url: '/wallet/topup/55/claim/',
                    }),
                };
            }
            if (url === '/wallet/topup/55/claim/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        order_id: 55,
                        claimed_txhash: '0xclaim789',
                        message:
                            'Your payment claim has been submitted. The teacher will verify the deposit and credit your account shortly.',
                    }),
                };
            }
            throw new Error(`Unexpected URL ${url}`);
        };

        studentWallet.initStudentWallet(global.document, global.window);
        elements.topupAmountInput.value = '40.00';
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });

        assert.strictEqual(elements.showClaimFormBtn.disabled, true);
        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        assert.strictEqual(elements.showClaimFormBtn.disabled, false);

        await elements.showClaimFormBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.topupClaimForm.classList.contains('d-none'), false);

        elements.claimTxhashInput.value = '0xclaim789';
        elements.claimPaidAtInput.value = '2026-11-27T10:00';
        await elements.topupClaimForm.dispatchEvent({ type: 'submit' });

        assert.strictEqual(fetchCalls.length, 2);
        assert.strictEqual(fetchCalls[1].url, '/wallet/topup/55/claim/');
        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupStepConfirmed.classList.contains('d-none'), false);
        assert.ok(
            elements.topupClaimConfirmationMsg.textContent.includes(
                'Your payment claim has been submitted.'
            )
        );
    });

    test('?topup=1 auto-opens modal and already-claimed active order renders confirmed view', async () => {
        buildEnv({
            search: '?topup=1',
            activeOrder: {
                order_id: 88,
                amount: '50.00',
                currency: 'USD',
                expires_at_display: 'Nov 28, 2026 10:00',
                already_claimed: true,
                claimed_txhash: '0xexistingclaim',
                claim_url: '/wallet/topup/88/claim/',
            },
        });

        studentWallet.initStudentWallet(global.document, global.window);
        assert.strictEqual(modalStates.topUpModal.shown, 1);
        assert.strictEqual(elements.topupStepConfirmed.classList.contains('d-none'), false);
        assert.ok(elements.topupClaimConfirmationMeta.textContent.includes('0xexistingclaim'));
        assert.strictEqual(reloaded, false);
    });

    test('?topup=1 with unaccepted terms opens terms modal first and reveals top-up modal on accept', async () => {
        buildEnv({
            search: '?topup=1',
            termsRequired: 'true',
            termsAccepted: 'false',
        });

        studentWallet.initStudentWallet(global.document, global.window);
        assert.strictEqual(modalStates.topUpModal.shown, 0);
        assert.strictEqual(typeof termsModalOpenedWith, 'function');

        await termsModalOpenedWith();
        assert.strictEqual(elements.topUpModal.dataset.termsAccepted, 'true');
        assert.strictEqual(modalStates.topUpModal.shown, 1);
    });

    test('Return-to-Booking funnel persists sessionStorage, ignores unsafe next, and transitions banner CTA on wallet_balance_updated', async () => {
        // 1. Unsafe next URL is ignored
        buildEnv({
            search: '?topup=1&next=https%3A%2F%2Fevil.example%2Fphish',
        });
        studentWallet.initStudentWallet(global.document, global.window);
        assert.strictEqual(elements.returnToBookingBanner.classList.contains('d-none'), true);
        assert.strictEqual(global.window.sessionStorage.getItem('tutor:returnToBooking'), null);

        // 2. Valid booking return context with required_amount in sessionStorage
        buildEnv({
            search: '?topup=1&next=%2Fdashboard%2Fstudent%2Fbooking%2F&lesson_option=regular_50&week_start=2026-12-15',
            sessionStorage: {
                'tutor:returnToBooking': JSON.stringify({
                    next: '/dashboard/student/booking/',
                    lesson_option: 'regular_50',
                    week_start: '2026-12-15',
                    required_amount: '40.00',
                }),
            },
        });
        studentWallet.initStudentWallet(global.document, global.window);

        assert.strictEqual(elements.returnToBookingBanner.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.returnToBookingCta.getAttribute('href'),
            '/dashboard/student/booking/?lesson_option=regular_50&week_start=2026-12-15'
        );
        assert.strictEqual(elements.returnToBookingCta.textContent, 'Back to Booking');

        // Balance update still below required_amount ($15.00 < $40.00) -> stays Back to Booking
        await global.document.dispatchEvent({
            type: 'tutor:wallet:updated',
            detail: { available_balance: '15.00' },
        });
        assert.strictEqual(elements.returnToBookingCta.textContent, 'Back to Booking');

        // Balance update covers required_amount ($40.00 >= $40.00) -> transitions to Continue to Booking →
        await global.document.dispatchEvent({
            type: 'tutor:wallet:updated',
            detail: { available_balance: '40.00' },
        });
        assert.strictEqual(elements.returnToBookingCta.textContent, 'Continue to Booking \u2192');
        assert.strictEqual(elements.returnToBookingCta.classList.contains('btn-primary'), true);

        // 3. Reloading /wallet/ without query params restores banner from sessionStorage
        const persistedRaw = global.window.sessionStorage.getItem('tutor:returnToBooking');
        assert.ok(persistedRaw);
        buildEnv({
            search: '',
            sessionStorage: { 'tutor:returnToBooking': persistedRaw },
        });
        studentWallet.initStudentWallet(global.document, global.window);
        assert.strictEqual(elements.returnToBookingBanner.classList.contains('d-none'), false);
        assert.strictEqual(
            elements.returnToBookingCta.getAttribute('href'),
            '/dashboard/student/booking/?lesson_option=regular_50&week_start=2026-12-15'
        );
    });

    test('?topup=1 preloads WALLET_TOPUP, SINGLE_LESSON_TOPUP, PACKAGE_CHECKOUT, and <$20 orders via GET /wallet/orders/<id>/instructions/ and unblurs on BEP-20 ack', async () => {
        const depositAddr = '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed';
        const qrUri = 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=';
        const cases = [
            {
                order_id: 701,
                order_purpose: 'WALLET_TOPUP',
                amount: '25.00',
            },
            {
                order_id: 702,
                order_purpose: 'SINGLE_LESSON_TOPUP',
                target_lesson_option: 'regular_25',
                amount: '5.00',
            },
            {
                order_id: 703,
                order_purpose: 'PACKAGE_CHECKOUT',
                target_offer_id: 12,
                amount: '12.00',
            },
            {
                order_id: 704,
                order_purpose: 'WALLET_TOPUP',
                amount: '10.00',
            },
        ];

        for (const c of cases) {
            buildEnv({
                search: '?topup=1',
                activeOrder: {
                    order_id: c.order_id,
                    order_status: 'PENDING',
                    order_purpose: c.order_purpose,
                    target_lesson_option: c.target_lesson_option || '',
                    target_offer_id: c.target_offer_id || null,
                    amount: c.amount,
                    currency: 'USD',
                    expires_at_display: 'Dec 10, 2026 10:00',
                    already_claimed: false,
                    claim_url: `/wallet/topup/${c.order_id}/claim/`,
                    cancel_url: `/wallet/topup/${c.order_id}/cancel/`,
                    instructions_url: `/wallet/orders/${c.order_id}/instructions/`,
                },
            });

            global.fetch = async (url, opts) => {
                fetchCalls.push({ url, opts });
                if (url === `/wallet/orders/${c.order_id}/instructions/`) {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            order_id: c.order_id,
                            order_status: 'PENDING',
                            order_purpose: c.order_purpose,
                            amount: c.amount,
                            currency: 'USD',
                            address: depositAddr,
                            qr_data_uri: qrUri,
                            claim_url: `/wallet/topup/${c.order_id}/claim/`,
                            cancel_url: `/wallet/topup/${c.order_id}/cancel/`,
                            instructions_url: `/wallet/orders/${c.order_id}/instructions/`,
                        }),
                    };
                }
                throw new Error(`Unexpected URL ${url}`);
            };

            studentWallet.initStudentWallet(global.document, global.window);
            await new Promise((r) => setTimeout(r, 0));

            assert.strictEqual(modalStates.topUpModal.shown, 1);
            assert.strictEqual(fetchCalls.length, 1);
            assert.strictEqual(fetchCalls[0].url, `/wallet/orders/${c.order_id}/instructions/`);
            assert.strictEqual((fetchCalls[0].opts && fetchCalls[0].opts.method) || 'GET', 'GET');
            assert.strictEqual(elements.topupDepositAddressText.value, depositAddr);
            assert.strictEqual(elements.topupQrImg.src, qrUri);
            assert.strictEqual(
                elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
                true
            );

            elements.bep20AckCheckbox.checked = true;
            await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
            assert.strictEqual(
                elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
                false
            );
            assert.strictEqual(
                elements.topupQrPreview.classList.contains('topup-deposit-blurred'),
                false
            );
            assert.strictEqual(elements.topupDepositPreview.getAttribute('aria-hidden'), 'false');
            assert.strictEqual(elements.copyTopupAddressBtn.disabled, false);
        }
    });

    test('restoreOrderState resumes Step 2 directly for active unclaimed PENDING order and Change amount returns to Step 1', async () => {
        buildEnv({
            activeOrder: {
                order_id: 66,
                order_status: 'PENDING',
                amount: '25.00',
                currency: 'USD',
                expires_at_display: 'Nov 28, 2026 10:00',
                already_claimed: false,
                claimed_txhash: '',
                claim_url: '/wallet/topup/66/claim/',
                cancel_url: '/wallet/topup/66/cancel/',
            },
        });

        let initiateCount = 0;
        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            if (url === '/wallet/orders/66/instructions/' || url === '/wallet/topup/initiate/') {
                initiateCount += 1;
                if (url === '/wallet/orders/66/instructions/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            reused: true,
                            order_id: 66,
                            order_status: 'PENDING',
                            amount: '25.00',
                            currency: 'USD',
                            address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                            qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                            expires_at_display: 'Nov 28, 2026 10:00',
                            already_claimed: false,
                            claim_url: '/wallet/topup/66/claim/',
                            cancel_url: '/wallet/topup/66/cancel/',
                        }),
                    };
                }
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        reused: false,
                        order_id: 67,
                        order_status: 'PENDING',
                        amount: '50.00',
                        currency: 'USD',
                        address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                        qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                        expires_at_display: 'Nov 28, 2026 11:00',
                        already_claimed: false,
                        claim_url: '/wallet/topup/67/claim/',
                        cancel_url: '/wallet/topup/67/cancel/',
                    }),
                };
            }
            if (url === '/wallet/topup/66/cancel/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        order_id: 66,
                        status: 'CANCELLED',
                    }),
                };
            }
            throw new Error(`Unexpected URL ${url}`);
        };

        studentWallet.initStudentWallet(global.document, global.window);
        await new Promise((r) => setTimeout(r, 0));

        // Resumed directly in Step 2 (deposit instructions) with Change amount retained
        assert.strictEqual(elements.topupStepAmount.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupOrderLabel.textContent, '#66');
        assert.strictEqual(elements.topupOrderAmountDisplay.textContent, '$25.00 USD');
        assert.strictEqual(elements.changeTopupAmountBtn.classList.contains('d-none'), false);

        // Check BEP-20 checkbox first to verify Change amount resets it cleanly
        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });

        await elements.changeTopupAmountBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(fetchCalls.length, 2);
        assert.strictEqual(fetchCalls[1].url, '/wallet/topup/66/cancel/');
        assert.strictEqual(elements.topupStepAmount.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), true);
        assert.strictEqual(elements.bep20AckCheckbox.checked, false);
        assert.strictEqual(elements.topupDepositAddressText.value, '');
        assert.strictEqual(elements.topupQrImg.src, '');
        assert.strictEqual(elements.topupActiveOrderData.textContent, '');

        // Now submitting a lower/new amount validates normally and creates a fresh order
        elements.topupAmountInput.value = '50.00';
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(fetchCalls.length, 3);
        assert.strictEqual(elements.topupOrderAmountDisplay.textContent, '$50.00 USD');
        assert.strictEqual(elements.topupOrderLabel.textContent, '#67');
    });

    test('refund modal validates over-withdrawal client-side and submits valid Stage 1 request', async () => {
        buildEnv();
        const refundModal = new MockEl('DIV', 'refundModal');
        refundModal.dataset.requestUrl = '/wallet/payouts/request/';
        refundModal.dataset.availableBalance = '50.00';
        refundModal.dataset.currency = 'USD';
        refundModal.dataset.isFrozen = 'false';

        const refundErrorAlert = new MockEl('DIV', 'refundErrorAlert');
        refundErrorAlert.classList.add('d-none');
        const refundStepForm = new MockEl('DIV', 'refundStepForm');
        const refundStepSubmitted = new MockEl('DIV', 'refundStepSubmitted');
        refundStepSubmitted.classList.add('d-none');
        const refundRequestForm = new MockEl('FORM', 'refundRequestForm');
        const refundAmountInput = new MockEl('INPUT', 'refundAmountInput');
        const refundDestinationInput = new MockEl('INPUT', 'refundDestinationInput');
        const refundNotesInput = new MockEl('INPUT', 'refundNotesInput');
        const submitRefundRequestBtn = new MockEl('BUTTON', 'submitRefundRequestBtn');
        const refundConfirmationNotice = new MockEl('P', 'refundConfirmationNotice');
        const refundSubmittedMeta = new MockEl('DIV', 'refundSubmittedMeta');
        const studentPayoutsContainer = new MockEl('SECTION', 'studentPayoutsContainer');
        const walletRefundsBadge = new MockEl('SPAN', 'walletRefundsBadge');
        walletRefundsBadge.classList.add('d-none');

        Object.assign(elements, {
            refundModal,
            refundErrorAlert,
            refundStepForm,
            refundStepSubmitted,
            refundRequestForm,
            refundAmountInput,
            refundDestinationInput,
            refundNotesInput,
            submitRefundRequestBtn,
            refundConfirmationNotice,
            refundSubmittedMeta,
            studentPayoutsContainer,
            walletRefundsBadge,
        });

        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    payout_id: 91,
                    status: 'PENDING_CONFIRMATION',
                    amount_gross: '25.00',
                    currency: 'USD',
                    message: 'We have sent a confirmation link to your email. You must confirm this request within 24 hours.',
                    payouts_html: '<div id="payout-91">Pending</div>',
                    active_payouts_count: 1,
                }),
            };
        };

        studentWallet.initStudentWallet(global.document, global.window);

        // Over-withdrawal blocked client-side without fetch
        refundAmountInput.value = '75.00';
        refundDestinationInput.value = '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed';
        await refundRequestForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(fetchCalls.length, 0);
        assert.strictEqual(refundErrorAlert.classList.contains('d-none'), false);
        assert.match(refundErrorAlert.textContent, /cannot exceed/i);

        // Valid submission posts to Stage 1 endpoint, shows 24h notice, and reveals Refunds tab badge
        refundAmountInput.value = '25.00';
        refundNotesInput.value = 'Returning unused credit';
        await refundRequestForm.dispatchEvent({ type: 'submit' });

        assert.strictEqual(fetchCalls.length, 1);
        assert.strictEqual(fetchCalls[0].url, '/wallet/payouts/request/');
        assert.strictEqual(refundStepForm.classList.contains('d-none'), true);
        assert.strictEqual(refundStepSubmitted.classList.contains('d-none'), false);
        assert.match(refundConfirmationNotice.textContent, /24 hours/);
        assert.strictEqual(studentPayoutsContainer.innerHTML, '<div id="payout-91">Pending</div>');
        assert.strictEqual(walletRefundsBadge.textContent, '1');
        assert.strictEqual(walletRefundsBadge.classList.contains('d-none'), false);
    });

    test('payout cancellation updates balances and handles 409 conflict', async () => {
        buildEnv();
        const studentPayoutsContainer = new MockEl('SECTION', 'studentPayoutsContainer');
        const studentPayoutsAlert = new MockEl('DIV', 'studentPayoutsAlert');
        studentPayoutsAlert.classList.add('d-none');
        const walletAvailableBalanceValue = new MockEl('DIV', 'walletAvailableBalanceValue');
        walletAvailableBalanceValue.textContent = '$25.00';
        const walletReservedBalanceValue = new MockEl('DIV', 'walletReservedBalanceValue');
        walletReservedBalanceValue.textContent = '$25.00';
        const walletSettledBalanceValue = new MockEl('DIV', 'walletSettledBalanceValue');
        walletSettledBalanceValue.textContent = '$50.00';

        Object.assign(elements, {
            studentPayoutsContainer,
            studentPayoutsAlert,
            walletAvailableBalanceValue,
            walletReservedBalanceValue,
            walletSettledBalanceValue,
        });

        let shouldConflict = false;
        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            if (shouldConflict) {
                return {
                    ok: false,
                    status: 409,
                    json: async () => ({
                        success: false,
                        error: "Cannot cancel payout in 'PROCESSING' status.",
                    }),
                };
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    payout_id: 91,
                    status: 'CANCELLED',
                    message: 'Refund request #91 cancelled and $25.00 USD released back to your available balance.',
                    available_balance: '50.00',
                    reserved_balance: '0.00',
                    settled_balance: '50.00',
                    payouts_html: '<div id="payout-91">Cancelled</div>',
                }),
            };
        };

        studentWallet.initStudentWallet(global.document, global.window);

        const cancelForm = new MockEl('FORM', 'cancelForm91');
        cancelForm.classList.add('student-payout-cancel-form');
        cancelForm.setAttribute('action', '/wallet/payouts/91/cancel/');
        const cancelBtn = new MockEl('BUTTON');
        cancelForm.querySelector = () => cancelBtn;

        await studentPayoutsContainer.dispatchEvent({ type: 'submit', target: cancelForm });
        assert.strictEqual(fetchCalls.length, 1);
        assert.strictEqual(fetchCalls[0].url, '/wallet/payouts/91/cancel/');
        assert.strictEqual(walletAvailableBalanceValue.textContent, '$50.00');
        assert.strictEqual(walletReservedBalanceValue.textContent, '$0.00');
        assert.strictEqual(studentPayoutsAlert.classList.contains('alert-success'), true);

        shouldConflict = true;
        await studentPayoutsContainer.dispatchEvent({ type: 'submit', target: cancelForm });
        assert.strictEqual(studentPayoutsAlert.classList.contains('alert-danger'), true);
        assert.match(studentPayoutsAlert.textContent, /PROCESSING/);
    });

    async function withMockIntervals(fn) {
        const scheduledIntervals = [];
        const clearedIntervals = [];
        const origSetInterval = global.setInterval;
        const origClearInterval = global.clearInterval;
        global.setInterval = (cb, ms) => {
            const handle = { id: scheduledIntervals.length + 1, fn: cb, ms };
            scheduledIntervals.push(handle);
            return handle;
        };
        global.clearInterval = (handle) => {
            if (handle) clearedIntervals.push(handle.id);
        };
        try {
            await fn({ scheduledIntervals, clearedIntervals });
        } finally {
            global.setInterval = origSetInterval;
            global.clearInterval = origClearInterval;
        }
    }

    test('ingestion_enabled=true validates 42-char address client-side, polls TXID status, and clears timer on COMPLETED', async () => {
        buildEnv({ ingestionEnabled: true });
        const validTx = '0x' + 'a'.repeat(64);
        let pollCalls = 0;

        await withMockIntervals(async ({ scheduledIntervals, clearedIntervals }) => {
            global.fetch = async (url, opts) => {
                fetchCalls.push({ url, opts });
                if (url === '/wallet/topup/initiate/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            reused: false,
                            order_id: 101,
                            order_status: 'PENDING',
                            amount: '25.00',
                            currency: 'USD',
                            address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                            qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                            expires_at_display: 'Dec 02, 2026 10:00',
                            already_claimed: false,
                            ingestion_enabled: true,
                            txid_submit_url: '/wallet/topup/101/submit-txid/',
                            claim_url: '/wallet/topup/101/claim/',
                            cancel_url: '/wallet/topup/101/cancel/',
                            attempts_remaining: 5,
                        }),
                    };
                }
                if (url === '/wallet/topup/101/submit-txid/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            payment_id: 501,
                            order_id: 101,
                            payment_status: 'PENDING_VERIFICATION',
                            status: 'PENDING_VERIFICATION',
                            txhash: validTx,
                            poll_url: '/wallet/topup/payments/501/status/',
                            attempts_remaining: 4,
                            message: 'Verifying your transaction on BNB Smart Chain (BEP-20)...',
                            error_message: '',
                        }),
                    };
                }
                if (url === '/wallet/topup/payments/501/status/') {
                    pollCalls += 1;
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            payment_id: 501,
                            order_id: 101,
                            payment_status: 'COMPLETED',
                            status: 'COMPLETED',
                            txhash: validTx,
                            net_amount: '25.00',
                            currency: 'USD',
                            attempts_remaining: 4,
                            message: 'Deposit verified! $25.00 USD has been credited to your wallet.',
                            error_message: '',
                        }),
                    };
                }
                throw new Error(`Unexpected URL ${url}`);
            };

            studentWallet.initStudentWallet(global.document, global.window);
            await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });

            assert.strictEqual(elements.topupExactOrderAmountNote.textContent, '$25.00 USD');
            assert.strictEqual(elements.topupAttemptsRemainingBadge.classList.contains('d-none'), true);
            assert.strictEqual(elements.txidInput.disabled, true);
            assert.strictEqual(elements.submitTxidBtn.disabled, true);
            assert.strictEqual(elements.showManualClaimFallbackBtn.disabled, true);

            elements.bep20AckCheckbox.checked = true;
            await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
            assert.strictEqual(elements.txidInput.disabled, false);
            assert.strictEqual(elements.submitTxidBtn.disabled, false);
            assert.strictEqual(elements.showManualClaimFallbackBtn.disabled, false);

            // 42-char wallet address shows client hint without calling fetch
            elements.txidInput.value = '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed';
            await elements.topupTxidForm.dispatchEvent({ type: 'submit' });
            assert.strictEqual(fetchCalls.length, 1);
            assert.strictEqual(elements.txidValidationHint.classList.contains('d-none'), false);
            assert.match(elements.txidValidationHint.textContent, /wallet address/i);

            // BscScan URL extracts hash, submits, enters verifying state, starts polling
            elements.txidInput.value = `https://bscscan.com/tx/${validTx.toUpperCase().replace('0X', '0x')}?tab=logs`;
            await elements.topupTxidForm.dispatchEvent({ type: 'submit' });
            assert.strictEqual(fetchCalls.length, 2);
            assert.ok(fetchCalls[1].opts.body.includes(encodeURIComponent(validTx)));
            assert.strictEqual(elements.topupStepVerifying.classList.contains('d-none'), false);
            assert.strictEqual(scheduledIntervals.length, 1);

            // Trigger poll tick -> COMPLETED stops interval and renders confirmed state
            await scheduledIntervals[0].fn();
            assert.strictEqual(pollCalls, 1);
            assert.deepStrictEqual(clearedIntervals, [1]);
            assert.strictEqual(elements.topupStepConfirmed.classList.contains('d-none'), false);
            assert.match(elements.topupClaimConfirmationMsg.textContent, /\$25\.00 USD/);
        });
    });

    test('tutor:topup:updated WebSocket event updates active verifying modal to NEEDS_REVIEW and clears polling', async () => {
        const validTx = '0x' + 'b'.repeat(64);
        buildEnv({
            ingestionEnabled: true,
            activeOrder: {
                order_id: 202,
                order_status: 'PENDING',
                amount: '30.00',
                currency: 'USD',
                already_claimed: false,
                ingestion_enabled: true,
                payment_id: 601,
                payment_status: 'PENDING_VERIFICATION',
                txhash: validTx,
                poll_url: '/wallet/topup/payments/601/status/',
                txid_submit_url: '/wallet/topup/202/submit-txid/',
                attempts_remaining: 4,
            },
        });

        await withMockIntervals(async ({ scheduledIntervals, clearedIntervals }) => {
            global.fetch = async (url) => {
                fetchCalls.push({ url });
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        payment_id: 601,
                        order_id: 202,
                        payment_status: 'NEEDS_REVIEW',
                        status: 'NEEDS_REVIEW',
                        txhash: validTx,
                        attempts_remaining: 4,
                        message: 'Your first crypto deposit has been verified on-chain and queued for teacher review.',
                        error_message: '',
                    }),
                };
            };

            studentWallet.initStudentWallet(global.document, global.window);
            // Must NOT start polling while modal is still closed on initial page load
            assert.strictEqual(scheduledIntervals.length, 0);

            await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });
            assert.strictEqual(elements.topupStepVerifying.classList.contains('d-none'), false);
            assert.strictEqual(scheduledIntervals.length, 1);

            await global.document.dispatchEvent({
                type: 'tutor:topup:updated',
                detail: {
                    type: 'topup_status_updated',
                    payment_id: 601,
                    order_id: 202,
                    status: 'NEEDS_REVIEW',
                    review_reason: 'first_deposit',
                },
            });

            assert.deepStrictEqual(clearedIntervals, [1]);
            assert.strictEqual(elements.topupVerifyingSpinner.classList.contains('d-none'), true);
            assert.strictEqual(elements.topupVerifyingIcon.classList.contains('d-none'), false);
            assert.match(elements.topupVerifyingTitle.textContent, /Review/i);
            assert.match(elements.topupVerifyingMessage.textContent, /teacher review/i);

            // Closing modal clears any interval safely
            await elements.topUpModal.dispatchEvent({ type: 'hidden.bs.modal' });
        });
    });

    test('FAILED status displays error and attempts remaining, allows retry, and manual fallback reveals claim form', async () => {
        const failedTx = '0x' + 'c'.repeat(64);
        buildEnv({
            ingestionEnabled: true,
            activeOrder: {
                order_id: 303,
                order_status: 'PENDING',
                amount: '40.00',
                currency: 'USD',
                address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                expires_at_display: 'Dec 02, 2026 10:00',
                already_claimed: false,
                ingestion_enabled: true,
                payment_id: 701,
                payment_status: 'FAILED',
                txhash: failedTx,
                poll_url: '/wallet/topup/payments/701/status/',
                txid_submit_url: '/wallet/topup/303/submit-txid/',
                claim_url: '/wallet/topup/303/claim/',
                cancel_url: '/wallet/topup/303/cancel/',
                attempts_remaining: 3,
                error_message: 'This transaction reverted on-chain and failed.',
            },
        });

        studentWallet.initStudentWallet(global.document, global.window);
        await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });

        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupErrorAlert.classList.contains('d-none'), false);
        assert.match(elements.topupErrorAlert.textContent, /reverted on-chain/i);
        assert.strictEqual(elements.topupAttemptsRemainingBadge.classList.contains('d-none'), false);
        assert.match(elements.topupAttemptsRemainingBadge.textContent, /3 attempts remaining/);

        // Manual claim fallback toggle reveals Phase 1 claim form
        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        await elements.showManualClaimFallbackBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.topupClaimForm.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupTxidSection.classList.contains('d-none'), true);

        await elements.backToTxidFormBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.topupClaimForm.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupTxidSection.classList.contains('d-none'), false);
    });

    test('Submit Late TXID trigger clears prior polling, hides deposit preview, and posts to late endpoint', async () => {
        const lateBtn = new MockEl('BUTTON');
        lateBtn.dataset.orderPayloadId = 'lateOrderData-404';
        const lateScript = new MockEl('SCRIPT', 'lateOrderData-404');
        lateScript.textContent = JSON.stringify({
            order_id: 404,
            order_status: 'EXPIRED',
            amount: '25.00',
            currency: 'USD',
            expires_at_display: 'Nov 29, 2026 10:00',
            already_claimed: false,
            ingestion_enabled: true,
            payment_id: null,
            payment_status: null,
            txhash: '',
            poll_url: '',
            txid_submit_url: '/wallet/topup/404/submit-late-txid/',
            attempts_remaining: 5,
            error_message: '',
        });

        buildEnv({
            ingestionEnabled: true,
            querySelectorAllMap: {
                '.late-txid-trigger-btn': [lateBtn],
            },
        });
        elements['lateOrderData-404'] = lateScript;

        const lateTx = '0x' + 'd'.repeat(64);
        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    payment_id: 801,
                    order_id: 404,
                    payment_status: 'PENDING_VERIFICATION',
                    status: 'PENDING_VERIFICATION',
                    txhash: lateTx,
                    poll_url: '/wallet/topup/payments/801/status/',
                    attempts_remaining: 4,
                    message: 'Verifying your transaction on BNB Smart Chain (BEP-20)...',
                    error_message: '',
                }),
            };
        };

        const controller = studentWallet.initStudentWallet(global.document, global.window);
        await lateBtn.dispatchEvent({ type: 'click' });
        await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });

        assert.strictEqual(modalStates.topUpModal.shown, 1);
        assert.strictEqual(elements.topupModalDialog.classList.contains('modal-topup-wide'), false);
        assert.strictEqual(elements.topupDepositDetails.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupQrAmountSurface.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupStep2Grid.classList.contains('topup-step2-grid-single'), true);
        assert.strictEqual(elements.txidInput.disabled, false);
        assert.strictEqual(elements.submitTxidBtn.disabled, false);

        elements.txidInput.value = lateTx;
        await elements.topupTxidForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(fetchCalls.length, 1);
        assert.strictEqual(fetchCalls[0].url, '/wallet/topup/404/submit-late-txid/');
        assert.strictEqual(elements.topupStepVerifying.classList.contains('d-none'), false);

        // Clean up polling interval on modal close, then reopen normally via Add Funds -> resets to amount step
        await elements.topUpModal.dispatchEvent({ type: 'hidden.bs.modal' });
        controller.stopPolling();

        await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });
        assert.strictEqual(elements.topupStepAmount.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupStepVerifying.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), true);
    });

    test('BEP-20 checkbox toggles QR/address reveal on fresh order and fetches instructions on FAILED reopen', async () => {
        const failedTx = '0x' + 'e'.repeat(64);
        const depositAddr = '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed';
        const qrUri = 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=';

        // Case A: Reopen active FAILED order from topupActiveOrderData (which omits address/QR in SSR HTML)
        buildEnv({
            ingestionEnabled: true,
            activeOrder: {
                order_id: 505,
                order_status: 'PENDING',
                amount: '30.00',
                currency: 'USD',
                already_claimed: false,
                ingestion_enabled: true,
                payment_id: 901,
                payment_status: 'FAILED',
                txhash: failedTx,
                poll_url: '/wallet/topup/payments/901/status/',
                txid_submit_url: '/wallet/topup/505/submit-txid/',
                claim_url: '/wallet/topup/505/claim/',
                cancel_url: '/wallet/topup/505/cancel/',
                attempts_remaining: 4,
                error_message: 'Transaction verification failed.',
            },
        });

        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            if (url === '/wallet/orders/505/instructions/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        reused: true,
                        order_id: 505,
                        order_status: 'PENDING',
                        amount: '30.00',
                        currency: 'USD',
                        address: depositAddr,
                        qr_data_uri: qrUri,
                        expires_at_display: 'Dec 02, 2026 10:00',
                        already_claimed: false,
                        ingestion_enabled: true,
                        payment_id: 901,
                        payment_status: 'FAILED',
                        txhash: failedTx,
                        poll_url: '/wallet/topup/payments/901/status/',
                        txid_submit_url: '/wallet/topup/505/submit-txid/',
                        claim_url: '/wallet/topup/505/claim/',
                        cancel_url: '/wallet/topup/505/cancel/',
                        attempts_remaining: 4,
                        error_message: 'Transaction verification failed.',
                    }),
                };
            }
            if (url === '/wallet/topup/505/submit-txid/') {
                return {
                    ok: false,
                    status: 409,
                    json: async () => ({
                        success: false,
                        error: 'This top-up order has expired. Please use Submit Late TXID.',
                    }),
                };
            }
            throw new Error(`Unexpected URL ${url}`);
        };

        studentWallet.initStudentWallet(global.document, global.window);
        await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });
        // Allow async instruction fetch microtask to settle
        await new Promise((r) => setTimeout(r, 0));

        assert.strictEqual(fetchCalls.length, 1);
        assert.strictEqual(fetchCalls[0].url, '/wallet/orders/505/instructions/');
        assert.strictEqual(elements.topupDepositAddressText.value, depositAddr);
        assert.strictEqual(elements.topupQrImg.src, qrUri);

        // Initially unchecked -> QR blurred & overlay visible
        assert.strictEqual(elements.bep20AckCheckbox.checked, false);
        assert.strictEqual(
            elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
            true
        );
        assert.strictEqual(elements.topupDepositLockOverlay.classList.contains('d-none'), false);

        // Tick checkbox -> QR unblurs & overlay hides & TXID input unlocks
        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        assert.strictEqual(
            elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
            false
        );
        assert.strictEqual(elements.topupDepositLockOverlay.classList.contains('d-none'), true);
        assert.strictEqual(elements.txidInput.disabled, false);

        // 409 expired error displays safely via textContent
        elements.txidInput.value = '0x' + '1'.repeat(64);
        await elements.topupTxidForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(elements.topupErrorAlert.classList.contains('d-none'), false);
        assert.match(elements.topupErrorAlert.textContent, /expired.*Submit Late TXID/i);
    });

    test('PENDING_VERIFICATION restored without address never leaves BEP-20 checkbox checked while QR is blurred on FAILED', async () => {
        const tx = '0x' + 'f'.repeat(64);
        const depositAddr = '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed';
        const qrUri = 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=';

        buildEnv({
            ingestionEnabled: true,
            activeOrder: {
                order_id: 606,
                order_status: 'PENDING',
                amount: '25.00',
                currency: 'USD',
                already_claimed: false,
                ingestion_enabled: true,
                payment_id: 950,
                payment_status: 'PENDING_VERIFICATION',
                txhash: tx,
                poll_url: '/wallet/topup/payments/950/status/',
                txid_submit_url: '/wallet/topup/606/submit-txid/',
                attempts_remaining: 4,
            },
        });

        await withMockIntervals(async ({ scheduledIntervals }) => {
            global.fetch = async (url) => {
                fetchCalls.push({ url });
                if (url === '/wallet/topup/payments/950/status/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            payment_id: 950,
                            order_id: 606,
                            payment_status: 'FAILED',
                            status: 'FAILED',
                            txhash: tx,
                            attempts_remaining: 4,
                            error_message: 'Reverted on-chain.',
                        }),
                    };
                }
                if (url === '/wallet/orders/606/instructions/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            reused: true,
                            order_id: 606,
                            order_status: 'PENDING',
                            amount: '25.00',
                            currency: 'USD',
                            address: depositAddr,
                            qr_data_uri: qrUri,
                            already_claimed: false,
                            ingestion_enabled: true,
                            payment_id: 950,
                            payment_status: 'FAILED',
                            txhash: tx,
                            attempts_remaining: 4,
                            error_message: 'Reverted on-chain.',
                        }),
                    };
                }
                throw new Error(`Unexpected URL ${url}`);
            };

            studentWallet.initStudentWallet(global.document, global.window);
            await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });
            // Simulate checkbox having been ticked earlier
            elements.bep20AckCheckbox.checked = true;

            await scheduledIntervals[0].fn();
            await new Promise((r) => setTimeout(r, 0));

            assert.strictEqual(elements.topupDepositAddressText.value, depositAddr);
            assert.strictEqual(
                elements.bep20AckCheckbox.checked,
                !elements.topupDepositPreview.classList.contains('topup-deposit-blurred')
            );
            assert.strictEqual(elements.bep20AckCheckbox.checked, false);

            elements.bep20AckCheckbox.checked = true;
            await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
            assert.strictEqual(
                elements.topupDepositPreview.classList.contains('topup-deposit-blurred'),
                false
            );
            assert.strictEqual(elements.topupDepositLockOverlay.classList.contains('d-none'), true);
        });
    });

    test('quick-pick amount chips update amount input and one-click Copy works for exact order amount and deposit address', async () => {
        const chip20 = new MockEl('BUTTON');
        chip20.classList.add('topup-amount-chip');
        chip20.dataset.amount = '20.00';
        const chip50 = new MockEl('BUTTON');
        chip50.classList.add('topup-amount-chip');
        chip50.dataset.amount = '50.00';
        const chip100 = new MockEl('BUTTON');
        chip100.classList.add('topup-amount-chip');
        chip100.dataset.amount = '100.00';

        buildEnv({
            querySelectorAllMap: {
                '.topup-amount-chip': [chip20, chip50, chip100],
            },
        });
        global.fetch = async (url) => {
            fetchCalls.push({ url });
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    reused: false,
                    order_id: 701,
                    order_status: 'PENDING',
                    amount: '50.00',
                    currency: 'USD',
                    address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                    qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                    expires_at_display: 'Dec 05, 2026 10:00',
                    already_claimed: false,
                    claim_url: '/wallet/topup/701/claim/',
                    cancel_url: '/wallet/topup/701/cancel/',
                }),
            };
        };

        studentWallet.initStudentWallet(global.document, global.window);
        assert.strictEqual(chip20.classList.contains('active'), true);
        assert.strictEqual(chip50.classList.contains('active'), false);

        await chip50.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.topupAmountInput.value, '50.00');
        assert.strictEqual(chip50.classList.contains('active'), true);
        assert.strictEqual(chip20.classList.contains('active'), false);

        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(elements.topupOrderAmountDisplay.textContent, '$50.00 USD');

        // Copy exact order amount works immediately in Step 2 with Copied! feedback
        await elements.copyTopupAmountBtn.dispatchEvent({ type: 'click' });
        assert.deepStrictEqual(clipboardWrites, ['50.00']);
        assert.strictEqual(elements.copyTopupAmountBtn._spanChild.textContent, 'Copied!');

        // Resetting Step 2 restores "Copy amount" on amount button and "Copy" on address button
        await elements.changeTopupAmountBtn.dispatchEvent({ type: 'click' });
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });
        assert.strictEqual(elements.copyTopupAmountBtn._spanChild.textContent, 'Copy amount');
        assert.strictEqual(elements.copyTopupAddressBtn._spanChild.textContent, 'Copy');

        // Copy deposit address works after BEP-20 checkbox with Copied! feedback
        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        await elements.copyTopupAddressBtn.dispatchEvent({ type: 'click' });
        assert.deepStrictEqual(clipboardWrites, ['50.00', '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed']);
        assert.strictEqual(elements.copyTopupAddressBtn._spanChild.textContent, 'Copied!');
    });

    test('active order card syncs across initiate, TXID submit, tutor:topup:updated (modal closed), and inline Cancel Order', async () => {
        buildEnv({ ingestionEnabled: true });
        const validTx = '0x' + 'e'.repeat(64);
        let statusPollCount = 0;

        await withMockIntervals(async () => {
            global.fetch = async (url) => {
                fetchCalls.push({ url });
                if (url === '/wallet/topup/initiate/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            reused: false,
                            order_id: 801,
                            order_status: 'PENDING',
                            amount: '50.00',
                            currency: 'USD',
                            address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                            qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                            expires_at_display: 'Dec 05, 2026 10:00',
                            already_claimed: false,
                            ingestion_enabled: true,
                            txid_submit_url: '/wallet/topup/801/submit-txid/',
                            claim_url: '/wallet/topup/801/claim/',
                            cancel_url: '/wallet/topup/801/cancel/',
                            attempts_remaining: 5,
                        }),
                    };
                }
                if (url === '/wallet/topup/801/submit-txid/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            payment_id: 901,
                            order_id: 801,
                            payment_status: 'PENDING_VERIFICATION',
                            status: 'PENDING_VERIFICATION',
                            txhash: validTx,
                            poll_url: '/wallet/topup/payments/901/status/',
                            attempts_remaining: 4,
                            message: 'Checking transfer on BNB Smart Chain...',
                            error_message: '',
                        }),
                    };
                }
                if (url === '/wallet/topup/payments/901/status/') {
                    statusPollCount += 1;
                    if (statusPollCount === 1) {
                        return {
                            ok: true,
                            status: 200,
                            json: async () => ({
                                success: true,
                                payment_id: 901,
                                order_id: 801,
                                payment_status: 'NEEDS_REVIEW',
                                status: 'NEEDS_REVIEW',
                                txhash: validTx,
                                attempts_remaining: 4,
                                message: 'Queued for teacher review.',
                                error_message: '',
                            }),
                        };
                    }
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            payment_id: 901,
                            order_id: 801,
                            payment_status: 'FAILED',
                            status: 'FAILED',
                            txhash: validTx,
                            attempts_remaining: 4,
                            error_message: 'Transfer amount mismatch.',
                        }),
                    };
                }
                if (url === '/wallet/topup/801/cancel/') {
                    return {
                        ok: true,
                        status: 200,
                        json: async () => ({
                            success: true,
                            order_id: 801,
                            status: 'CANCELLED',
                        }),
                    };
                }
                throw new Error(`Unexpected URL ${url}`);
            };

            studentWallet.initStudentWallet(global.document, global.window);
            assert.strictEqual(elements.activeTopupOrderContainer.children.length, 0);

            // 1. Initiate new order -> active order card appears on page with Waiting for transfer + Cancel Order
            elements.topupAmountInput.value = '50.00';
            await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });

            const section = global.document.getElementById('activeTopupOrderSection');
            assert.ok(section, 'activeTopupOrderSection should be rendered');
            assert.strictEqual(
                global.document.getElementById('activeTopupOrderTitle').textContent,
                'Pending Payment #801'
            );
            assert.strictEqual(
                global.document.getElementById('activeTopupOrderStatusBadge').textContent,
                'Waiting for transfer'
            );
            assert.match(
                global.document.getElementById('activeTopupContinueBtn').textContent,
                /Continue Payment/
            );
            assert.ok(global.document.getElementById('activeTopupCancelBtn'));

            // 2. Submit TXID -> active order card switches to Checking transfer + View Status, removes Cancel Order
            elements.bep20AckCheckbox.checked = true;
            await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
            elements.txidInput.value = validTx;
            await elements.topupTxidForm.dispatchEvent({ type: 'submit' });

            assert.strictEqual(
                global.document.getElementById('activeTopupOrderStatusBadge').textContent,
                'Checking transfer'
            );
            assert.match(
                global.document.getElementById('activeTopupContinueBtn').textContent,
                /View Status/
            );
            assert.strictEqual(global.document.getElementById('activeTopupCancelBtn'), null);

            // 3. Close modal, receive WebSocket NEEDS_REVIEW -> card updates to Under teacher review
            await elements.topUpModal.dispatchEvent({ type: 'hidden.bs.modal' });
            await global.document.dispatchEvent({
                type: 'tutor:topup:updated',
                detail: {
                    type: 'topup_status_updated',
                    payment_id: 901,
                    order_id: 801,
                    status: 'NEEDS_REVIEW',
                },
            });
            assert.strictEqual(
                global.document.getElementById('activeTopupOrderStatusBadge').textContent,
                'Under teacher review'
            );

            // 4. Receive WebSocket FAILED -> card restores Waiting for transfer + Continue Top-Up + Cancel Order
            await global.document.dispatchEvent({
                type: 'tutor:topup:updated',
                detail: {
                    type: 'topup_status_updated',
                    payment_id: 901,
                    order_id: 801,
                    status: 'FAILED',
                },
            });
            assert.strictEqual(
                global.document.getElementById('activeTopupOrderStatusBadge').textContent,
                'Waiting for transfer'
            );
            const cancelBtn = global.document.getElementById('activeTopupCancelBtn');
            assert.ok(cancelBtn);

            // 5. Clicking Cancel Order cancels order, clears card, and resets modal to Step 1
            await cancelBtn.dispatchEvent({ type: 'click' });
            assert.strictEqual(global.document.getElementById('activeTopupOrderSection'), null);
            assert.strictEqual(elements.topupStepAmount.classList.contains('d-none'), false);
        });
    });

    test('WebSocket topup_status_updated with order_status=REJECTED clears pending card and resets open modal with decline reason', async () => {
        buildEnv({
            hasActiveAddress: 'true',
        });

        global.fetch = async (url) => {
            if (url === '/wallet/topup/initiate/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        reused: false,
                        order_id: 909,
                        order_status: 'PENDING',
                        amount: '45.00',
                        currency: 'USD',
                        address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                        qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                        expires_at_display: 'Dec 04, 2026 12:00',
                        already_claimed: false,
                        claim_url: '/wallet/topup/909/claim/',
                        cancel_url: '/wallet/topup/909/cancel/',
                    }),
                };
            }
            if (url === '/wallet/topup/909/claim/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        order_id: 909,
                        claimed_txhash: '0xclaimed123',
                        message: 'Your payment claim has been submitted.',
                    }),
                };
            }
            throw new Error(`Unexpected URL ${url}`);
        };

        studentWallet.initStudentWallet(global.document, global.window);
        elements.topupAmountInput.value = '45.00';
        await elements.topupInitiateForm.dispatchEvent({ type: 'submit' });
        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        await elements.showClaimFormBtn.dispatchEvent({ type: 'click' });
        elements.claimTxhashInput.value = '0xclaimed123';
        await elements.topupClaimForm.dispatchEvent({ type: 'submit' });

        // Initially showing Step 3 confirmed claim + pending order card
        assert.strictEqual(elements.topupStepConfirmed.classList.contains('d-none'), false);
        assert.ok(global.document.getElementById('activeTopupOrderSection'));

        await global.document.dispatchEvent({
            type: 'tutor:topup:updated',
            detail: {
                type: 'topup_status_updated',
                payment_id: null,
                order_id: 909,
                order_status: 'REJECTED',
                status: 'REJECTED',
                reason: 'Sent on wrong network',
                message: 'Your payment claim for Order #909 was declined: Sent on wrong network',
            },
        });

        // Pending order card cleared & modal switched to Step 1 with decline message and re-enabled inputs
        assert.strictEqual(global.document.getElementById('activeTopupOrderSection'), null);
        assert.strictEqual(elements.topupStepAmount.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupStepConfirmed.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupErrorAlert.classList.contains('d-none'), false);
        assert.match(elements.topupErrorAlert.textContent, /Sent on wrong network/);
        assert.strictEqual(elements.topupAmountInput.disabled, false);
        assert.strictEqual(elements.initiateTopupBtn.disabled, false);
    });

    test('HTTP 429 cooldown/cap response on manual claim surfaces clear inline message without clearing form', async () => {
        buildEnv({
            hasActiveAddress: 'true',
            activeOrder: {
                order_id: 910,
                order_status: 'PENDING',
                amount: '30.00',
                currency: 'USD',
                address: '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed',
                qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                expires_at_display: 'Dec 04, 2026 12:00',
                already_claimed: false,
                claim_url: '/wallet/topup/910/claim/',
                cancel_url: '/wallet/topup/910/cancel/',
            },
        });

        global.fetch = async () => ({
            ok: false,
            status: 429,
            json: async () => ({
                success: false,
                error: 'Please wait 30 minutes before submitting another manual payment claim, or use automated TXID verification.',
                retry_after: 1800,
            }),
        });

        studentWallet.initStudentWallet(global.document, global.window);
        await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });

        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        await elements.showClaimFormBtn.dispatchEvent({ type: 'click' });
        elements.claimTxhashInput.value = '0xretryclaim';

        await elements.topupClaimForm.dispatchEvent({ type: 'submit' });

        assert.strictEqual(elements.topupErrorAlert.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupErrorAlert.classList.contains('alert-warning'), true);
        assert.match(elements.topupErrorAlert.textContent, /Please wait 30 minutes/);
        assert.strictEqual(elements.topupStepConfirmed.classList.contains('d-none'), true);
        assert.strictEqual(elements.claimTxhashInput.value, '0xretryclaim');
    });

    test('inline USDT quick-guide drawer toggles without closing or resetting active Top-Up Order', async () => {
        const expectedAddress = '0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed';
        const sampleTxid = '0x' + 'ab'.repeat(32);
        buildEnv({
            hasActiveAddress: 'true',
            ingestionEnabled: true,
            activeOrder: {
                order_id: 911,
                order_status: 'PENDING',
                amount: '35.00',
                currency: 'USD',
                address: expectedAddress,
                qr_data_uri: 'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=',
                expires_at_display: 'Dec 04, 2026 12:00',
                already_claimed: false,
                ingestion_enabled: true,
                attempts_remaining: 5,
                txid_submit_url: '/wallet/topup/911/txid/',
                claim_url: '/wallet/topup/911/claim/',
                cancel_url: '/wallet/topup/911/cancel/',
            },
        });

        studentWallet.initStudentWallet(global.document, global.window);
        await elements.topUpModal.dispatchEvent({ type: 'show.bs.modal' });

        elements.bep20AckCheckbox.checked = true;
        await elements.bep20AckCheckbox.dispatchEvent({ type: 'change' });
        elements.txidInput.value = sampleTxid;

        const guideScrollCalls = [];
        elements.topupUsdtGuidePanel.scrollIntoView = (opts) => {
            guideScrollCalls.push(opts);
        };

        // Drawer starts collapsed
        assert.strictEqual(elements.topupUsdtGuidePanel.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupUsdtGuideToggleBtn.getAttribute('aria-expanded'), 'false');

        // Open inline quick guide via toggle button -> smoothly scrolls panel into view
        await elements.topupUsdtGuideToggleBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(guideScrollCalls.length, 1);
        assert.deepStrictEqual(guideScrollCalls[0], { behavior: 'smooth', block: 'nearest' });
        assert.strictEqual(elements.topupUsdtGuidePanel.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupUsdtGuideToggleBtn.getAttribute('aria-expanded'), 'true');
        assert.strictEqual(modalStates.topUpModal.hidden, 0);
        assert.strictEqual(elements.topupStepInstructions.classList.contains('d-none'), false);
        assert.strictEqual(elements.topupStepAmount.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupOrderLabel.textContent, '#911');
        assert.strictEqual(elements.bep20AckCheckbox.checked, true);
        assert.strictEqual(elements.topupDepositAddressText.value, expectedAddress);
        assert.strictEqual(elements.txidInput.value, sampleTxid);

        // Close via Hide button (does not trigger scrollIntoView again)
        await elements.topupUsdtGuideCloseBtn.dispatchEvent({ type: 'click' });

        assert.strictEqual(guideScrollCalls.length, 1);
        assert.strictEqual(elements.topupUsdtGuidePanel.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupUsdtGuideToggleBtn.getAttribute('aria-expanded'), 'false');
        assert.strictEqual(modalStates.topUpModal.hidden, 0);
        assert.strictEqual(elements.topupOrderLabel.textContent, '#911');
        assert.strictEqual(elements.bep20AckCheckbox.checked, true);
        assert.strictEqual(elements.txidInput.value, sampleTxid);

        // Toggle open then toggle closed via the same toggle button
        await elements.topupUsdtGuideToggleBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.topupUsdtGuidePanel.classList.contains('d-none'), false);
        await elements.topupUsdtGuideToggleBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(elements.topupUsdtGuidePanel.classList.contains('d-none'), true);
        assert.strictEqual(elements.topupUsdtGuideToggleBtn.getAttribute('aria-expanded'), 'false');
    });
});
