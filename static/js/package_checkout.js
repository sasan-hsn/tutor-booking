/**
 * package_checkout.js - Storefront Hybrid Package & Single-Lesson Checkout Modal
 * controller and Student "My Packages" cancellation preview controller.
 */

(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        root.PackageCheckout = factory();
    }
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    function getCsrfToken(doc) {
        if (!doc || !doc.cookie) return '';
        const cookies = doc.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, 10) === 'csrftoken=') {
                return decodeURIComponent(cookie.substring(10));
            }
        }
        return '';
    }

    function toggleModal(modalEl, win, action) {
        if (
            modalEl
            && win
            && win.bootstrap
            && win.bootstrap.Modal
            && typeof win.bootstrap.Modal.getOrCreateInstance === 'function'
        ) {
            const instance = win.bootstrap.Modal.getOrCreateInstance(modalEl);
            if (instance && typeof instance[action] === 'function') {
                instance[action]();
            }
        }
    }

    function setAlert(el, msg) {
        if (!el) return;
        el.textContent = msg || '';
        if (el.classList) {
            el.classList.toggle('d-none', !msg);
        }
    }

    function toggleEl(el, show) {
        if (!el || !el.classList) return;
        el.classList.toggle('d-none', !show);
    }

    function initPackageCheckout(doc, win, options) {
        const documentRef = doc || (typeof document !== 'undefined' ? document : null);
        const windowRef = win || (typeof window !== 'undefined' ? window : null);
        if (!documentRef) return null;

        const opts = options || {};
        const walletController = opts.walletController || null;

        const checkoutModal = documentRef.getElementById('packageCheckoutModal');
        const cancelPkgModal = documentRef.getElementById('cancelPackageModal');

        const state = {
            currentPreview: null,
            activeTriggerWasAutoBuy: false,
            previewRequestSeq: 0,
        };

        function getTermsOpener() {
            if (typeof opts.openTermsAcceptanceModal === 'function') {
                return opts.openTermsAcceptanceModal;
            }
            if (windowRef && typeof windowRef.openTermsAcceptanceModal === 'function') {
                return windowRef.openTermsAcceptanceModal;
            }
            return null;
        }

        function syncNavbarWalletBalance(payload) {
            if (!payload) return;
            const badgeAvail = documentRef.getElementById('navbarWalletAmount');
            if (badgeAvail && payload.available_balance !== undefined) {
                badgeAvail.textContent = `$${payload.available_balance}`;
            }
        }

        function syncTermsAcceptedFlags() {
            if (checkoutModal && checkoutModal.dataset) {
                checkoutModal.dataset.termsAccepted = 'true';
            }
            const topUpModal = documentRef.getElementById('topUpModal');
            if (topUpModal && topUpModal.dataset) {
                topUpModal.dataset.termsAccepted = 'true';
            }
        }

        function initStorefrontCheckout() {
            if (!checkoutModal) return null;
            if (checkoutModal.dataset.checkoutBound === 'true') return null;
            checkoutModal.dataset.checkoutBound = 'true';

            const els = {
                errorAlert: documentRef.getElementById('checkoutErrorAlert'),
                conflictAction: documentRef.getElementById('checkoutConflictAction'),
                loadingState: documentRef.getElementById('checkoutLoadingState'),
                summaryContent: documentRef.getElementById('checkoutSummaryContent'),
                headerText: documentRef.getElementById('checkoutHeaderText'),
                modalTitle: documentRef.getElementById('packageCheckoutModalLabel'),
                subtitle: documentRef.getElementById('checkoutSubtitle'),
                itemTitle: documentRef.getElementById('checkoutItemTitle'),
                itemMeta: documentRef.getElementById('checkoutItemMeta'),
                totalPrice: documentRef.getElementById('checkoutTotalPrice'),
                availableBalance: documentRef.getElementById('checkoutAvailableBalance'),
                amountDue: documentRef.getElementById('checkoutAmountDue'),
                remainingBalanceRow: documentRef.getElementById('checkoutRemainingBalanceRow'),
                remainingBalance: documentRef.getElementById('checkoutRemainingBalance'),
                partialBalanceNote: documentRef.getElementById('checkoutPartialBalanceNote'),
                dustFloorNote: documentRef.getElementById('checkoutDustFloorNote'),
                quickFill20Box: documentRef.getElementById('checkoutQuickFill20Box'),
                quickFill20Text: documentRef.getElementById('checkoutQuickFill20Text'),
                quickFill20Btn: documentRef.getElementById('checkoutQuickFill20Btn'),
                successBox: documentRef.getElementById('checkoutSuccessBox'),
                successTitle: documentRef.getElementById('checkoutSuccessTitle'),
                successMsg: documentRef.getElementById('checkoutSuccessMsg'),
                successBalanceMeta: documentRef.getElementById('checkoutSuccessBalanceMeta'),
                successBookBtn: documentRef.getElementById('checkoutSuccessBookBtn'),
                successPackagesBtn: documentRef.getElementById('checkoutSuccessPackagesBtn'),
                footerActions: documentRef.getElementById('checkoutFooterActions'),
                confirmWalletBtn: documentRef.getElementById('checkoutConfirmWalletBtn'),
                bookDirectBtn: documentRef.getElementById('checkoutBookDirectBtn'),
                payShortfallBtn: documentRef.getElementById('checkoutPayShortfallBtn'),
            };

            function resetCheckoutModal() {
                state.currentPreview = null;
                setAlert(els.errorAlert, '');
                toggleEl(els.conflictAction, false);
                toggleEl(els.loadingState, false);
                toggleEl(els.summaryContent, true);
                toggleEl(els.headerText, true);
                toggleEl(els.modalTitle, true);
                toggleEl(els.subtitle, true);
                toggleEl(els.footerActions, true);
                if (els.modalTitle) els.modalTitle.textContent = 'Complete Checkout';
                if (els.subtitle) els.subtitle.textContent = 'Review your balance and confirm';
                toggleEl(els.remainingBalanceRow, false);
                if (els.remainingBalance) els.remainingBalance.textContent = '$0.00';
                toggleEl(els.partialBalanceNote, false);
                if (els.partialBalanceNote) els.partialBalanceNote.textContent = '';
                toggleEl(els.dustFloorNote, false);
                toggleEl(els.quickFill20Box, false);
                toggleEl(els.successBox, false);
                toggleEl(els.successBalanceMeta, false);
                if (els.successBalanceMeta) els.successBalanceMeta.textContent = '';
                toggleEl(els.confirmWalletBtn, false);
                toggleEl(els.bookDirectBtn, false);
                toggleEl(els.payShortfallBtn, false);
                if (els.itemTitle) els.itemTitle.textContent = '';
                if (els.itemMeta) els.itemMeta.textContent = '';
                if (els.totalPrice) els.totalPrice.textContent = '$0.00';
                if (els.availableBalance) els.availableBalance.textContent = '$0.00';
                if (els.amountDue) els.amountDue.textContent = '$0.00';
                if (els.confirmWalletBtn) {
                    els.confirmWalletBtn.disabled = false;
                    els.confirmWalletBtn.textContent = 'Confirm & Buy with Wallet';
                }
                if (els.payShortfallBtn) {
                    els.payShortfallBtn.disabled = false;
                }
                if (els.quickFill20Btn) {
                    els.quickFill20Btn.disabled = false;
                }
            }

            function handleTermsNotAccepted(response, data, actionFn) {
                if (!response || response.status !== 403 || !data || data.error !== 'terms_not_accepted') {
                    return false;
                }
                checkoutModal.dataset.termsAccepted = 'false';
                const opener = getTermsOpener();
                if (!opener) return false;
                toggleModal(checkoutModal, windowRef, 'hide');
                opener(function () {
                    syncTermsAcceptedFlags();
                    toggleModal(checkoutModal, windowRef, 'show');
                    actionFn();
                });
                return true;
            }

            function renderPreview(preview) {
                state.currentPreview = preview;
                toggleEl(els.loadingState, false);
                toggleEl(els.summaryContent, true);
                toggleEl(els.headerText, true);
                toggleEl(els.modalTitle, true);
                toggleEl(els.subtitle, true);
                toggleEl(els.footerActions, true);

                const isPackage = preview.checkout_kind === 'package';
                if (els.modalTitle) {
                    els.modalTitle.textContent = (!isPackage && preview.wallet_covers_full)
                        ? 'Ready to Book'
                        : 'Complete Checkout';
                }

                if (isPackage && preview.offer) {
                    if (els.itemTitle) els.itemTitle.textContent = preview.offer.title;
                    if (els.itemMeta) {
                        const validity = preview.offer.validity_days
                            ? `Valid ${preview.offer.validity_days} days`
                            : 'No expiration';
                        els.itemMeta.textContent =
                            `${preview.offer.lesson_count} lessons · ${preview.offer.duration_minutes} min · ${validity}`;
                    }
                    if (els.subtitle) {
                        els.subtitle.textContent = 'Lesson Package Checkout';
                    }
                } else {
                    if (els.itemTitle) els.itemTitle.textContent = preview.title || 'Single Lesson';
                    if (els.itemMeta) {
                        els.itemMeta.textContent = `${preview.duration_minutes || 25} min · Single lesson`;
                    }
                    if (els.subtitle) {
                        els.subtitle.textContent = 'Single-Lesson Checkout';
                    }
                }

                if (els.totalPrice) els.totalPrice.textContent = `$${preview.total_price}`;
                if (els.availableBalance) els.availableBalance.textContent = `$${preview.available_balance}`;
                if (els.amountDue) {
                    els.amountDue.textContent = preview.wallet_covers_full
                        ? '$0.00 (covered by wallet)'
                        : `$${preview.order_amount}`;
                }
                const showRemainingAfter = Boolean(
                    preview.wallet_covers_full
                    && isPackage
                    && preview.remaining_after_purchase !== undefined
                );
                toggleEl(els.remainingBalanceRow, showRemainingAfter);
                if (els.remainingBalance) {
                    els.remainingBalance.textContent = showRemainingAfter
                        ? `$${preview.remaining_after_purchase}`
                        : '$0.00';
                }

                const availableNum = parseFloat(preview.available_balance || '0');
                const showPartialBalanceNote = Boolean(
                    !preview.wallet_covers_full
                    && Number.isFinite(availableNum)
                    && availableNum > 0
                );
                if (els.partialBalanceNote) {
                    els.partialBalanceNote.textContent = showPartialBalanceNote
                        ? `Your available wallet balance ($${preview.available_balance}) will be applied automatically once the transfer confirms.`
                        : '';
                    toggleEl(els.partialBalanceNote, showPartialBalanceNote);
                }

                toggleEl(els.dustFloorNote, Boolean(preview.is_dust_floored));
                toggleEl(els.quickFill20Box, Boolean(preview.offer_quick_fill_20));
                if (preview.offer_quick_fill_20) {
                    if (els.quickFill20Text) {
                        els.quickFill20Text.textContent = isPackage
                            ? 'Many exchanges have minimum withdrawal amounts or network fees for transfers under $10.00. You can deposit $20.00 instead—your package activates automatically and the rest stays in your Available Balance.'
                            : 'Many exchanges have minimum withdrawal amounts or network fees for transfers under $10.00. You can deposit $20.00 instead—your wallet is credited automatically so you can book right away and keep the rest in your Available Balance.';
                    }
                    if (els.quickFill20Btn) {
                        els.quickFill20Btn.textContent = isPackage
                            ? 'Deposit $20.00 instead (buy + keep remainder in wallet)'
                            : 'Deposit $20.00 instead (book + keep remainder in wallet)';
                    }
                }

                if (preview.is_frozen) {
                    setAlert(
                        els.errorAlert,
                        'Your wallet is currently frozen. New checkouts are paused.'
                    );
                    toggleEl(els.confirmWalletBtn, false);
                    toggleEl(els.bookDirectBtn, false);
                    toggleEl(els.payShortfallBtn, false);
                    return;
                }

                if (preview.wallet_covers_full) {
                    if (preview.checkout_kind === 'package') {
                        toggleEl(els.confirmWalletBtn, true);
                        toggleEl(els.bookDirectBtn, false);
                    } else {
                        if (els.bookDirectBtn && preview.booking_url) {
                            els.bookDirectBtn.href = preview.booking_url;
                        }
                        toggleEl(els.bookDirectBtn, true);
                        toggleEl(els.confirmWalletBtn, false);
                    }
                    toggleEl(els.payShortfallBtn, false);
                    return;
                }

                toggleEl(els.confirmWalletBtn, false);
                toggleEl(els.bookDirectBtn, false);
                if (!preview.has_active_address) {
                    setAlert(
                        els.errorAlert,
                        'Crypto payments are temporarily unavailable because the teacher has not configured a receiving address.'
                    );
                    toggleEl(els.payShortfallBtn, false);
                    toggleEl(els.quickFill20Box, false);
                    return;
                }

                if (els.payShortfallBtn) {
                    els.payShortfallBtn.textContent = `Pay $${preview.order_amount} via USDT (BEP-20)`;
                }
                toggleEl(els.payShortfallBtn, true);
            }

            async function openPreview(url, isAutoBuy) {
                state.previewRequestSeq += 1;
                const requestSeq = state.previewRequestSeq;
                resetCheckoutModal();
                state.activeTriggerWasAutoBuy = Boolean(isAutoBuy);
                toggleEl(els.loadingState, true);
                toggleEl(els.summaryContent, false);
                toggleModal(checkoutModal, windowRef, 'show');

                let response;
                let data = null;
                try {
                    response = await fetch(url, {
                        method: 'GET',
                        headers: {
                            'Accept': 'application/json',
                            'X-Requested-With': 'XMLHttpRequest',
                        },
                    });
                    try {
                        data = await response.json();
                    } catch (_) {
                        data = null;
                    }
                } catch (_) {
                    if (requestSeq !== state.previewRequestSeq) {
                        return { ok: false, status: 0, stale: true };
                    }
                    toggleEl(els.loadingState, false);
                    setAlert(els.errorAlert, 'Network error loading checkout details. Please try again.');
                    return { ok: false, status: 0 };
                }

                if (requestSeq !== state.previewRequestSeq) {
                    return { ok: false, status: 0, stale: true };
                }

                if (response.status === 404) {
                    // Cleanly dismiss without leaking private/inactive offer details
                    toggleEl(els.loadingState, false);
                    if (state.activeTriggerWasAutoBuy) {
                        toggleModal(checkoutModal, windowRef, 'hide');
                    } else {
                        setAlert(els.errorAlert, 'This offer is no longer available.');
                    }
                    return { ok: false, status: 404 };
                }

                if (
                    handleTermsNotAccepted(response, data, function () {
                        openPreview(url, isAutoBuy);
                    })
                ) {
                    return { ok: false, status: 403 };
                }

                if (!response.ok || !data || !data.success) {
                    toggleEl(els.loadingState, false);
                    setAlert(
                        els.errorAlert,
                        (data && data.error) || 'Unable to load checkout details.'
                    );
                    return { ok: false, status: response.status };
                }

                renderPreview(data);
                return { ok: true, status: response.status, data: data };
            }

            function ensureTermsOrRun(actionFn) {
                const termsRequired = checkoutModal.dataset.termsRequired === 'true';
                const termsAccepted = checkoutModal.dataset.termsAccepted === 'true';
                if (termsRequired && !termsAccepted) {
                    const opener = getTermsOpener();
                    if (opener) {
                        toggleModal(checkoutModal, windowRef, 'hide');
                        opener(function () {
                            syncTermsAcceptedFlags();
                            toggleModal(checkoutModal, windowRef, 'show');
                            actionFn();
                        });
                        return false;
                    }
                }
                return true;
            }

            function restoreWalletBtn() {
                if (els.confirmWalletBtn) {
                    els.confirmWalletBtn.disabled = false;
                    els.confirmWalletBtn.textContent = 'Confirm & Buy with Wallet';
                }
            }

            async function submitWalletPurchase() {
                if (!state.currentPreview || !state.currentPreview.wallet_purchase_url) return null;
                if (!ensureTermsOrRun(submitWalletPurchase)) return null;

                setAlert(els.errorAlert, '');
                if (els.confirmWalletBtn) {
                    els.confirmWalletBtn.disabled = true;
                    els.confirmWalletBtn.textContent = 'Activating...';
                }

                function setPackageActivatedToastSuppressed(active) {
                    if (!documentRef || typeof documentRef.dispatchEvent !== 'function') return;
                    const detail = active
                        ? { eventType: 'package_activated', durationMs: 8000 }
                        : { eventType: 'package_activated', active: false };
                    const evt = typeof CustomEvent === 'function'
                        ? new CustomEvent('tutor:suppress-notification-toast', { detail })
                        : { type: 'tutor:suppress-notification-toast', detail };
                    documentRef.dispatchEvent(evt);
                }

                setPackageActivatedToastSuppressed(true);

                let response;
                let data = null;
                try {
                    response = await fetch(state.currentPreview.wallet_purchase_url, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/x-www-form-urlencoded',
                            'Accept': 'application/json',
                            'X-Requested-With': 'XMLHttpRequest',
                            'X-CSRFToken': getCsrfToken(documentRef),
                        },
                        body: '',
                    });
                    try {
                        data = await response.json();
                    } catch (_) {
                        data = null;
                    }
                } catch (_) {
                    setPackageActivatedToastSuppressed(false);
                    restoreWalletBtn();
                    setAlert(els.errorAlert, 'Network error. Please try again.');
                    return { ok: false, status: 0 };
                }

                if (response.status === 403 && data && data.error === 'terms_not_accepted') {
                    setPackageActivatedToastSuppressed(false);
                    restoreWalletBtn();
                    if (handleTermsNotAccepted(response, data, submitWalletPurchase)) {
                        return { ok: false, status: 403 };
                    }
                }

                if (!response.ok || !data || !data.success) {
                    setPackageActivatedToastSuppressed(false);
                    restoreWalletBtn();
                    setAlert(els.errorAlert, (data && data.error) || 'Could not complete purchase.');
                    return { ok: false, status: response.status, data: data };
                }

                syncNavbarWalletBalance(data);
                toggleEl(els.summaryContent, false);
                toggleEl(els.confirmWalletBtn, false);
                toggleEl(els.headerText, false);
                toggleEl(els.modalTitle, false);
                toggleEl(els.subtitle, false);
                toggleEl(els.footerActions, false);
                toggleEl(els.successBox, true);
                if (els.successTitle) els.successTitle.textContent = 'Package Activated!';
                if (els.successMsg) {
                    els.successMsg.textContent =
                        `${data.title} (${data.total_credits} lessons) is now active in your account.`;
                }
                if (els.successBalanceMeta && data.available_balance !== undefined) {
                    els.successBalanceMeta.textContent =
                        `Remaining Available Balance: $${data.available_balance}`;
                    toggleEl(els.successBalanceMeta, true);
                }
                if (els.successBookBtn && (data.booking_url || data.redirect_url)) {
                    els.successBookBtn.href = data.booking_url || data.redirect_url;
                }
                if (els.successPackagesBtn && data.packages_url) {
                    els.successPackagesBtn.href = data.packages_url;
                }
                return { ok: true, status: response.status, data: data };
            }

            async function submitHybridShortfallCheckout(useQuickFill20) {
                const preview = state.currentPreview;
                if (!preview || !preview.topup_initiate_url) return null;

                const rerun = function () {
                    return submitHybridShortfallCheckout(useQuickFill20);
                };
                if (!ensureTermsOrRun(rerun)) return null;

                setAlert(els.errorAlert, '');
                toggleEl(els.conflictAction, false);
                if (els.payShortfallBtn) els.payShortfallBtn.disabled = true;
                if (els.quickFill20Btn) els.quickFill20Btn.disabled = true;

                const params = new URLSearchParams();
                params.set('order_purpose', preview.order_purpose);
                if (preview.order_purpose === 'PACKAGE_CHECKOUT' && preview.offer) {
                    params.set('target_offer_id', String(preview.offer.id));
                } else if (preview.lesson_option) {
                    params.set('target_lesson_option', preview.lesson_option);
                }
                if (useQuickFill20) {
                    params.set('use_quick_fill_20', 'true');
                }

                let response;
                let data = null;
                try {
                    response = await fetch(preview.topup_initiate_url, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/x-www-form-urlencoded',
                            'Accept': 'application/json',
                            'X-Requested-With': 'XMLHttpRequest',
                            'X-CSRFToken': getCsrfToken(documentRef),
                        },
                        body: params.toString(),
                    });
                    try {
                        data = await response.json();
                    } catch (_) {
                        data = null;
                    }
                } catch (_) {
                    if (els.payShortfallBtn) els.payShortfallBtn.disabled = false;
                    if (els.quickFill20Btn) els.quickFill20Btn.disabled = false;
                    setAlert(els.errorAlert, 'Network error. Please try again.');
                    return { ok: false, status: 0 };
                }

                if (els.payShortfallBtn) els.payShortfallBtn.disabled = false;
                if (els.quickFill20Btn) els.quickFill20Btn.disabled = false;

                if (handleTermsNotAccepted(response, data, rerun)) {
                    return { ok: false, status: 403 };
                }

                if (response.status === 409) {
                    setAlert(
                        els.errorAlert,
                        (data && data.error)
                        || 'You already have an active deposit or payment claim in progress. Finish or cancel it in your Wallet before starting a new checkout.'
                    );
                    toggleEl(els.conflictAction, true);
                    return { ok: false, status: 409, data: data };
                }

                if (!response.ok || !data || !data.success) {
                    setAlert(
                        els.errorAlert,
                        (data && data.error) || 'Unable to start payment order. Please try again.'
                    );
                    return { ok: false, status: response.status, data: data };
                }

                toggleModal(checkoutModal, windowRef, 'hide');
                if (walletController && typeof walletController.openExternalOrder === 'function') {
                    walletController.openExternalOrder(data);
                }
                return { ok: true, status: response.status, data: data };
            }

            if (els.confirmWalletBtn) {
                els.confirmWalletBtn.addEventListener('click', submitWalletPurchase);
            }
            if (els.payShortfallBtn) {
                els.payShortfallBtn.addEventListener('click', function () {
                    submitHybridShortfallCheckout(false);
                });
            }
            if (els.quickFill20Btn) {
                els.quickFill20Btn.addEventListener('click', function () {
                    submitHybridShortfallCheckout(true);
                });
            }

            const offerTemplate = checkoutModal.dataset.offerPreviewTemplate || '';
            const singleTemplate = checkoutModal.dataset.singlePreviewTemplate || '';

            function buildOfferPreviewUrl(offerId) {
                return offerTemplate.replace('999999', String(offerId));
            }

            function buildSinglePreviewUrl(option) {
                return singleTemplate.replace('OPTION_PLACEHOLDER', encodeURIComponent(option));
            }

            function maybeCloseBrowseModal(triggerEl) {
                const browseModal = triggerEl && typeof triggerEl.closest === 'function'
                    ? triggerEl.closest('#browsePackagesModal')
                    : null;
                if (browseModal && windowRef.bootstrap && windowRef.bootstrap.Modal) {
                    const instance = windowRef.bootstrap.Modal.getInstance(browseModal);
                    if (instance && typeof instance.hide === 'function') {
                        instance.hide();
                    }
                }
            }

            documentRef.addEventListener('click', function (e) {
                const offerBtn = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('[data-checkout-offer]')
                    : null;
                if (offerBtn) {
                    maybeCloseBrowseModal(offerBtn);
                    openPreview(buildOfferPreviewUrl(offerBtn.dataset.checkoutOffer), false);
                    return;
                }
                const singleBtn = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('[data-checkout-single]')
                    : null;
                if (singleBtn) {
                    maybeCloseBrowseModal(singleBtn);
                    openPreview(buildSinglePreviewUrl(singleBtn.dataset.checkoutSingle), false);
                }
            });

            const ratesContainer = documentRef.getElementById('storefrontRatesContainer');
            if (ratesContainer && ratesContainer.dataset) {
                const autoOffer = ratesContainer.dataset.autoBuyOffer;
                const autoSingle = ratesContainer.dataset.autoBuySingle;
                if (autoOffer) {
                    openPreview(buildOfferPreviewUrl(autoOffer), true);
                } else if (autoSingle) {
                    openPreview(buildSinglePreviewUrl(autoSingle), true);
                }
            }

            return {
                openPreview: openPreview,
                submitWalletPurchase: submitWalletPurchase,
                submitHybridShortfallCheckout: submitHybridShortfallCheckout,
                getState: function () { return state; },
            };
        }

        function initMyPackagesCancel() {
            if (!cancelPkgModal) return null;
            if (cancelPkgModal.dataset.cancelBound === 'true') return null;
            cancelPkgModal.dataset.cancelBound = 'true';

            const els = {
                errorAlert: documentRef.getElementById('cancelPackageErrorAlert'),
                title: documentRef.getElementById('cancelPkgTitle'),
                totalPaid: documentRef.getElementById('cancelPkgTotalPaid'),
                usedRegular: documentRef.getElementById('cancelPkgUsedRegular'),
                adjustment: documentRef.getElementById('cancelPkgAdjustment'),
                refundAmount: documentRef.getElementById('cancelPkgRefundAmount'),
                blockAlert: documentRef.getElementById('cancelPkgBlockReasonAlert'),
                confirmBtn: documentRef.getElementById('confirmCancelPackageBtn'),
            };
            let activeCancelUrl = '';

            function resetCancelPreviewFields() {
                if (els.title) els.title.textContent = '—';
                if (els.totalPaid) els.totalPaid.textContent = '$0.00';
                if (els.usedRegular) els.usedRegular.textContent = '$0.00';
                if (els.adjustment) els.adjustment.textContent = '$0.00';
                if (els.refundAmount) els.refundAmount.textContent = '$0.00';
            }

            async function openCancelPreview(previewUrl, cancelUrl) {
                activeCancelUrl = cancelUrl || '';
                resetCancelPreviewFields();
                setAlert(els.errorAlert, '');
                setAlert(els.blockAlert, '');
                if (els.confirmBtn) els.confirmBtn.disabled = true;
                toggleModal(cancelPkgModal, windowRef, 'show');

                let response;
                let data = null;
                try {
                    response = await fetch(previewUrl, {
                        method: 'GET',
                        headers: {
                            'Accept': 'application/json',
                            'X-Requested-With': 'XMLHttpRequest',
                        },
                    });
                    try {
                        data = await response.json();
                    } catch (_) {
                        data = null;
                    }
                } catch (_) {
                    setAlert(els.errorAlert, 'Network error loading cancellation preview.');
                    return { ok: false, status: 0 };
                }

                if (!response.ok || !data || !data.success) {
                    setAlert(els.errorAlert, (data && data.error) || 'Unable to load refund preview.');
                    return { ok: false, status: response.status, data: data };
                }

                if (els.title) els.title.textContent = data.title;
                if (els.totalPaid) els.totalPaid.textContent = `$${data.total_paid}`;
                if (els.usedRegular) els.usedRegular.textContent = `$${data.used_at_regular}`;
                if (els.adjustment) els.adjustment.textContent = `$${data.discount_adjustment}`;
                if (els.refundAmount) els.refundAmount.textContent = `$${data.refund_amount}`;
                if (!data.can_cancel) {
                    setAlert(els.blockAlert, data.block_reason || 'This package cannot be cancelled.');
                }
                if (els.confirmBtn) {
                    els.confirmBtn.disabled = !data.can_cancel;
                }
                return { ok: true, status: response.status, data: data };
            }

            async function submitPackageCancel() {
                if (!activeCancelUrl) return null;
                if (els.confirmBtn) els.confirmBtn.disabled = true;
                setAlert(els.errorAlert, '');

                let response;
                let data = null;
                try {
                    response = await fetch(activeCancelUrl, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/x-www-form-urlencoded',
                            'Accept': 'application/json',
                            'X-Requested-With': 'XMLHttpRequest',
                            'X-CSRFToken': getCsrfToken(documentRef),
                        },
                        body: '',
                    });
                    try {
                        data = await response.json();
                    } catch (_) {
                        data = null;
                    }
                } catch (_) {
                    if (els.confirmBtn) els.confirmBtn.disabled = false;
                    setAlert(els.errorAlert, 'Network error. Please try again.');
                    return { ok: false, status: 0 };
                }

                if (!response.ok || !data || !data.success) {
                    if (els.confirmBtn) els.confirmBtn.disabled = false;
                    setAlert(els.errorAlert, (data && data.error) || 'Could not cancel package.');
                    return { ok: false, status: response.status, data: data };
                }

                toggleModal(cancelPkgModal, windowRef, 'hide');
                if (windowRef && windowRef.location && typeof windowRef.location.reload === 'function') {
                    windowRef.location.reload();
                }
                return { ok: true, status: response.status, data: data };
            }

            documentRef.addEventListener('click', function (e) {
                const btn = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('.btn-open-cancel-package')
                    : null;
                if (btn && !btn.disabled) {
                    openCancelPreview(btn.dataset.previewUrl, btn.dataset.cancelUrl);
                }
            });

            if (els.confirmBtn) {
                els.confirmBtn.addEventListener('click', submitPackageCancel);
            }

            return {
                openCancelPreview: openCancelPreview,
                submitPackageCancel: submitPackageCancel,
            };
        }

        const storefrontController = initStorefrontCheckout();
        const myPackagesController = initMyPackagesCancel();

        return {
            storefront: storefrontController,
            myPackages: myPackagesController,
        };
    }

    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('DOMContentLoaded', function () {
            let walletCtrl = null;
            if (
                typeof window !== 'undefined'
                && window.StudentWallet
                && typeof window.StudentWallet.initStudentWallet === 'function'
            ) {
                walletCtrl = window.StudentWallet.initStudentWallet(document, window);
            }
            initPackageCheckout(document, window, { walletController: walletCtrl });
        });
    }

    return {
        initPackageCheckout: initPackageCheckout,
    };
}));
