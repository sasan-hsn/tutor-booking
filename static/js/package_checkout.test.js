const { test, describe, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert');

const packageCheckout = require('./package_checkout.js');
const studentWallet = require('./student_wallet.js');
const teacherFinance = require('./teacher_finance.js');
const teacherPackages = require('./teacher_packages.js');
const mainModule = require('./main.js');

class MockClassList {
    constructor(initial = []) {
        this.classes = new Set(initial);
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
        this.min = '';
        this.href = '';
        this.src = '';
        this.textContent = '';
        this.innerHTML = '';
        this.classList = new MockClassList();
        this.listeners = {};
        this.children = [];
        this.options = [];
        this.selectedIndex = 0;
        this.attributes = {};
    }
    addEventListener(type, cb) {
        this.listeners[type] = this.listeners[type] || [];
        this.listeners[type].push(cb);
    }
    async dispatchEvent(evt) {
        const list = this.listeners[evt.type] || [];
        for (const cb of list) {
            await cb(evt);
        }
    }
    appendChild(child) {
        this.children.push(child);
        if (child.tagName === 'OPTION') {
            this.options.push(child);
            if (this.options.length === 1) {
                this.value = child.value;
            }
        }
        return child;
    }
    setAttribute(k, v) {
        this.attributes[k] = String(v);
    }
    getAttribute(k) {
        return this.attributes[k];
    }
    closest() {
        return null;
    }
    querySelector() {
        return null;
    }
    querySelectorAll() {
        return [];
    }
}

function buildDoc(elementsMap) {
    const docListeners = {};
    return {
        cookie: 'csrftoken=test-csrf-token',
        getElementById(id) {
            return elementsMap[id] || null;
        },
        querySelectorAll(selector) {
            if (selector === '.custom-offer-discount-group') return elementsMap.__discountGroups || [];
            if (selector === '.custom-offer-fixed-group') return elementsMap.__fixedGroups || [];
            if (selector === '.custom-offer-eligible-group') return elementsMap.__eligibleGroups || [];
            return [];
        },
        querySelector() {
            return null;
        },
        createElement(tag) {
            return new MockEl(tag);
        },
        addEventListener(type, cb) {
            docListeners[type] = docListeners[type] || [];
            docListeners[type].push(cb);
        },
        async dispatchEvent(evt) {
            const list = docListeners[evt.type] || [];
            for (const cb of list) {
                await cb(evt);
            }
        },
    };
}

function buildMockWindow() {
    const modalActions = [];
    return {
        modalActions,
        bootstrap: {
            Modal: {
                getOrCreateInstance(el) {
                    return {
                        show() {
                            modalActions.push({ id: el.id, action: 'show' });
                        },
                        hide() {
                            modalActions.push({ id: el.id, action: 'hide' });
                        },
                    };
                },
            },
        },
        location: { search: '', reload() {} },
    };
}

describe('Package Checkout, Booking Selector & Teacher Dashboard JS', () => {
    const origFetch = global.fetch;

    afterEach(() => {
        global.fetch = origFetch;
    });

    test('checkout modal displays $1.00 floor & $20 quick-fill, handles 409 conflict, and hands off quick-fill order', async () => {
        const els = {
            packageCheckoutModal: new MockEl('DIV', 'packageCheckoutModal'),
            checkoutErrorAlert: new MockEl('DIV', 'checkoutErrorAlert'),
            checkoutConflictAction: new MockEl('DIV', 'checkoutConflictAction'),
            checkoutLoadingState: new MockEl('DIV', 'checkoutLoadingState'),
            checkoutSummaryContent: new MockEl('DIV', 'checkoutSummaryContent'),
            checkoutSubtitle: new MockEl('P', 'checkoutSubtitle'),
            checkoutItemTitle: new MockEl('DIV', 'checkoutItemTitle'),
            checkoutItemMeta: new MockEl('DIV', 'checkoutItemMeta'),
            checkoutTotalPrice: new MockEl('TD', 'checkoutTotalPrice'),
            checkoutAvailableBalance: new MockEl('TD', 'checkoutAvailableBalance'),
            checkoutAmountDue: new MockEl('TD', 'checkoutAmountDue'),
            checkoutDustFloorNote: new MockEl('DIV', 'checkoutDustFloorNote'),
            checkoutQuickFill20Box: new MockEl('DIV', 'checkoutQuickFill20Box'),
            checkoutQuickFill20Btn: new MockEl('BUTTON', 'checkoutQuickFill20Btn'),
            checkoutSuccessBox: new MockEl('DIV', 'checkoutSuccessBox'),
            checkoutConfirmWalletBtn: new MockEl('BUTTON', 'checkoutConfirmWalletBtn'),
            checkoutBookDirectBtn: new MockEl('A', 'checkoutBookDirectBtn'),
            checkoutPayShortfallBtn: new MockEl('BUTTON', 'checkoutPayShortfallBtn'),
        };
        els.packageCheckoutModal.dataset.offerPreviewTemplate = '/packages/offers/999999/checkout-preview/';
        els.packageCheckoutModal.dataset.singlePreviewTemplate = '/packages/single-lesson/OPTION_PLACEHOLDER/checkout-preview/';
        els.packageCheckoutModal.dataset.termsRequired = 'true';
        els.packageCheckoutModal.dataset.termsAccepted = 'true';

        const doc = buildDoc(els);
        const win = buildMockWindow();
        const handedOffOrders = [];
        const ctrl = packageCheckout.initPackageCheckout(doc, win, {
            walletController: {
                openExternalOrder(order) {
                    handedOffOrders.push(order);
                },
            },
        });

        global.fetch = async (url) => {
            if (url === '/packages/offers/5/checkout-preview/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        checkout_kind: 'package',
                        order_purpose: 'PACKAGE_CHECKOUT',
                        offer: {
                            id: 5,
                            title: '5-Lesson Pack (50 min)',
                            lesson_count: 5,
                            duration_minutes: 50,
                            validity_days: 90,
                        },
                        total_price: '95.00',
                        available_balance: '94.50',
                        shortfall: '0.50',
                        order_amount: '1.00',
                        wallet_covers_full: false,
                        is_dust_floored: true,
                        offer_quick_fill_20: true,
                        is_frozen: false,
                        has_active_address: true,
                        topup_initiate_url: '/wallet/topup/initiate/',
                    }),
                };
            }
            if (url === '/wallet/topup/initiate/') {
                return {
                    ok: false,
                    status: 409,
                    json: async () => ({
                        success: false,
                        error: 'Active payment claim already in flight.',
                    }),
                };
            }
            throw new Error(`Unexpected fetch ${url}`);
        };

        await ctrl.storefront.openPreview('/packages/offers/5/checkout-preview/', false);
        assert.strictEqual(els.checkoutAmountDue.textContent, '$1.00');
        assert.strictEqual(els.checkoutDustFloorNote.classList.contains('d-none'), false);
        assert.strictEqual(els.checkoutQuickFill20Box.classList.contains('d-none'), false);

        // 409 Conflict surfaces actionable error and Wallet link
        await els.checkoutPayShortfallBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(els.checkoutErrorAlert.classList.contains('d-none'), false);
        assert.match(els.checkoutErrorAlert.textContent, /Active payment claim/);
        assert.strictEqual(els.checkoutConflictAction.classList.contains('d-none'), false);

        // Clicking $20.00 quick-fill sends use_quick_fill_20=true and hands off order
        let postedBody = '';
        global.fetch = async (url, init) => {
            postedBody = init.body;
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    order_id: 77,
                    order_purpose: 'PACKAGE_CHECKOUT',
                    amount: '20.00',
                    currency: 'USD',
                }),
            };
        };
        await els.checkoutQuickFill20Btn.dispatchEvent({ type: 'click' });
        assert.match(postedBody, /use_quick_fill_20=true/);
        assert.strictEqual(handedOffOrders.length, 1);
        assert.strictEqual(handedOffOrders[0].order_id, 77);
    });

    test('auto-buy 404 for unauthorized private offer dismisses cleanly without leaking details', async () => {
        const els = {
            packageCheckoutModal: new MockEl('DIV', 'packageCheckoutModal'),
            checkoutErrorAlert: new MockEl('DIV', 'checkoutErrorAlert'),
            checkoutConflictAction: new MockEl('DIV', 'checkoutConflictAction'),
            checkoutLoadingState: new MockEl('DIV', 'checkoutLoadingState'),
            checkoutSummaryContent: new MockEl('DIV', 'checkoutSummaryContent'),
            checkoutItemTitle: new MockEl('DIV', 'checkoutItemTitle'),
            checkoutDustFloorNote: new MockEl('DIV', 'checkoutDustFloorNote'),
            checkoutQuickFill20Box: new MockEl('DIV', 'checkoutQuickFill20Box'),
            checkoutSuccessBox: new MockEl('DIV', 'checkoutSuccessBox'),
            checkoutConfirmWalletBtn: new MockEl('BUTTON', 'checkoutConfirmWalletBtn'),
            checkoutBookDirectBtn: new MockEl('A', 'checkoutBookDirectBtn'),
            checkoutPayShortfallBtn: new MockEl('BUTTON', 'checkoutPayShortfallBtn'),
        };
        els.packageCheckoutModal.dataset.offerPreviewTemplate = '/packages/offers/999999/checkout-preview/';
        els.packageCheckoutModal.dataset.singlePreviewTemplate = '/packages/single-lesson/OPTION_PLACEHOLDER/checkout-preview/';
        const doc = buildDoc(els);
        const win = buildMockWindow();

        global.fetch = async () => ({
            ok: false,
            status: 404,
            json: async () => ({ success: false, error: 'Package offer not found.' }),
        });

        const ctrl = packageCheckout.initPackageCheckout(doc, win, {});
        const res = await ctrl.storefront.openPreview('/packages/offers/999/checkout-preview/', true);
        assert.strictEqual(res.status, 404);
        assert.deepStrictEqual(win.modalActions.slice(-1)[0], { id: 'packageCheckoutModal', action: 'hide' });
        assert.strictEqual(els.checkoutItemTitle.textContent, '');
    });

    test('student_wallet WebSocket package_activated transitions topUpModal cleanly with Book CTA', async () => {
        const els = {
            topUpModal: new MockEl('DIV', 'topUpModal'),
            topupModalDialog: new MockEl('DIV', 'topupModalDialog'),
            topupErrorAlert: new MockEl('DIV', 'topupErrorAlert'),
            topupStepAmount: new MockEl('DIV', 'topupStepAmount'),
            topupStepInstructions: new MockEl('DIV', 'topupStepInstructions'),
            topupStepConfirmed: new MockEl('DIV', 'topupStepConfirmed'),
            topupStepVerifying: new MockEl('DIV', 'topupStepVerifying'),
            topupConfirmedTitle: new MockEl('H6', 'topupConfirmedTitle'),
            topupClaimConfirmationMsg: new MockEl('P', 'topupClaimConfirmationMsg'),
            topupClaimConfirmationMeta: new MockEl('DIV', 'topupClaimConfirmationMeta'),
            topupConfirmedCtaContainer: new MockEl('DIV', 'topupConfirmedCtaContainer'),
            bep20AckCheckbox: new MockEl('INPUT', 'bep20AckCheckbox'),
            txidInput: new MockEl('INPUT', 'txidInput'),
            submitTxidBtn: new MockEl('BUTTON', 'submitTxidBtn'),
        };
        els.topUpModal.dataset.hasActiveAddress = 'true';
        els.topUpModal.dataset.ingestionEnabled = 'true';
        els.topUpModal.dataset.initiateUrl = '/wallet/topup/initiate/';

        const doc = buildDoc(els);
        const win = buildMockWindow();
        const walletCtrl = studentWallet.initStudentWallet(doc, win);

        walletCtrl.openExternalOrder({
            order_id: 88,
            order_status: 'PENDING',
            order_purpose: 'PACKAGE_CHECKOUT',
            amount: '50.00',
            currency: 'USD',
            address: '0x1111111111111111111111111111111111111111',
            qr_data_uri: 'data:image/png;base64,AA==',
            payment_status: 'PENDING_VERIFICATION',
            payment_id: 901,
        });

        global.fetch = async () => ({
            ok: true,
            status: 200,
            json: async () => ({
                payment_id: 901,
                order_id: 88,
                payment_status: 'COMPLETED',
                status: 'COMPLETED',
                fulfillment_outcome: 'package_activated',
                message: 'Deposit verified & your 5-Lesson Pack is active.',
                redirect_url: '/dashboard/student/booking/',
            }),
        });

        await doc.dispatchEvent({
            type: 'tutor:topup:updated',
            detail: {
                type: 'topup_status_updated',
                order_id: 88,
                payment_id: 901,
                status: 'COMPLETED',
                fulfillment_outcome: 'package_activated',
                message: 'Deposit verified & your 5-Lesson Pack is active.',
                redirect_url: '/dashboard/student/booking/',
            },
        });

        assert.strictEqual(els.topupStepConfirmed.classList.contains('d-none'), false);
        assert.strictEqual(els.topupConfirmedTitle.textContent, 'Package Activated!');
        assert.strictEqual(els.topupConfirmedCtaContainer.children.length, 2);
        assert.strictEqual(els.topupConfirmedCtaContainer.children[0].textContent, 'Book a Lesson');
        assert.strictEqual(els.topupConfirmedCtaContainer.children[0].href, '/dashboard/student/booking/');

        // Re-opening via openExternalOrder must NOT lose Step 2 when show.bs.modal fires
        els.topUpModal.dataset.termsAccepted = 'false';
        els.topUpModal.dataset.termsRequired = 'true';
        walletCtrl.openExternalOrder({
            order_id: 89,
            order_status: 'PENDING',
            order_purpose: 'PACKAGE_CHECKOUT',
            amount: '25.00',
            currency: 'USD',
            address: '0x1111111111111111111111111111111111111111',
            qr_data_uri: 'data:image/png;base64,AA==',
        });
        await els.topUpModal.dispatchEvent({ type: 'show.bs.modal', preventDefault() {} });
        assert.strictEqual(els.topUpModal.dataset.termsAccepted, 'true');
        assert.strictEqual(els.topupStepInstructions.classList.contains('d-none'), false);
    });

    test('syncBookingPaymentSourceSelector shows FEFO packages for matching duration and hides when none match', () => {
        const els = {
            bookingPaymentSourceWrapper: new MockEl('DIV', 'bookingPaymentSourceWrapper'),
            bookingPaymentSourceSelector: new MockEl('SELECT', 'bookingPaymentSourceSelector'),
            bookingSourceHorizonNote: new MockEl('DIV', 'bookingSourceHorizonNote'),
            bookingPaymentSourcesData: new MockEl('SCRIPT', 'bookingPaymentSourcesData'),
        };
        els.bookingPaymentSourcesData.textContent = JSON.stringify({
            packages_by_duration: {
                '25': [
                    {
                        id: 9,
                        option_label: '10-Lesson Pack (25m)',
                        horizon_label: '',
                    },
                ],
                '50': [
                    {
                        id: 12,
                        option_label: '5-Lesson Pack (3 credits left · Expires Dec 20)',
                        horizon_label: 'Book lessons up to Dec 27, 2026',
                    },
                ],
            },
            wallet_available_balance: '40.00',
            wallet_covers_25: false,
            wallet_covers_50: true,
        });

        const origDoc = global.document;
        global.document = buildDoc(els);
        try {
            mainModule.syncBookingPaymentSourceSelector('regular_50', 50);
            assert.strictEqual(els.bookingPaymentSourceWrapper.classList.contains('d-none'), false);
            assert.strictEqual(els.bookingPaymentSourceSelector.options.length, 2);
            assert.strictEqual(els.bookingPaymentSourceSelector.options[0].value, '12');
            assert.strictEqual(els.bookingPaymentSourceSelector.options[1].value, 'wallet');
            assert.strictEqual(els.bookingSourceHorizonNote.textContent, 'Book lessons up to Dec 27, 2026');

            // 1 package + wallet insufficient for 25m -> only 1 source -> selector hidden
            mainModule.syncBookingPaymentSourceSelector('regular_25', 25);
            assert.strictEqual(els.bookingPaymentSourceWrapper.classList.contains('d-none'), true);

            // Switching to trial hides wrapper cleanly
            mainModule.syncBookingPaymentSourceSelector('trial', 25);
            assert.strictEqual(els.bookingPaymentSourceWrapper.classList.contains('d-none'), true);
        } finally {
            global.document = origDoc;
        }
    });

    test('syncManualTopupOfferUI pre-fills positive shortfall and shows clear inline note without 0.00 on zero shortfall', () => {
        const els = {
            manualTopupStudent: new MockEl('SELECT', 'manualTopupStudent'),
            manualTopupTargetOffer: new MockEl('SELECT', 'manualTopupTargetOffer'),
            manualTopupAmount: new MockEl('INPUT', 'manualTopupAmount'),
            manualTopupAmountHint: new MockEl('DIV', 'manualTopupAmountHint'),
            manualTopupOfferShortfallNote: new MockEl('DIV', 'manualTopupOfferShortfallNote'),
        };
        const offerData = {
            min_topup_amount: '20.00',
            currency: 'USD',
            offers: [
                {
                    id: 10,
                    title: '5-Lesson Pack (50 min)',
                    total_price: '95.00',
                    visibility: 'PUBLIC',
                    eligible_student_ids: [],
                },
            ],
            student_balances: {
                '1': '85.00',
                '2': '120.00',
            },
        };

        els.manualTopupTargetOffer.value = '10';
        els.manualTopupStudent.value = '1';
        teacherFinance.syncManualTopupOfferUI(els, offerData, { prefillAmount: true });
        assert.strictEqual(els.manualTopupAmount.value, '10.00');
        assert.strictEqual(els.manualTopupAmount.min, '0.01');
        assert.match(els.manualTopupOfferShortfallNote.textContent, /Shortfall pre-filled: \$10\.00/);

        // Student 2 has $120.00 >= $95.00 ($0.00 shortfall): never prefill 0.00
        els.manualTopupStudent.value = '2';
        els.manualTopupAmount.value = '0.00';
        teacherFinance.syncManualTopupOfferUI(els, offerData, { prefillAmount: true });
        assert.strictEqual(els.manualTopupAmount.value, '');
        assert.match(els.manualTopupOfferShortfallNote.textContent, /already covers this package/);

        // Clearing target_offer restores $20.00 minimum
        els.manualTopupTargetOffer.value = '';
        teacherFinance.syncManualTopupOfferUI(els, offerData, { prefillAmount: true });
        assert.strictEqual(els.manualTopupAmount.min, '20.00');
        assert.strictEqual(els.manualTopupOfferShortfallNote.classList.contains('d-none'), true);
    });

    test('syncCustomOfferFormGroups toggles DISCOUNT_PERCENT vs FIXED_PRICE and PUBLIC vs PRIVATE fields', () => {
        const discountGroup = new MockEl('DIV');
        const fixedGroup = new MockEl('DIV');
        const eligibleGroup = new MockEl('DIV');
        const els = {
            id_pricing_mode: new MockEl('SELECT', 'id_pricing_mode'),
            id_visibility: new MockEl('SELECT', 'id_visibility'),
            __discountGroups: [discountGroup],
            __fixedGroups: [fixedGroup],
            __eligibleGroups: [eligibleGroup],
        };
        const doc = buildDoc(els);

        els.id_pricing_mode.value = 'FIXED_PRICE';
        els.id_visibility.value = 'PRIVATE';
        teacherPackages.syncCustomOfferFormGroups(doc);
        assert.strictEqual(discountGroup.classList.contains('d-none'), true);
        assert.strictEqual(fixedGroup.classList.contains('d-none'), false);
        assert.strictEqual(eligibleGroup.classList.contains('d-none'), false);

        els.id_pricing_mode.value = 'DISCOUNT_PERCENT';
        els.id_visibility.value = 'PUBLIC';
        teacherPackages.syncCustomOfferFormGroups(doc);
        assert.strictEqual(discountGroup.classList.contains('d-none'), false);
        assert.strictEqual(fixedGroup.classList.contains('d-none'), true);
        assert.strictEqual(eligibleGroup.classList.contains('d-none'), true);
    });
});
