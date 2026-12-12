const { test, describe, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert');

const packageCheckout = require('./package_checkout.js');
const studentWallet = require('./student_wallet.js');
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
        this.selected = false;
        this.value = '';
        this.min = '';
        this.href = '';
        this.src = '';
        this.action = '';
        this.textContent = '';
        this._innerHTML = '';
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
    get innerHTML() {
        return this._innerHTML;
    }
    set innerHTML(val) {
        this._innerHTML = String(val);
        if (this._innerHTML === '') {
            this.children = [];
        }
    }
    appendChild(child) {
        this.children.push(child);
        if (child.tagName === 'OPTION') {
            this.options.push(child);
            if (this.options.length === 1 || child.selected) {
                this.selectedIndex = this.options.length - 1;
                this.value = child.value;
            }
        }
        return child;
    }
    setAttribute(k, v) {
        this.attributes[k] = String(v);
        if (k === 'action') this.action = String(v);
    }
    getAttribute(k) {
        if (k === 'action' && this.action) return this.action;
        return this.attributes[k];
    }
    closest(sel) {
        if (this.__closestMap && this.__closestMap[sel]) {
            return this.__closestMap[sel];
        }
        return null;
    }
    querySelector(sel) {
        if (this.__queryMap && this.__queryMap[sel]) {
            return this.__queryMap[sel];
        }
        return null;
    }
    querySelectorAll() {
        return [];
    }
}

function buildDoc(elementsMap) {
    const docListeners = {};
    return {
        body: elementsMap.__body || new MockEl('BODY'),
        cookie: 'csrftoken=test-csrf-token',
        getElementById(id) {
            return elementsMap[id] || null;
        },
        querySelectorAll(selector) {
            if (selector === '.custom-offer-discount-group') return elementsMap.__discountGroups || [];
            if (selector === '.custom-offer-fixed-group') return elementsMap.__fixedGroups || [];
            if (selector === '.custom-offer-eligible-group') return elementsMap.__eligibleGroups || [];
            if (selector === '.lesson-option-card') return elementsMap.__lessonOptionCards || [];
            return elementsMap.__qsaMap && elementsMap.__qsaMap[selector] ? elementsMap.__qsaMap[selector] : [];
        },
        querySelector(selector) {
            return (elementsMap.__qsMap && elementsMap.__qsMap[selector]) || null;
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
    function ModalCtor(el) {
        return {
            show() {
                modalActions.push({ id: el.id, action: 'show' });
            },
            hide() {
                modalActions.push({ id: el.id, action: 'hide' });
            },
        };
    }
    ModalCtor.getOrCreateInstance = ModalCtor;
    return {
        modalActions,
        bootstrap: {
            Modal: ModalCtor,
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

    test('package_activated toast suppression is dispatched on 1-click wallet purchase and topUpModal package_activated transition', async () => {
        const suppressedEvents = [];
        const doc = buildDoc({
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
            checkoutSuccessBox: new MockEl('DIV', 'checkoutSuccessBox'),
            checkoutSuccessTitle: new MockEl('H5', 'checkoutSuccessTitle'),
            checkoutSuccessMsg: new MockEl('P', 'checkoutSuccessMsg'),
            checkoutSuccessBalanceMeta: new MockEl('DIV', 'checkoutSuccessBalanceMeta'),
            checkoutConfirmWalletBtn: new MockEl('BUTTON', 'checkoutConfirmWalletBtn'),
            checkoutPayShortfallBtn: new MockEl('BUTTON', 'checkoutPayShortfallBtn'),
        });
        doc.getElementById('packageCheckoutModal').dataset.termsRequired = 'false';
        doc.addEventListener('tutor:suppress-notification-toast', (evt) => {
            suppressedEvents.push(evt.detail);
        });
        global.document = doc;

        const ctrl = packageCheckout.initPackageCheckout(doc, global.window);
        global.fetch = async (url) => {
            if (url === '/packages/offers/11/checkout-preview/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        order_purpose: 'PACKAGE_CHECKOUT',
                        offer: { id: 11, title: '10-Lesson Pack', total_credits: 10, duration_minutes: 50, validity_days: 90, total_price: '100.00' },
                        wallet_available_balance: '120.00',
                        shortfall: '0.00',
                        order_amount: '0.00',
                        sufficient_wallet: true,
                        wallet_purchase_url: '/packages/offers/11/purchase-wallet/',
                    }),
                };
            }
            if (url === '/packages/offers/11/purchase-wallet/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        title: '10-Lesson Pack',
                        total_credits: 10,
                        available_balance: '20.00',
                        booking_url: '/dashboard/student/booking/',
                    }),
                };
            }
            throw new Error(`Unexpected fetch ${url}`);
        };

        await ctrl.storefront.openPreview('/packages/offers/11/checkout-preview/', false);
        await ctrl.storefront.submitWalletPurchase();

        assert.ok(
            suppressedEvents.some((d) => d && d.eventType === 'package_activated' && d.active !== false),
            'Expected submitWalletPurchase to suppress package_activated toast'
        );
    });

    test('syncBookingPaymentSourceSelector populates modal dropdown when >1 source matches and hides when <=1 matches', () => {
        const els = {
            bookingPaymentSourceSelector: new MockEl('SELECT', 'bookingPaymentSourceSelector'),
            confirmBookingBtn: new MockEl('BUTTON', 'confirmBookingBtn'),
            modalLessonPrice: new MockEl('TD', 'modalLessonPrice'),
            modalFundingSourceRow: new MockEl('TR', 'modalFundingSourceRow'),
            modalFundingSource: new MockEl('DIV', 'modalFundingSource'),
            modalFundingSourceHorizon: new MockEl('DIV', 'modalFundingSourceHorizon'),
            bookingPaymentSourcesData: new MockEl('SCRIPT', 'bookingPaymentSourcesData'),
        };
        els.confirmBookingBtn.dataset.basePriceDisplay = '$12.00';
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
            assert.strictEqual(els.bookingPaymentSourceSelector.classList.contains('d-none'), false);
            assert.strictEqual(els.bookingPaymentSourceSelector.options.length, 2);
            assert.strictEqual(els.bookingPaymentSourceSelector.options[0].value, '12');
            assert.strictEqual(els.bookingPaymentSourceSelector.options[1].value, 'wallet');
            assert.strictEqual(els.modalFundingSourceHorizon.textContent, 'Book lessons up to Dec 27, 2026');
            assert.strictEqual(els.modalLessonPrice.textContent, '1 Package Credit');

            // 1 package + wallet insufficient for 25m -> dropdown hidden, static package row visible
            mainModule.syncBookingPaymentSourceSelector('regular_25', 25);
            assert.strictEqual(els.bookingPaymentSourceSelector.classList.contains('d-none'), true);
            assert.strictEqual(els.modalFundingSourceRow.classList.contains('d-none'), false);
            assert.strictEqual(els.modalLessonPrice.textContent, '1 Package Credit');

            // Switching to trial hides funding row and restores base price
            els.confirmBookingBtn.dataset.lessonOption = 'trial';
            mainModule.syncBookingPaymentSourceSelector('trial', 25);
            assert.strictEqual(els.modalFundingSourceRow.classList.contains('d-none'), true);
            assert.strictEqual(els.modalLessonPrice.textContent, '$12.00');
        } finally {
            global.document = origDoc;
        }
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

    test('wallet-covered 1-click purchase handles 403 terms_not_accepted without leaving button stuck and completes on retry', async () => {
        const els = {
            packageCheckoutModal: new MockEl('DIV', 'packageCheckoutModal'),
            checkoutHeaderText: new MockEl('DIV', 'checkoutHeaderText'),
            packageCheckoutModalLabel: new MockEl('H5', 'packageCheckoutModalLabel'),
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
            checkoutRemainingBalanceRow: new MockEl('TR', 'checkoutRemainingBalanceRow'),
            checkoutRemainingBalance: new MockEl('TD', 'checkoutRemainingBalance'),
            checkoutPartialBalanceNote: new MockEl('DIV', 'checkoutPartialBalanceNote'),
            checkoutDustFloorNote: new MockEl('DIV', 'checkoutDustFloorNote'),
            checkoutQuickFill20Box: new MockEl('DIV', 'checkoutQuickFill20Box'),
            checkoutSuccessBox: new MockEl('DIV', 'checkoutSuccessBox'),
            checkoutSuccessTitle: new MockEl('H6', 'checkoutSuccessTitle'),
            checkoutSuccessMsg: new MockEl('P', 'checkoutSuccessMsg'),
            checkoutSuccessBalanceMeta: new MockEl('DIV', 'checkoutSuccessBalanceMeta'),
            checkoutSuccessBookBtn: new MockEl('A', 'checkoutSuccessBookBtn'),
            checkoutSuccessPackagesBtn: new MockEl('A', 'checkoutSuccessPackagesBtn'),
            checkoutFooterActions: new MockEl('DIV', 'checkoutFooterActions'),
            checkoutConfirmWalletBtn: new MockEl('BUTTON', 'checkoutConfirmWalletBtn'),
            checkoutBookDirectBtn: new MockEl('A', 'checkoutBookDirectBtn'),
            checkoutPayShortfallBtn: new MockEl('BUTTON', 'checkoutPayShortfallBtn'),
            navbarWalletAmount: new MockEl('SPAN', 'navbarWalletAmount'),
        };
        els.packageCheckoutModal.dataset.termsRequired = 'true';
        els.packageCheckoutModal.dataset.termsAccepted = 'true';

        let pendingTermsCb = null;
        const doc = buildDoc(els);
        const win = buildMockWindow();
        const ctrl = packageCheckout.initPackageCheckout(doc, win, {
            openTermsAcceptanceModal(cb) {
                pendingTermsCb = cb;
            },
        });

        let purchaseAttempt = 0;
        global.fetch = async (url) => {
            if (url === '/packages/offers/11/checkout-preview/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        checkout_kind: 'package',
                        order_purpose: 'PACKAGE_CHECKOUT',
                        offer: {
                            id: 11,
                            title: '10-Lesson Pack (50 min)',
                            lesson_count: 10,
                            duration_minutes: 50,
                            validity_days: 180,
                        },
                        total_price: '180.00',
                        available_balance: '200.00',
                        shortfall: '0.00',
                        order_amount: '0.00',
                        remaining_after_purchase: '20.00',
                        wallet_covers_full: true,
                        is_frozen: false,
                        has_active_address: true,
                        wallet_purchase_url: '/packages/offers/11/purchase-wallet/',
                    }),
                };
            }
            if (url === '/packages/offers/11/purchase-wallet/') {
                purchaseAttempt += 1;
                if (purchaseAttempt === 1) {
                    return {
                        ok: false,
                        status: 403,
                        json: async () => ({ success: false, error: 'terms_not_accepted' }),
                    };
                }
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        title: '10-Lesson Pack (50 min)',
                        total_credits: 10,
                        available_balance: '20.00',
                        booking_url: '/dashboard/student/booking/?lesson_option=regular_50&student_package_id=11',
                    }),
                };
            }
            throw new Error(`Unexpected fetch ${url}`);
        };

        await ctrl.storefront.openPreview('/packages/offers/11/checkout-preview/', false);
        assert.strictEqual(els.checkoutConfirmWalletBtn.classList.contains('d-none'), false);
        assert.strictEqual(els.checkoutRemainingBalanceRow.classList.contains('d-none'), false);
        assert.strictEqual(els.checkoutRemainingBalance.textContent, '$20.00');

        const firstRes = await ctrl.storefront.submitWalletPurchase();
        assert.strictEqual(firstRes.status, 403);
        // Button must NOT remain stuck disabled on "Activating..." when terms modal intercepts
        assert.strictEqual(els.checkoutConfirmWalletBtn.disabled, false);
        assert.strictEqual(els.checkoutConfirmWalletBtn.textContent, 'Confirm & Buy with Wallet');
        assert.strictEqual(typeof pendingTermsCb, 'function');

        await pendingTermsCb();
        await new Promise((resolve) => setTimeout(resolve, 10));
        assert.strictEqual(els.checkoutSummaryContent.classList.contains('d-none'), true);
        assert.strictEqual(els.checkoutSuccessBox.classList.contains('d-none'), false);
        assert.strictEqual(els.checkoutHeaderText.classList.contains('d-none'), true);
        assert.strictEqual(els.packageCheckoutModalLabel.classList.contains('d-none'), true);
        assert.strictEqual(els.checkoutFooterActions.classList.contains('d-none'), true);
        assert.strictEqual(els.checkoutSuccessTitle.textContent, 'Package Activated!');
        assert.match(els.checkoutSuccessBalanceMeta.textContent, /\$20\.00/);
        assert.strictEqual(els.navbarWalletAmount.textContent, '$20.00');

        // Re-opening checkout restores header & footer controls
        await ctrl.storefront.openPreview('/packages/offers/11/checkout-preview/', false);
        assert.strictEqual(els.checkoutHeaderText.classList.contains('d-none'), false);
        assert.strictEqual(els.packageCheckoutModalLabel.classList.contains('d-none'), false);
        assert.strictEqual(els.checkoutFooterActions.classList.contains('d-none'), false);
    });

    test('openPreview ignores stale response when a newer offer is clicked', async () => {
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
            checkoutSuccessBox: new MockEl('DIV', 'checkoutSuccessBox'),
            checkoutConfirmWalletBtn: new MockEl('BUTTON', 'checkoutConfirmWalletBtn'),
            checkoutBookDirectBtn: new MockEl('A', 'checkoutBookDirectBtn'),
            checkoutPayShortfallBtn: new MockEl('BUTTON', 'checkoutPayShortfallBtn'),
        };
        const doc = buildDoc(els);
        const win = buildMockWindow();
        const ctrl = packageCheckout.initPackageCheckout(doc, win);

        let resolveFirst;
        let resolveSecond;
        global.fetch = (url) => new Promise((resolve) => {
            if (url === '/offer/1/') resolveFirst = resolve;
            else resolveSecond = resolve;
        });

        const p1 = ctrl.storefront.openPreview('/offer/1/', false);
        const p2 = ctrl.storefront.openPreview('/offer/2/', false);

        resolveSecond({
            ok: true,
            status: 200,
            json: async () => ({
                success: true,
                checkout_kind: 'package',
                order_purpose: 'PACKAGE_CHECKOUT',
                offer: { id: 2, title: 'Offer Two', lesson_count: 10, duration_minutes: 25, validity_days: 90 },
                total_price: '110.00',
                available_balance: '0.00',
                shortfall: '110.00',
                order_amount: '110.00',
                wallet_covers_full: false,
                has_active_address: true,
            }),
        });
        await p2;

        resolveFirst({
            ok: true,
            status: 200,
            json: async () => ({
                success: true,
                checkout_kind: 'package',
                order_purpose: 'PACKAGE_CHECKOUT',
                offer: { id: 1, title: 'Stale Offer One', lesson_count: 5, duration_minutes: 50, validity_days: 90 },
                total_price: '95.00',
                available_balance: '0.00',
                shortfall: '95.00',
                order_amount: '95.00',
                wallet_covers_full: false,
                has_active_address: true,
            }),
        });
        const res1 = await p1;
        assert.strictEqual(res1.stale, true);
        assert.strictEqual(els.checkoutItemTitle.textContent, 'Offer Two');
    });

    test('WS package_fallback and single_lesson_ready transitions render calm copy & CTAs and openExternalOrder survives modal reopen', async () => {
        function setupWallet() {
            const els = {
                topUpModal: new MockEl('DIV', 'topUpModal'),
                topupModalDialog: new MockEl('DIV', 'topupModalDialog'),
                topUpModalLabel: new MockEl('H5', 'topUpModalLabel'),
                navbarWalletTopupBtn: new MockEl('A', 'navbarWalletTopupBtn'),
                topupErrorAlert: new MockEl('DIV', 'topupErrorAlert'),
                topupStepAmount: new MockEl('DIV', 'topupStepAmount'),
                topupAmountInput: new MockEl('INPUT', 'topupAmountInput'),
                topupStepInstructions: new MockEl('DIV', 'topupStepInstructions'),
                topupStepVerifying: new MockEl('DIV', 'topupStepVerifying'),
                topupStepConfirmed: new MockEl('DIV', 'topupStepConfirmed'),
                topupConfirmedTitle: new MockEl('H6', 'topupConfirmedTitle'),
                topupClaimConfirmationMsg: new MockEl('P', 'topupClaimConfirmationMsg'),
                topupClaimConfirmationMeta: new MockEl('DIV', 'topupClaimConfirmationMeta'),
                topupConfirmedCtaContainer: new MockEl('DIV', 'topupConfirmedCtaContainer'),
                topupInstructionAmount: new MockEl('STRONG', 'topupInstructionAmount'),
                topupInstructionCurrency: new MockEl('SPAN', 'topupInstructionCurrency'),
                topupDepositAddress: new MockEl('CODE', 'topupDepositAddress'),
                topupConfirmAmount: new MockEl('STRONG', 'topupConfirmAmount'),
                topupNetworkBadge: new MockEl('SPAN', 'topupNetworkBadge'),
                topupOrderExpiryText: new MockEl('SPAN', 'topupOrderExpiryText'),
                bep20AckCheckbox: new MockEl('INPUT', 'bep20AckCheckbox'),
                txidInput: new MockEl('INPUT', 'txidInput'),
                submitTxidBtn: new MockEl('BUTTON', 'submitTxidBtn'),
            };
            els.topUpModal.dataset.hasActiveAddress = 'true';
            els.topUpModal.dataset.ingestionEnabled = 'true';
            els.topUpModal.dataset.termsRequired = 'false';
            els.topUpModal.dataset.termsAccepted = 'true';
            const doc = buildDoc(els);
            const win = buildMockWindow();
            const ctrl = studentWallet.initStudentWallet(doc, win);
            return { els, doc, ctrl };
        }

        // Case A: package_fallback preserves openExternalOrder on reopen and renders calm wallet CTA
        const fallback = setupWallet();
        fallback.ctrl.openExternalOrder({
            order_id: 99,
            order_purpose: 'PACKAGE_CHECKOUT',
            amount: '20.00',
            currency: 'USD',
            network: 'BSC (BEP-20)',
            address: '0x1234000000000000000000000000000000000000',
            qr_data_uri: 'data:image/png;base64,AA==',
            expires_at: new Date(Date.now() + 600000).toISOString(),
            expires_in_seconds: 600,
        });
        // Closing and reopening via navbar + must keep the in-flight order active
        await fallback.els.topUpModal.dispatchEvent({ type: 'hidden.bs.modal' });
        await fallback.els.navbarWalletTopupBtn.dispatchEvent({ type: 'click', preventDefault() {} });
        await fallback.els.topUpModal.dispatchEvent({ type: 'show.bs.modal', preventDefault() {} });
        assert.strictEqual(fallback.els.topupStepInstructions.classList.contains('d-none'), false);

        await fallback.doc.dispatchEvent({
            type: 'tutor:topup:updated',
            detail: {
                order_id: 99,
                status: 'COMPLETED',
                order_purpose: 'PACKAGE_CHECKOUT',
                fulfillment_outcome: 'package_fallback',
                message: 'Deposit credited to available balance (wallet funds were spent before confirmation).',
                redirect_url: '/wallet/',
            },
        });
        assert.strictEqual(fallback.els.topupConfirmedTitle.textContent, 'Deposit Credited to Wallet');
        assert.match(fallback.els.topupClaimConfirmationMsg.textContent, /available balance/i);
        assert.strictEqual(fallback.els.topupConfirmedCtaContainer.children.length, 1);
        assert.strictEqual(fallback.els.topupConfirmedCtaContainer.children[0].href, '/wallet/');

        // Case B: single_lesson_ready transitions to Book Lesson Now CTA
        const single = setupWallet();
        single.ctrl.openExternalOrder({
            order_id: 100,
            order_purpose: 'SINGLE_LESSON_TOPUP',
            target_lesson_option: 'trial',
            amount: '5.00',
            currency: 'USD',
            network: 'BSC (BEP-20)',
            address: '0x1234000000000000000000000000000000000000',
            qr_data_uri: 'data:image/png;base64,AA==',
            expires_at: new Date(Date.now() + 600000).toISOString(),
            expires_in_seconds: 600,
        });
        await single.doc.dispatchEvent({
            type: 'tutor:topup:updated',
            detail: {
                order_id: 100,
                status: 'COMPLETED',
                order_purpose: 'SINGLE_LESSON_TOPUP',
                fulfillment_outcome: 'single_lesson_ready',
                target_lesson_option: 'trial',
                redirect_url: '/dashboard/student/booking/?lesson_option=trial',
            },
        });
        assert.strictEqual(single.els.topupConfirmedTitle.textContent, 'Deposit Verified — Ready to Book');
        assert.strictEqual(single.els.topupConfirmedCtaContainer.children[0].textContent, 'Book Lesson Now');
        assert.strictEqual(
            single.els.topupConfirmedCtaContainer.children[0].href,
            '/dashboard/student/booking/?lesson_option=trial'
        );
    });

    test('My Packages cancel preview resets stale values and executes cancellation cleanly without Terms gate', async () => {
        const els = {
            cancelPackageModal: new MockEl('DIV', 'cancelPackageModal'),
            cancelPackageErrorAlert: new MockEl('DIV', 'cancelPackageErrorAlert'),
            cancelPkgTitle: new MockEl('TD', 'cancelPkgTitle'),
            cancelPkgTotalPaid: new MockEl('TD', 'cancelPkgTotalPaid'),
            cancelPkgUsedRegular: new MockEl('TD', 'cancelPkgUsedRegular'),
            cancelPkgAdjustment: new MockEl('TD', 'cancelPkgAdjustment'),
            cancelPkgRefundAmount: new MockEl('TD', 'cancelPkgRefundAmount'),
            cancelPkgBlockReasonAlert: new MockEl('DIV', 'cancelPkgBlockReasonAlert'),
            confirmCancelPackageBtn: new MockEl('BUTTON', 'confirmCancelPackageBtn'),
        };
        els.cancelPkgTitle.textContent = 'Stale Pack';
        els.cancelPkgRefundAmount.textContent = '$999.00';

        const doc = buildDoc(els);
        const win = buildMockWindow();
        let reloaded = false;
        win.location.reload = () => { reloaded = true; };

        const ctrl = packageCheckout.initPackageCheckout(doc, win);
        global.fetch = async () => ({
            ok: true,
            status: 200,
            json: async () => ({
                success: true,
                title: '5-Lesson Pack (50 min)',
                total_paid: '95.00',
                used_at_regular: '20.00',
                discount_adjustment: '1.00',
                refund_amount: '75.00',
                can_cancel: true,
                cancel_url: '/packages/my/5/cancel/',
            }),
        });

        await ctrl.myPackages.openCancelPreview('/packages/my/5/preview/', '/packages/my/5/cancel/');
        assert.strictEqual(els.cancelPkgTitle.textContent, '5-Lesson Pack (50 min)');
        assert.strictEqual(els.cancelPkgRefundAmount.textContent, '$75.00');
        assert.strictEqual(els.confirmCancelPackageBtn.disabled, false);

        global.fetch = async (url, init) => {
            assert.strictEqual(url, '/packages/my/5/cancel/');
            assert.strictEqual(init.method, 'POST');
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, refund_amount: '75.00' }),
            };
        };
        await els.confirmCancelPackageBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(reloaded, true);
    });

    test('booking confirmation modal embeds source selector and dynamically toggles Price between 1 Package Credit and cash rate', async () => {
        const option50Card = new MockEl('DIV');
        option50Card.dataset.lessonOption = 'regular_50';
        option50Card.dataset.duration = '50';
        option50Card.dataset.priceDisplay = '$12.00';
        option50Card.dataset.durationDisplay = '50 min';
        option50Card.dataset.lessonTypeDisplay = 'Regular Lesson';
        option50Card.dataset.title = '50-Minute Lesson';
        option50Card.classList.add('selected', 'lesson-option-card');

        const els = {
            bookingPaymentSourceSelector: new MockEl('SELECT', 'bookingPaymentSourceSelector'),
            bookingPaymentSourcesData: new MockEl('SCRIPT', 'bookingPaymentSourcesData'),
            dayPicker: new MockEl('DIV', 'dayPicker'),
            confirmBookingModal: new MockEl('DIV', 'confirmBookingModal'),
            confirmBookingBtn: new MockEl('BUTTON', 'confirmBookingBtn'),
            modalLessonPrice: new MockEl('TD', 'modalLessonPrice'),
            modalFundingSourceRow: new MockEl('TR', 'modalFundingSourceRow'),
            modalFundingSource: new MockEl('DIV', 'modalFundingSource'),
            modalFundingSourceHorizon: new MockEl('DIV', 'modalFundingSourceHorizon'),
            __qsMap: {
                '.lesson-option-card.selected': option50Card,
            },
        };
        els.dayPicker.dataset.currentDuration = '50';
        els.dayPicker.dataset.selectedLessonOption = 'regular_50';
        els.dayPicker.dataset.bookSlotUrl = '/booking/book-slot/';
        els.dayPicker.dataset.termsRequired = 'false';
        els.dayPicker.dataset.termsAccepted = 'true';
        els.bookingPaymentSourcesData.textContent = JSON.stringify({
            packages_by_duration: {
                '50': [
                    {
                        id: 42,
                        option_label: '5-Lesson Pack (3 credits left · Expires Dec 20)',
                        horizon_label: 'Book lessons up to Dec 27, 2026',
                    },
                ],
                '25': [
                    {
                        id: 51,
                        option_label: '10-Lesson Pack (25m)',
                        horizon_label: 'Book lessons up to Jan 15, 2027',
                    },
                    {
                        id: 52,
                        option_label: 'Custom 25m Pack',
                        horizon_label: 'Book lessons up to Feb 15, 2027',
                    },
                ],
            },
            wallet_available_balance: '0.00',
            wallet_covers_25: true,
            wallet_covers_50: false,
            preselected_package_id: 52,
        });

        const origDoc = global.document;
        const origWin = global.window;
        const origBoot = global.bootstrap;
        const origCsrfFetch = global.window ? global.window.csrfFetch : undefined;

        const doc = buildDoc(els);
        const win = buildMockWindow();
        win.location = { href: '', assign() {}, reload() {} };
        let submittedBody = '';
        global.fetch = async (_url, init) => {
            submittedBody = init.body;
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, redirect_url: '/dashboard/student/' }),
            };
        };
        global.document = doc;
        global.window = win;
        global.bootstrap = win.bootstrap;

        try {
            // Clicking a 50m slot (1 package + $0.00 wallet): selector hidden, static label + 1 Package Credit shown
            mainModule.initBookingModal();
            const slotBtn = new MockEl('BUTTON');
            slotBtn.dataset.startAt = '2026-12-10T10:00:00Z';
            slotBtn.dataset.weekday = 'Thu, Dec 10';
            slotBtn.dataset.start = '10:00';
            slotBtn.dataset.end = '10:50';
            await doc.dispatchEvent({
                type: 'click',
                target: {
                    closest(sel) {
                        return sel === '.slot-open' ? slotBtn : null;
                    },
                },
            });
            assert.strictEqual(els.modalFundingSourceRow.classList.contains('d-none'), false);
            assert.strictEqual(els.bookingPaymentSourceSelector.classList.contains('d-none'), true);
            assert.match(els.modalFundingSource.textContent, /Package Credit · 5-Lesson Pack/);
            assert.strictEqual(els.modalLessonPrice.textContent, '1 Package Credit');
            assert.strictEqual(els.modalFundingSourceHorizon.textContent, 'Book lessons up to Dec 27, 2026');
            assert.strictEqual(els.confirmBookingBtn.dataset.studentPackageId, '42');

            await els.confirmBookingBtn.dispatchEvent({ type: 'click' });
            assert.match(submittedBody, /student_package_id=42/);

            // Multi-source 25m tab: dropdown shown inside modal, preselected_package_id active, toggling to wallet restores $12.00
            option50Card.dataset.lessonOption = 'regular_25';
            option50Card.dataset.duration = '25';
            els.dayPicker.dataset.currentDuration = '25';
            await doc.dispatchEvent({
                type: 'click',
                target: {
                    closest(sel) {
                        return sel === '.slot-open' ? slotBtn : null;
                    },
                },
            });
            assert.strictEqual(els.bookingPaymentSourceSelector.classList.contains('d-none'), false);
            assert.strictEqual(els.bookingPaymentSourceSelector.value, '52');
            assert.strictEqual(els.modalLessonPrice.textContent, '1 Package Credit');
            assert.strictEqual(els.modalFundingSourceHorizon.textContent, 'Book lessons up to Feb 15, 2027');

            els.bookingPaymentSourceSelector.selectedIndex = 2;
            els.bookingPaymentSourceSelector.value = 'wallet';
            await els.bookingPaymentSourceSelector.dispatchEvent({ type: 'change' });
            assert.strictEqual(els.modalLessonPrice.textContent, '$12.00');
            assert.strictEqual(els.modalFundingSourceHorizon.textContent, '');
            assert.strictEqual(els.confirmBookingBtn.dataset.studentPackageId, 'wallet');
        } finally {
            global.document = origDoc;
            global.window = origWin;
            global.bootstrap = origBoot;
            delete global.csrfFetch;
            if (origWin && origCsrfFetch !== undefined) origWin.csrfFetch = origCsrfFetch;
        }
    });

    test('Teacher Packages JS toggles offer active state, validates/extends expiry, and handles clawback preview errors cleanly', async () => {
        const badgeEl = new MockEl('SPAN');
        badgeEl.className = 'badge offer-status-badge bg-success-subtle text-success';
        badgeEl.textContent = 'Active';
        const toggleBtn = new MockEl('BUTTON');
        toggleBtn.textContent = 'Deactivate';
        toggleBtn.dataset.toggleUrl = '/packages/teacher/offers/7/toggle/';
        toggleBtn.__closestMap = {
            'tr': {
                querySelector(sel) {
                    return sel === '.offer-status-badge' ? badgeEl : null;
                },
            },
            '.btn-toggle-offer-active': toggleBtn,
        };

        const pkgStatusBadge = new MockEl('SPAN');
        pkgStatusBadge.textContent = 'Expired';
        const pkgExpiryCell = new MockEl('TD');
        pkgExpiryCell.textContent = 'Dec 01, 2026';

        const els = {
            createCustomOfferModal: new MockEl('DIV', 'createCustomOfferModal'),
            extendExpiryModal: new MockEl('DIV', 'extendExpiryModal'),
            extendExpiryForm: new MockEl('FORM', 'extendExpiryForm'),
            extendExpiryErrorAlert: new MockEl('DIV', 'extendExpiryErrorAlert'),
            extendExpiryDateInput: new MockEl('INPUT', 'extendExpiryDateInput'),
            extendExpiryReasonInput: new MockEl('INPUT', 'extendExpiryReasonInput'),
            extendExpirySubmitBtn: new MockEl('BUTTON', 'extendExpirySubmitBtn'),
            teacherClawbackPreviewModal: new MockEl('DIV', 'teacherClawbackPreviewModal'),
            teacherClawbackErrorAlert: new MockEl('DIV', 'teacherClawbackErrorAlert'),
            teacherClawbackStudentMeta: new MockEl('DIV', 'teacherClawbackStudentMeta'),
            teacherClawbackTotalPaid: new MockEl('TD', 'teacherClawbackTotalPaid'),
            teacherClawbackUsedRegular: new MockEl('TD', 'teacherClawbackUsedRegular'),
            teacherClawbackAmount: new MockEl('TD', 'teacherClawbackAmount'),
            teacherClawbackRefund: new MockEl('TD', 'teacherClawbackRefund'),
            teacherClawbackBlockNote: new MockEl('DIV', 'teacherClawbackBlockNote'),
            __qsMap: {
                '[data-pkg-status-badge="19"]': pkgStatusBadge,
                '[data-pkg-expiry-cell="19"]': pkgExpiryCell,
            },
        };
        const doc = buildDoc(els);
        const win = buildMockWindow();
        const ctrl = teacherPackages.initTeacherPackages(doc, win);
        // Second init must be a no-op because of duplicate-binding guard
        assert.strictEqual(teacherPackages.initTeacherPackages(doc, win), null);

        global.fetch = async () => ({
            ok: true,
            status: 200,
            json: async () => ({ success: true, is_active: false }),
        });
        await ctrl.toggleOfferActive(toggleBtn);
        assert.strictEqual(badgeEl.textContent, 'Archived');
        assert.strictEqual(toggleBtn.textContent, 'Activate');

        els.extendExpiryForm.setAttribute('action', '/packages/teacher/student-packages/19/extend/');
        els.extendExpiryDateInput.value = '2027-01-30';
        els.extendExpiryReasonInput.value = '   ';
        global.fetch = async () => ({
            ok: false,
            status: 400,
            json: async () => ({ success: false, error: 'Reason is required.' }),
        });
        const badExt = await ctrl.submitExtendExpiry();
        assert.strictEqual(badExt.ok, false);
        assert.strictEqual(els.extendExpiryErrorAlert.textContent, 'Reason is required.');

        els.extendExpiryReasonInput.value = 'Illness';
        global.fetch = async () => ({
            ok: true,
            status: 200,
            json: async () => ({
                success: true,
                package_id: 19,
                status_display: 'Active',
                expires_at_display: 'Jan 30, 2027',
            }),
        });
        const okExt = await ctrl.submitExtendExpiry();
        assert.strictEqual(okExt.ok, true);
        assert.strictEqual(pkgStatusBadge.textContent, 'Active');
        assert.strictEqual(pkgExpiryCell.textContent, 'Jan 30, 2027');

        // Stale fields reset + graceful error alert when preview network fails
        els.teacherClawbackRefund.textContent = '$88.00';
        global.fetch = async () => { throw new Error('boom'); };
        const failedPreview = await ctrl.openClawbackPreview('/packages/teacher/student-packages/19/clawback/');
        assert.strictEqual(failedPreview, null);
        assert.strictEqual(els.teacherClawbackRefund.textContent, '$0.00');
        assert.strictEqual(els.teacherClawbackErrorAlert.classList.contains('d-none'), false);
    });

    test('Teacher Packages searchable student picker opens on focus/click, stays open while selecting, filters live, and closes on outside click or Escape without closing modal', async () => {
        function makeStudentRow(id, labelText, checked) {
            const li = new MockEl('LI');
            const label = new MockEl('LABEL');
            label.textContent = labelText;
            const cb = new MockEl('INPUT');
            cb.value = String(id);
            cb.checked = checked;
            cb.__closestMap = { 'li': li, 'label': label };
            return { li, label, cb };
        }
        const row1 = makeStudentRow(1, 'Alice Smith (@alice) · alice@example.com', true);
        const row2 = makeStudentRow(2, 'Bob Jones (@bob) · bob@example.com', false);
        const pickerWrap = new MockEl('DIV', 'eligibleStudentsPickerWrap');
        const searchInput = new MockEl('INPUT', 'eligibleStudentsSearchInput');
        const checklist = new MockEl('DIV', 'eligibleStudentsChecklist');
        checklist.classList.add('d-none');
        checklist.querySelectorAll = (sel) => (
            sel === '.eligible-student-checkbox' ? [row1.cb, row2.cb] : []
        );
        pickerWrap.contains = (target) => (
            target === pickerWrap
            || target === searchInput
            || target === checklist
            || target === row1.cb
            || target === row2.cb
        );

        const els = {
            createCustomOfferModal: new MockEl('DIV', 'createCustomOfferModal'),
            eligibleStudentsPickerWrap: pickerWrap,
            eligibleStudentsSearchInput: searchInput,
            eligibleStudentsChecklist: checklist,
            eligibleStudentsSelectedCount: new MockEl('SPAN', 'eligibleStudentsSelectedCount'),
            eligibleStudentsSelectedChips: new MockEl('DIV', 'eligibleStudentsSelectedChips'),
            eligibleStudentsEmptyNote: new MockEl('DIV', 'eligibleStudentsEmptyNote'),
        };
        const doc = buildDoc(els);
        const win = buildMockWindow();
        const ctrl = teacherPackages.initTeacherPackages(doc, win);

        // Closed by default with selected chip & count synced
        assert.strictEqual(ctrl.studentPicker.isOpen(), false);
        assert.strictEqual(checklist.classList.contains('d-none'), true);
        assert.strictEqual(els.eligibleStudentsSelectedCount.textContent, '1 selected');
        assert.strictEqual(els.eligibleStudentsSelectedChips.children.length, 1);

        // Focus opens dropdown
        await searchInput.dispatchEvent({ type: 'focus' });
        assert.strictEqual(ctrl.studentPicker.isOpen(), true);
        assert.strictEqual(checklist.classList.contains('d-none'), false);
        assert.strictEqual(searchInput.getAttribute('aria-expanded'), 'true');

        // Live filtering narrows visible rows and toggles empty state
        searchInput.value = 'bob';
        await searchInput.dispatchEvent({ type: 'input' });
        assert.strictEqual(row1.li.classList.contains('d-none'), true);
        assert.strictEqual(row2.li.classList.contains('d-none'), false);

        // Clicking/toggling student checkbox updates chips while keeping dropdown OPEN
        row2.cb.checked = true;
        await checklist.dispatchEvent({ type: 'change', target: row2.cb });
        await doc.dispatchEvent({ type: 'click', target: row2.cb });
        assert.strictEqual(ctrl.studentPicker.isOpen(), true);
        assert.strictEqual(els.eligibleStudentsSelectedCount.textContent, '2 selected');
        assert.strictEqual(els.eligibleStudentsSelectedChips.children.length, 2);

        searchInput.value = 'zzz-none';
        await searchInput.dispatchEvent({ type: 'input' });
        assert.strictEqual(els.eligibleStudentsEmptyNote.classList.contains('d-none'), false);

        // Pressing Escape while open closes ONLY the dropdown and halts propagation to modal
        let escapePrevented = false;
        let escapeStopped = false;
        await doc.dispatchEvent({
            type: 'keydown',
            key: 'Escape',
            preventDefault() { escapePrevented = true; },
            stopPropagation() { escapeStopped = true; },
            stopImmediatePropagation() { escapeStopped = true; },
        });
        assert.strictEqual(escapePrevented, true);
        assert.strictEqual(escapeStopped, true);
        assert.strictEqual(ctrl.studentPicker.isOpen(), false);

        // Clicking search input re-opens, then clicking outside closes it
        await searchInput.dispatchEvent({ type: 'click' });
        assert.strictEqual(ctrl.studentPicker.isOpen(), true);
        await doc.dispatchEvent({ type: 'click', target: new MockEl('DIV', 'outside') });
        assert.strictEqual(ctrl.studentPicker.isOpen(), false);

        // Clicking selected chip unchecks Alice and updates count
        await els.eligibleStudentsSelectedChips.children[0].dispatchEvent({ type: 'click', stopPropagation() {} });
        assert.strictEqual(row1.cb.checked, false);
        assert.strictEqual(els.eligibleStudentsSelectedCount.textContent, '1 selected');
    });

    test('clicking [data-checkout-offer] inside #browsePackagesModal hides browse modal and opens checkout preview', async () => {
        const browseModal = new MockEl('DIV', 'browsePackagesModal');
        let browseHidden = false;
        const mockWindow = {
            bootstrap: {
                Modal: {
                    getOrCreateInstance() {
                        return { show() {}, hide() {} };
                    },
                    getInstance(el) {
                        if (el === browseModal) {
                            return { hide() { browseHidden = true; } };
                        }
                        return null;
                    },
                },
            },
        };

        const offerBtn = new MockEl('BUTTON');
        offerBtn.dataset.checkoutOffer = '21';
        offerBtn.closest = (sel) => {
            if (sel === '[data-checkout-offer]') return offerBtn;
            if (sel === '#browsePackagesModal') return browseModal;
            return null;
        };

        const doc = buildDoc({
            packageCheckoutModal: new MockEl('DIV', 'packageCheckoutModal'),
            checkoutLoadingState: new MockEl('DIV', 'checkoutLoadingState'),
            checkoutErrorAlert: new MockEl('DIV', 'checkoutErrorAlert'),
            checkoutBodyContent: new MockEl('DIV', 'checkoutBodyContent'),
            checkoutItemTitle: new MockEl('H6', 'checkoutItemTitle'),
            checkoutItemMeta: new MockEl('DIV', 'checkoutItemMeta'),
            checkoutTotalPrice: new MockEl('SPAN', 'checkoutTotalPrice'),
            checkoutAvailableBalance: new MockEl('SPAN', 'checkoutAvailableBalance'),
            checkoutSufficientBox: new MockEl('DIV', 'checkoutSufficientBox'),
            checkoutRemainingAfter: new MockEl('SPAN', 'checkoutRemainingAfter'),
            checkoutShortfallBox: new MockEl('DIV', 'checkoutShortfallBox'),
            checkoutShortfallAmount: new MockEl('SPAN', 'checkoutShortfallAmount'),
            checkoutOrderAmount: new MockEl('SPAN', 'checkoutOrderAmount'),
            checkoutDustFloorNote: new MockEl('DIV', 'checkoutDustFloorNote'),
            checkoutQuickFill20Box: new MockEl('DIV', 'checkoutQuickFill20Box'),
            checkoutSuccessBox: new MockEl('DIV', 'checkoutSuccessBox'),
            checkoutSuccessTitle: new MockEl('H5', 'checkoutSuccessTitle'),
            checkoutSuccessMsg: new MockEl('P', 'checkoutSuccessMsg'),
            checkoutSuccessBalanceMeta: new MockEl('DIV', 'checkoutSuccessBalanceMeta'),
            checkoutConfirmWalletBtn: new MockEl('BUTTON', 'checkoutConfirmWalletBtn'),
            checkoutPayShortfallBtn: new MockEl('BUTTON', 'checkoutPayShortfallBtn'),
        });
        doc.getElementById('packageCheckoutModal').dataset.offerPreviewTemplate = '/packages/offers/999999/checkout-preview/';
        doc.getElementById('packageCheckoutModal').dataset.termsRequired = 'false';
        global.document = doc;

        const fetchedUrls = [];
        global.fetch = async (url) => {
            fetchedUrls.push(url);
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    order_purpose: 'PACKAGE_CHECKOUT',
                    offer: { id: 21, title: '5-Lesson Pack', total_credits: 5, duration_minutes: 50, validity_days: 90, total_price: '95.00' },
                    wallet_available_balance: '100.00',
                    shortfall: '0.00',
                    order_amount: '0.00',
                    sufficient_wallet: true,
                    wallet_purchase_url: '/packages/offers/21/purchase-wallet/',
                }),
            };
        };

        packageCheckout.initPackageCheckout(doc, mockWindow);
        await doc.dispatchEvent({ type: 'click', target: offerBtn });

        assert.strictEqual(browseHidden, true);
        assert.deepStrictEqual(fetchedUrls, ['/packages/offers/21/checkout-preview/']);
    });

    test('checkout modal shows Ready to Book for full-wallet single lessons, conditional $20 tip, and partial balance reassurance', async () => {
        const els = {
            packageCheckoutModal: new MockEl('DIV', 'packageCheckoutModal'),
            checkoutHeaderText: new MockEl('DIV', 'checkoutHeaderText'),
            packageCheckoutModalLabel: new MockEl('H5', 'packageCheckoutModalLabel'),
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
            checkoutRemainingBalanceRow: new MockEl('TR', 'checkoutRemainingBalanceRow'),
            checkoutRemainingBalance: new MockEl('TD', 'checkoutRemainingBalance'),
            checkoutPartialBalanceNote: new MockEl('DIV', 'checkoutPartialBalanceNote'),
            checkoutDustFloorNote: new MockEl('DIV', 'checkoutDustFloorNote'),
            checkoutQuickFill20Box: new MockEl('DIV', 'checkoutQuickFill20Box'),
            checkoutQuickFill20Text: new MockEl('DIV', 'checkoutQuickFill20Text'),
            checkoutQuickFill20Btn: new MockEl('BUTTON', 'checkoutQuickFill20Btn'),
            checkoutSuccessBox: new MockEl('DIV', 'checkoutSuccessBox'),
            checkoutFooterActions: new MockEl('DIV', 'checkoutFooterActions'),
            checkoutConfirmWalletBtn: new MockEl('BUTTON', 'checkoutConfirmWalletBtn'),
            checkoutBookDirectBtn: new MockEl('A', 'checkoutBookDirectBtn'),
            checkoutPayShortfallBtn: new MockEl('BUTTON', 'checkoutPayShortfallBtn'),
        };
        const doc = buildDoc(els);
        const win = buildMockWindow();
        const ctrl = packageCheckout.initPackageCheckout(doc, win);

        let mode = 'single_full';
        global.fetch = async () => {
            if (mode === 'single_full') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        checkout_kind: 'single',
                        title: '50-Min Regular Lesson',
                        duration_minutes: 50,
                        total_price: '20.00',
                        available_balance: '25.00',
                        order_amount: '0.00',
                        wallet_covers_full: true,
                        offer_quick_fill_20: false,
                        has_active_address: true,
                        booking_url: '/dashboard/student/booking/?lesson_option=regular_50',
                    }),
                };
            }
            if (mode === 'single_partial') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        checkout_kind: 'single',
                        title: '50-Min Regular Lesson',
                        duration_minutes: 50,
                        total_price: '20.00',
                        available_balance: '10.00',
                        order_amount: '10.00',
                        wallet_covers_full: false,
                        offer_quick_fill_20: true,
                        has_active_address: true,
                    }),
                };
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    checkout_kind: 'package',
                    order_purpose: 'PACKAGE_CHECKOUT',
                    offer: { id: 9, title: '3-Lesson Pack', lesson_count: 3, duration_minutes: 25, validity_days: 60 },
                    total_price: '36.00',
                    available_balance: '0.00',
                    order_amount: '36.00',
                    wallet_covers_full: false,
                    offer_quick_fill_20: true,
                    has_active_address: true,
                }),
            };
        };

        // 1) Full-wallet single lesson -> "Ready to Book" and no partial note
        await ctrl.storefront.openPreview('/packages/single-lesson/regular_50/checkout-preview/', false);
        assert.strictEqual(els.packageCheckoutModalLabel.textContent, 'Ready to Book');
        assert.strictEqual(els.checkoutPartialBalanceNote.classList.contains('d-none'), true);

        // 2) Partial-wallet single lesson -> "Complete Checkout", partial note visible, single-lesson $20 tip
        mode = 'single_partial';
        await ctrl.storefront.openPreview('/packages/single-lesson/regular_50/checkout-preview/', false);
        assert.strictEqual(els.packageCheckoutModalLabel.textContent, 'Complete Checkout');
        assert.strictEqual(els.checkoutPartialBalanceNote.classList.contains('d-none'), false);
        assert.strictEqual(
            els.checkoutPartialBalanceNote.textContent,
            'Your available wallet balance ($10.00) will be applied automatically once the transfer confirms.'
        );
        assert.doesNotMatch(els.checkoutQuickFill20Text.textContent, /package activates automatically/i);
        assert.match(els.checkoutQuickFill20Text.textContent, /credited automatically|book right away/i);
        assert.match(els.checkoutQuickFill20Btn.textContent, /book \+ keep remainder/i);

        // 3) Zero-balance package checkout -> partial note hidden, package $20 tip shown
        mode = 'package_zero';
        await ctrl.storefront.openPreview('/packages/offers/9/checkout-preview/', false);
        assert.strictEqual(els.packageCheckoutModalLabel.textContent, 'Complete Checkout');
        assert.strictEqual(els.checkoutPartialBalanceNote.classList.contains('d-none'), true);
        assert.match(els.checkoutQuickFill20Text.textContent, /package activates automatically/i);
        assert.match(els.checkoutQuickFill20Btn.textContent, /buy \+ keep remainder/i);
    });
});
