/**
 * student_wallet.js - Student Wallet Top-Up Modal controller handling
 * Terms Acceptance Gate, order creation/reuse, BEP-20 network acknowledgment
 * gating, clipboard copy feedback, and "I Have Paid" claim submission.
 */

(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        root.StudentWallet = factory();
    }
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    const DEFAULT_CLAIM_CONFIRMATION_MSG =
        'Your payment claim has been submitted. The teacher will verify the deposit and credit your account shortly.';
    const POLL_INTERVAL_MS = 3000;
    const STRICT_TXHASH_RE = /^0x[0-9a-f]{64}$/;
    const WALLET_ADDRESS_RE = /^0x[0-9a-f]{40}$/;
    const BSCSCAN_HOSTS = new Set(['bscscan.com', 'www.bscscan.com']);
    const WALLET_ADDRESS_HINT = 'That looks like a wallet address, not a transaction hash.';
    const INVALID_TXHASH_HINT =
        'Enter a valid BSC transaction hash (0x followed by 64 hex characters) or a BscScan transaction URL.';
    const ACTIVE_LOCKED_PAYMENT_STATUSES = new Set([
        'PENDING_VERIFICATION',
        'NEEDS_REVIEW',
        'COMPLETED',
    ]);

    function validateAndNormalizeTxid(rawValue) {
        const cleaned = typeof rawValue === 'string' ? rawValue.trim() : '';
        if (!cleaned) {
            return { valid: false, error: INVALID_TXHASH_HINT };
        }
        let candidate = cleaned.toLowerCase();
        if (candidate.includes('bscscan.com/')) {
            const urlToParse = cleaned.includes('://')
                ? cleaned
                : `https://${cleaned.replace(/^\/+/, '')}`;
            try {
                const parsed = new URL(urlToParse);
                const host = (parsed.hostname || '').toLowerCase();
                if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !BSCSCAN_HOSTS.has(host)) {
                    return { valid: false, error: INVALID_TXHASH_HINT };
                }
                const parts = parsed.pathname.split('/').filter(Boolean);
                if (parts.length === 2 && parts[0].toLowerCase() === 'tx') {
                    candidate = parts[1].toLowerCase();
                } else if (
                    parts.length === 2
                    && parts[0].toLowerCase() === 'address'
                    && WALLET_ADDRESS_RE.test(parts[1].toLowerCase())
                ) {
                    return { valid: false, error: WALLET_ADDRESS_HINT };
                } else {
                    return { valid: false, error: INVALID_TXHASH_HINT };
                }
            } catch (_) {
                return { valid: false, error: INVALID_TXHASH_HINT };
            }
        }
        if (WALLET_ADDRESS_RE.test(candidate)) {
            return { valid: false, error: WALLET_ADDRESS_HINT };
        }
        if (!STRICT_TXHASH_RE.test(candidate)) {
            return { valid: false, error: INVALID_TXHASH_HINT };
        }
        return { valid: true, txhash: candidate };
    }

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

    function setAlert(alertEl, message, variantClass) {
        if (!alertEl) return;
        alertEl.textContent = message || '';
        if (variantClass && alertEl.classList) {
            alertEl.classList.remove('alert-danger', 'alert-success', 'alert-warning', 'alert-info');
            alertEl.classList.add(variantClass);
        }
        if (message) {
            alertEl.classList.remove('d-none');
        } else {
            alertEl.classList.add('d-none');
        }
    }

    async function postWalletForm(doc, url, body, buttonEl, busyLabel, defaultLabel, alertEl) {
        setAlert(alertEl, '');
        if (buttonEl) {
            buttonEl.disabled = true;
            buttonEl.textContent = busyLabel;
        }

        let response;
        let data = null;
        try {
            response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Accept': 'application/json',
                    'X-Requested-With': 'XMLHttpRequest',
                    'X-CSRFToken': getCsrfToken(doc),
                },
                body: body,
            });
            try {
                data = await response.json();
            } catch (_) {
                data = null;
            }
        } catch (_) {
            setAlert(alertEl, 'Network error. Please try again.', 'alert-danger');
            return { networkError: true, ok: false, status: 0, data: null };
        } finally {
            if (buttonEl) {
                buttonEl.disabled = false;
                buttonEl.textContent = defaultLabel;
            }
        }

        return {
            networkError: false,
            ok: response.ok && Boolean(data && data.success),
            status: response.status,
            data: data,
        };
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

    function parseActiveOrderData(doc) {
        const scriptEl = doc.getElementById('topupActiveOrderData');
        if (!scriptEl || !scriptEl.textContent) return null;
        try {
            return JSON.parse(scriptEl.textContent);
        } catch (_) {
            return null;
        }
    }

    function hasTopupQueryParam(win) {
        const search = (win && win.location && win.location.search) || '';
        if (!search) return false;
        const params = new URLSearchParams(search);
        const val = params.get('topup');
        return val === '1' || val === 'true';
    }

    function initStudentWallet(doc, win) {
        const documentRef = doc || (typeof document !== 'undefined' ? document : null);
        const windowRef = win || (typeof window !== 'undefined' ? window : null);
        if (!documentRef) return null;

        const modalEl = documentRef.getElementById('topUpModal');
        if (!modalEl) return null;

        if (modalEl.dataset.walletModalBound === 'true') return null;
        modalEl.dataset.walletModalBound = 'true';

        const elements = {
            modalEl: modalEl,
            modalDialog: documentRef.getElementById('topupModalDialog'),
            errorAlert: documentRef.getElementById('topupErrorAlert'),
            stepAmount: documentRef.getElementById('topupStepAmount'),
            stepInstructions: documentRef.getElementById('topupStepInstructions'),
            stepConfirmed: documentRef.getElementById('topupStepConfirmed'),
            initiateForm: documentRef.getElementById('topupInitiateForm'),
            amountInput: documentRef.getElementById('topupAmountInput'),
            initiateBtn: documentRef.getElementById('initiateTopupBtn'),
            orderLabel: documentRef.getElementById('topupOrderLabel'),
            orderAmountDisplay: documentRef.getElementById('topupOrderAmountDisplay'),
            orderUsdtDisplay: documentRef.getElementById('topupOrderUsdtDisplay'),
            orderExpiresDisplay: documentRef.getElementById('topupOrderExpiresDisplay'),
            orderReusedNote: documentRef.getElementById('topupOrderReusedNote'),
            changeAmountBtn: documentRef.getElementById('changeTopupAmountBtn'),
            copyAmountBtn: documentRef.getElementById('copyTopupAmountBtn'),
            bep20Checkbox: documentRef.getElementById('bep20AckCheckbox'),
            step2Grid: documentRef.getElementById('topupStep2Grid'),
            qrAmountSurface: documentRef.getElementById('topupQrAmountSurface'),
            qrPreview: documentRef.getElementById('topupQrPreview'),
            qrLockOverlay: documentRef.getElementById('topupQrLockOverlay'),
            step2Divider: documentRef.getElementById('topupStep2Divider'),
            depositPreview: documentRef.getElementById('topupDepositPreview'),
            depositLockOverlay: documentRef.getElementById('topupDepositLockOverlay'),
            depositDetails: documentRef.getElementById('topupDepositDetails'),
            qrImg: documentRef.getElementById('topupQrImg'),
            addressInput: documentRef.getElementById('topupDepositAddressText'),
            copyBtn: documentRef.getElementById('copyTopupAddressBtn'),
            activeOrderContainer: documentRef.getElementById('activeTopupOrderContainer'),
            showClaimFormBtn: documentRef.getElementById('showClaimFormBtn'),
            claimForm: documentRef.getElementById('topupClaimForm'),
            claimTxhashInput: documentRef.getElementById('claimTxhashInput'),
            claimPaidAtInput: documentRef.getElementById('claimPaidAtInput'),
            submitClaimBtn: documentRef.getElementById('submitClaimBtn'),
            confirmationTitle: documentRef.getElementById('topupConfirmedTitle'),
            confirmationMsg: documentRef.getElementById('topupClaimConfirmationMsg'),
            confirmationMeta: documentRef.getElementById('topupClaimConfirmationMeta'),
            confirmationCtaContainer: documentRef.getElementById('topupConfirmedCtaContainer'),
            bep20Gate: documentRef.getElementById('topupBep20Gate'),
            withdrawalFeeNote: documentRef.getElementById('topupWithdrawalFeeNote'),
            exactOrderAmountNote: documentRef.getElementById('topupExactOrderAmountNote'),
            txidSection: documentRef.getElementById('topupTxidSection'),
            txidForm: documentRef.getElementById('topupTxidForm'),
            txidInput: documentRef.getElementById('txidInput'),
            txidValidationHint: documentRef.getElementById('txidValidationHint'),
            attemptsRemainingBadge: documentRef.getElementById('topupAttemptsRemainingBadge'),
            submitTxidBtn: documentRef.getElementById('submitTxidBtn'),
            manualFallbackToggleWrap: documentRef.getElementById('manualFallbackToggleWrap'),
            showManualClaimFallbackBtn: documentRef.getElementById('showManualClaimFallbackBtn'),
            backToTxidFormBtn: documentRef.getElementById('backToTxidFormBtn'),
            stepVerifying: documentRef.getElementById('topupStepVerifying'),
            verifyingSpinner: documentRef.getElementById('topupVerifyingSpinner'),
            verifyingIcon: documentRef.getElementById('topupVerifyingIcon'),
            verifyingTitle: documentRef.getElementById('topupVerifyingTitle'),
            verifyingMessage: documentRef.getElementById('topupVerifyingMessage'),
            verifyingMeta: documentRef.getElementById('topupVerifyingMeta'),
            verifyingBscscanLink: documentRef.getElementById('topupVerifyingBscscanLink'),
            navbarTopupBtn: documentRef.getElementById('navbarWalletTopupBtn'),
            returnToBookingBanner: documentRef.getElementById('returnToBookingBanner'),
            returnToBookingText: documentRef.getElementById('returnToBookingText'),
            returnToBookingCta: documentRef.getElementById('returnToBookingCta'),
            usdtGuideWrap: documentRef.getElementById('topupUsdtGuideWrap'),
            usdtGuideToggleBtn: documentRef.getElementById('topupUsdtGuideToggleBtn'),
            usdtGuideCloseBtn: documentRef.getElementById('topupUsdtGuideCloseBtn'),
            usdtGuidePanel: documentRef.getElementById('topupUsdtGuidePanel'),
        };

        const amountChips =
            typeof documentRef.querySelectorAll === 'function'
                ? documentRef.querySelectorAll('.topup-amount-chip')
                : [];

        const state = {
            currentOrder: null,
            activePendingOrder: null,
            copyAddressTimer: null,
            copyAmountTimer: null,
            pollTimer: null,
            pollingPaymentId: null,
            openingLateOrder: false,
            instructionsFetchPromise: null,
        };

        function isActivePendingOrderData(orderData) {
            return Boolean(
                orderData
                && !orderData.is_late_order
                && orderData.order_status !== 'EXPIRED'
                && orderData.order_status !== 'CANCELLED'
                && orderData.order_status !== 'REJECTED'
                && orderData.payment_status !== 'COMPLETED'
            );
        }

        function updateActiveOrderScriptTag(orderData) {
            const activeOrderScript = documentRef.getElementById('topupActiveOrderData');
            if (!activeOrderScript) return;
            activeOrderScript.textContent = orderData ? JSON.stringify(orderData) : '';
        }

        function getActiveOrderDisplayMeta(orderData) {
            if (orderData.already_claimed) {
                return {
                    badgeText: 'Claim submitted',
                    badgeClass: 'badge finance-payout-badge finance-payout-processing',
                    actionText: 'View Status',
                    actionIcon: 'bi-eye',
                    canCancel: false,
                };
            }
            if (orderData.payment_status === 'PENDING_VERIFICATION') {
                return {
                    badgeText: 'Checking transfer',
                    badgeClass: 'badge finance-payout-badge finance-payout-processing',
                    actionText: 'View Status',
                    actionIcon: 'bi-eye',
                    canCancel: false,
                };
            }
            if (orderData.payment_status === 'NEEDS_REVIEW') {
                return {
                    badgeText: 'Under teacher review',
                    badgeClass: 'badge finance-payout-badge finance-payout-requested',
                    actionText: 'View Status',
                    actionIcon: 'bi-eye',
                    canCancel: false,
                };
            }
            return {
                badgeText: 'Waiting for transfer',
                badgeClass: 'badge finance-payout-badge finance-payout-requested',
                actionText: 'Continue Payment',
                actionIcon: 'bi-arrow-right-circle',
                canCancel: Boolean(orderData.cancel_url),
            };
        }

        function clearElementChildren(el) {
            if (!el) return;
            if (Array.isArray(el.children) && typeof el.innerHTML === 'string') {
                while (el.children.length > 0) {
                    const last = el.children[el.children.length - 1];
                    if (typeof last.remove === 'function') {
                        last.remove();
                    } else {
                        el.children.pop();
                    }
                }
            }
            el.innerHTML = '';
        }

        function createEl(tag, className, textContent) {
            const el = documentRef.createElement(tag);
            if (className) {
                el.className = className;
                if (el.classList && typeof el.classList.add === 'function') {
                    className.split(/\s+/).filter(Boolean).forEach((cls) => el.classList.add(cls));
                }
            }
            if (textContent !== undefined && textContent !== null) {
                el.textContent = textContent;
            }
            return el;
        }

        function buildActiveOrderSectionEl(orderData) {
            const meta = getActiveOrderDisplayMeta(orderData);
            const section = createEl('section', '', null);
            section.id = 'activeTopupOrderSection';
            section.setAttribute('aria-label', 'Pending Payment');
            section.dataset.orderId = String(orderData.order_id);

            const card = createEl('div', 'card wallet-active-order-card shadow-sm', null);
            const cardBody = createEl('div', 'card-body py-3 px-3', null);

            const errorEl = createEl('div', 'alert alert-danger d-none py-2 px-3 mb-2 small', '');
            errorEl.id = 'activeTopupOrderError';
            errorEl.setAttribute('role', 'alert');
            cardBody.appendChild(errorEl);

            const row = createEl('div', 'd-flex align-items-center justify-content-between flex-wrap gap-3', null);
            const infoCol = createEl('div', '', null);

            const titleRow = createEl('div', 'd-flex align-items-center flex-wrap gap-2 mb-1', null);
            const titleEl = createEl(
                'span',
                'fw-semibold text-dark',
                `Pending Payment #${orderData.order_id}`
            );
            titleEl.id = 'activeTopupOrderTitle';
            titleRow.appendChild(titleEl);

            const badgeEl = createEl('span', meta.badgeClass, meta.badgeText);
            badgeEl.id = 'activeTopupOrderStatusBadge';
            titleRow.appendChild(badgeEl);
            infoCol.appendChild(titleRow);

            const metaRow = createEl(
                'div',
                'small text-muted d-flex align-items-center flex-wrap gap-2 tabular-nums',
                null
            );
            const amountEl = createEl(
                'span',
                'fw-semibold text-dark',
                `$${orderData.amount} ${orderData.currency || 'USD'}`
            );
            amountEl.id = 'activeTopupOrderAmount';
            metaRow.appendChild(amountEl);

            const dot1 = createEl('span', '', '·');
            dot1.setAttribute('aria-hidden', 'true');
            metaRow.appendChild(dot1);
            metaRow.appendChild(createEl('span', '', 'USDT (BEP-20)'));

            const dot2 = createEl('span', '', '·');
            dot2.setAttribute('aria-hidden', 'true');
            metaRow.appendChild(dot2);

            const expiryEl = createEl(
                'span',
                '',
                `Expires ${orderData.expires_at_display || '24 hours'}`
            );
            expiryEl.id = 'activeTopupOrderExpiry';
            metaRow.appendChild(expiryEl);
            infoCol.appendChild(metaRow);
            row.appendChild(infoCol);

            const actionsCol = createEl('div', 'd-flex align-items-center flex-wrap gap-2', null);
            actionsCol.id = 'activeTopupOrderActions';

            const continueBtn = createEl('button', 'btn btn-sm btn-primary fw-semibold', null);
            continueBtn.type = 'button';
            continueBtn.id = 'activeTopupContinueBtn';
            const continueIcon = createEl('i', `bi ${meta.actionIcon} me-1`, null);
            continueBtn.appendChild(continueIcon);
            const continueLabel = createEl('span', '', meta.actionText);
            continueBtn.appendChild(continueLabel);
            actionsCol.appendChild(continueBtn);

            if (meta.canCancel) {
                const cancelBtn = createEl(
                    'button',
                    'btn btn-sm btn-outline-danger fw-semibold',
                    'Cancel Order'
                );
                cancelBtn.type = 'button';
                cancelBtn.id = 'activeTopupCancelBtn';
                cancelBtn.dataset.cancelUrl = orderData.cancel_url;
                actionsCol.appendChild(cancelBtn);
            }

            row.appendChild(actionsCol);
            cardBody.appendChild(row);
            card.appendChild(cardBody);
            section.appendChild(card);
            return section;
        }

        function syncActiveOrderSection(orderData) {
            if (!isActivePendingOrderData(orderData)) {
                state.activePendingOrder = null;
                updateActiveOrderScriptTag(null);
                if (elements.activeOrderContainer) {
                    clearElementChildren(elements.activeOrderContainer);
                    if (elements.activeOrderContainer.classList) {
                        elements.activeOrderContainer.classList.remove('mb-4');
                    }
                }
                return;
            }

            state.activePendingOrder = Object.assign({}, orderData);
            updateActiveOrderScriptTag(state.activePendingOrder);

            if (!elements.activeOrderContainer || typeof documentRef.createElement !== 'function') {
                return;
            }
            clearElementChildren(elements.activeOrderContainer);
            elements.activeOrderContainer.appendChild(
                buildActiveOrderSectionEl(state.activePendingOrder)
            );
            if (elements.activeOrderContainer.classList) {
                elements.activeOrderContainer.classList.add('mb-4');
            }
        }

        function syncAmountChips() {
            if (!elements.amountInput || !amountChips || amountChips.length === 0) return;
            const currentVal = Number.parseFloat(elements.amountInput.value);
            for (let i = 0; i < amountChips.length; i++) {
                const chip = amountChips[i];
                const chipVal = Number.parseFloat((chip.dataset && chip.dataset.amount) || '');
                const isMatch = !Number.isNaN(currentVal) && !Number.isNaN(chipVal) && currentVal === chipVal;
                if (chip.classList) {
                    chip.classList.toggle('active', isMatch);
                }
                if (typeof chip.setAttribute === 'function') {
                    chip.setAttribute('aria-pressed', isMatch ? 'true' : 'false');
                }
            }
        }

        async function ensureOrderInstructions() {
            if (
                !state.currentOrder
                || state.currentOrder.is_late_order
                || state.currentOrder.order_status === 'EXPIRED'
            ) {
                return false;
            }
            if (
                modalEl.dataset.termsRequired === 'true'
                && modalEl.dataset.termsAccepted !== 'true'
            ) {
                return false;
            }
            if (state.currentOrder.address && state.currentOrder.qr_data_uri) {
                return true;
            }
            if (state.instructionsFetchPromise) {
                return state.instructionsFetchPromise;
            }
            const targetOrderId = state.currentOrder.order_id;
            const instructionsUrl =
                state.currentOrder.instructions_url
                || (targetOrderId ? `/wallet/orders/${targetOrderId}/instructions/` : '');
            if (!instructionsUrl || typeof fetch !== 'function') {
                return false;
            }
            state.instructionsFetchPromise = (async function () {
                try {
                    const response = await fetch(instructionsUrl, {
                        method: 'GET',
                        headers: {
                            'Accept': 'application/json',
                            'X-Requested-With': 'XMLHttpRequest',
                        },
                    });
                    if (!response.ok) return false;
                    const data = await response.json();
                    if (!data || !data.success) return false;
                    if (!state.currentOrder || state.currentOrder.order_id !== targetOrderId) {
                        return false;
                    }
                    state.currentOrder.address = data.address || '';
                    state.currentOrder.qr_data_uri = data.qr_data_uri || '';
                    if (data.claim_url) state.currentOrder.claim_url = data.claim_url;
                    if (data.cancel_url) state.currentOrder.cancel_url = data.cancel_url;
                    if (data.txid_submit_url) {
                        state.currentOrder.txid_submit_url = data.txid_submit_url;
                    }
                    if (elements.addressInput) {
                        elements.addressInput.value = state.currentOrder.address;
                    }
                    if (elements.qrImg) {
                        elements.qrImg.src = state.currentOrder.qr_data_uri;
                    }
                    syncBep20Gate();
                    return Boolean(state.currentOrder.address);
                } catch (_) {
                    return false;
                } finally {
                    state.instructionsFetchPromise = null;
                }
            })();
            return state.instructionsFetchPromise;
        }

        function stopPolling() {
            if (state.pollTimer) {
                clearInterval(state.pollTimer);
                state.pollTimer = null;
            }
            state.pollingPaymentId = null;
        }

        function startPolling(pollUrl, paymentId) {
            if (!pollUrl || !paymentId) return;
            if (state.pollTimer && state.pollingPaymentId === paymentId) return;
            stopPolling();
            state.pollingPaymentId = paymentId;
            state.pollTimer = setInterval(async function () {
                await pollPaymentStatus(pollUrl, paymentId);
            }, POLL_INTERVAL_MS);
        }

        function isCurrentOrderLateExpired() {
            return Boolean(
                state.currentOrder
                && (state.currentOrder.is_late_order || state.currentOrder.order_status === 'EXPIRED')
            );
        }

        function showOnlyStep(stepName) {
            if (elements.stepAmount) {
                elements.stepAmount.classList.toggle('d-none', stepName !== 'amount');
            }
            if (elements.stepInstructions) {
                elements.stepInstructions.classList.toggle('d-none', stepName !== 'instructions');
            }
            if (elements.stepConfirmed) {
                elements.stepConfirmed.classList.toggle('d-none', stepName !== 'confirmed');
            }
            if (elements.stepVerifying) {
                elements.stepVerifying.classList.toggle('d-none', stepName !== 'verifying');
            }
            if (elements.usdtGuideWrap && elements.usdtGuideWrap.classList) {
                const showGuideWrap = stepName === 'amount' || stepName === 'instructions';
                elements.usdtGuideWrap.classList.toggle('d-none', !showGuideWrap);
                if (!showGuideWrap) {
                    setUsdtGuideOpen(false);
                }
            }
            if (elements.modalDialog && elements.modalDialog.classList) {
                const useWideLayout = stepName === 'instructions' && !isCurrentOrderLateExpired();
                elements.modalDialog.classList.toggle('modal-topup-wide', useWideLayout);
            }
        }

        function getRemainingAttempts(orderData) {
            if (orderData && typeof orderData.attempts_remaining === 'number') {
                return Math.max(0, orderData.attempts_remaining);
            }
            const parsedMax = Number.parseInt(modalEl.dataset.maxTxidAttempts || '5', 10);
            return Number.isNaN(parsedMax) ? 5 : parsedMax;
        }

        function updateAttemptsBadge(attemptsRemaining) {
            if (!elements.attemptsRemainingBadge) return;
            const parsedMax = Number.parseInt(modalEl.dataset.maxTxidAttempts || '5', 10);
            const maxAttempts = Number.isNaN(parsedMax) ? 5 : parsedMax;
            if (attemptsRemaining >= maxAttempts) {
                elements.attemptsRemainingBadge.textContent = '';
                if (elements.attemptsRemainingBadge.classList) {
                    elements.attemptsRemainingBadge.classList.add('d-none');
                }
                return;
            }
            const suffix = attemptsRemaining === 1 ? 'attempt remaining' : 'attempts remaining';
            elements.attemptsRemainingBadge.textContent = `${attemptsRemaining} ${suffix}`;
            if (elements.attemptsRemainingBadge.classList) {
                elements.attemptsRemainingBadge.classList.remove('d-none');
            }
        }

        function setTxidValidationHint(message) {
            if (!elements.txidValidationHint) return;
            elements.txidValidationHint.textContent = message || '';
            elements.txidValidationHint.classList.toggle('d-none', !message);
        }

        function syncLockSurface(previewEl, overlayEl, unlocked) {
            if (previewEl) {
                previewEl.classList.toggle('topup-deposit-blurred', !unlocked);
                if (typeof previewEl.setAttribute === 'function') {
                    previewEl.setAttribute('aria-hidden', unlocked ? 'false' : 'true');
                }
            }
            if (overlayEl) {
                overlayEl.classList.toggle('d-none', unlocked);
            }
        }

        function syncBep20Gate() {
            const isLateExpired = isCurrentOrderLateExpired();
            const isChecked = Boolean(elements.bep20Checkbox && elements.bep20Checkbox.checked);
            const hasOrder = Boolean(state.currentOrder && state.currentOrder.address);
            if (!isLateExpired && isChecked && state.currentOrder && !hasOrder) {
                ensureOrderInstructions();
            }
            const unlocked = isChecked && hasOrder;
            const attemptsRemaining = getRemainingAttempts(state.currentOrder);
            const txidUnlocked = (isLateExpired || unlocked) && attemptsRemaining > 0;

            syncLockSurface(elements.depositPreview, elements.depositLockOverlay, unlocked);
            syncLockSurface(elements.qrPreview, elements.qrLockOverlay, unlocked);
            if (elements.addressInput) {
                elements.addressInput.tabIndex = unlocked ? 0 : -1;
            }
            if (elements.copyBtn) {
                elements.copyBtn.disabled = !unlocked;
            }
            if (elements.showClaimFormBtn) {
                elements.showClaimFormBtn.disabled = !unlocked;
                if (!unlocked) {
                    elements.showClaimFormBtn.classList.remove('d-none');
                }
            }
            if (elements.txidInput) {
                elements.txidInput.disabled = !txidUnlocked;
            }
            if (elements.submitTxidBtn) {
                elements.submitTxidBtn.disabled = !txidUnlocked;
            }
            if (elements.showManualClaimFallbackBtn) {
                elements.showManualClaimFallbackBtn.disabled = !unlocked || isLateExpired;
            }
            if (!unlocked && !isLateExpired && elements.claimForm) {
                elements.claimForm.classList.add('d-none');
                if (elements.txidSection) {
                    elements.txidSection.classList.remove('d-none');
                }
            }
        }

        function resetCopyButtonLabel(btnEl) {
            if (!btnEl) return;
            const span = btnEl.querySelector('span');
            if (!span) return;
            const defaultLabel =
                (typeof btnEl.getAttribute === 'function' && btnEl.getAttribute('data-default-label'))
                || (btnEl === elements.copyAmountBtn ? 'Copy amount' : 'Copy');
            span.textContent = defaultLabel;
        }

        function resetAllCopyButtonLabels() {
            resetCopyButtonLabel(elements.copyBtn);
            resetCopyButtonLabel(elements.copyAmountBtn);
        }

        async function copyTextWithFeedback(btnEl, textValue, timerKey) {
            if (!btnEl || btnEl.disabled || !textValue) return;
            const nav = (windowRef && windowRef.navigator)
                || (typeof navigator !== 'undefined' ? navigator : null);
            const clipboard = (nav && nav.clipboard) ? nav.clipboard : null;
            if (!clipboard || typeof clipboard.writeText !== 'function') return;

            try {
                await clipboard.writeText(textValue);
            } catch (_) {
                return;
            }

            const span = btnEl.querySelector('span');
            if (span) {
                if (state[timerKey]) clearTimeout(state[timerKey]);
                span.textContent = 'Copied!';
                state[timerKey] = setTimeout(function () {
                    resetCopyButtonLabel(btnEl);
                    state[timerKey] = null;
                }, 2000);
            }
        }

        function renderConfirmedCta(links) {
            const container = elements.confirmationCtaContainer;
            if (!container) return;
            container.innerHTML = '';
            if (!Array.isArray(links) || links.length === 0) {
                if (container.classList) container.classList.add('d-none');
                return;
            }
            for (let i = 0; i < links.length; i++) {
                const link = links[i];
                const a = documentRef.createElement('a');
                a.href = link.href;
                a.className = link.primary ? 'btn btn-sm btn-primary' : 'btn btn-sm btn-outline-secondary';
                a.textContent = link.label;
                container.appendChild(a);
            }
            if (container.classList) container.classList.remove('d-none');
        }

        function renderConfirmedState(orderData, message, titleText, ctaLinks) {
            stopPolling();
            setAlert(elements.errorAlert, '');
            if (elements.confirmationTitle) {
                elements.confirmationTitle.textContent = titleText || 'Payment Claim Submitted';
            }
            if (elements.confirmationMsg && message) {
                elements.confirmationMsg.textContent = message;
            }
            if (elements.confirmationMeta && orderData) {
                const txValue = orderData.txhash || orderData.claimed_txhash || '';
                const txPart = txValue ? ` · Reference: ${txValue}` : '';
                const amountVal = orderData.net_amount || orderData.amount;
                elements.confirmationMeta.textContent =
                    `Order #${orderData.order_id} · $${amountVal} ${orderData.currency || 'USD'}${txPart}`;
            }
            renderConfirmedCta(ctaLinks);
            showOnlyStep('confirmed');
        }

        function renderVerifyingOrReviewPanel(statusData, isReviewState) {
            setAlert(elements.errorAlert, '');
            if (elements.verifyingSpinner) {
                elements.verifyingSpinner.classList.toggle('d-none', isReviewState);
            }
            if (elements.verifyingIcon) {
                elements.verifyingIcon.classList.toggle('d-none', !isReviewState);
            }
            if (elements.verifyingTitle) {
                elements.verifyingTitle.textContent = isReviewState
                    ? 'Deposit Queued for Teacher Review'
                    : 'Verifying on BNB Smart Chain';
            }
            if (elements.verifyingMessage) {
                elements.verifyingMessage.textContent =
                    statusData.message
                    || statusData.status_message
                    || (isReviewState
                        ? 'Your deposit has been verified on-chain and queued for teacher review.'
                        : 'Verifying your transaction on BNB Smart Chain (BEP-20)...');
            }
            const orderId = statusData.order_id || (state.currentOrder && state.currentOrder.order_id);
            const amountVal =
                statusData.net_amount
                || (state.currentOrder && state.currentOrder.amount)
                || '';
            const currency =
                statusData.currency
                || (state.currentOrder && state.currentOrder.currency)
                || 'USD';
            const txhash = statusData.txhash || (state.currentOrder && state.currentOrder.txhash) || '';
            if (elements.verifyingMeta && orderId) {
                const txPart = txhash ? ` · TXID: ${txhash}` : '';
                const amountPart = amountVal ? ` · $${amountVal} ${currency}` : '';
                elements.verifyingMeta.textContent = `Order #${orderId}${amountPart}${txPart}`;
            }
            if (elements.verifyingBscscanLink) {
                if (txhash) {
                    elements.verifyingBscscanLink.href = `https://bscscan.com/tx/${txhash}`;
                    elements.verifyingBscscanLink.classList.remove('d-none');
                } else {
                    elements.verifyingBscscanLink.classList.add('d-none');
                }
            }
            showOnlyStep('verifying');
        }

        function renderInstructionsState(orderData, options) {
            const opts = options || {};
            stopPolling();
            state.currentOrder = orderData;
            const isLateExpired = Boolean(
                orderData.is_late_order || orderData.order_status === 'EXPIRED'
            );
            const isFailureRetry =
                orderData.payment_status === 'FAILED' || orderData.payment_status === 'REJECTED';
            setAlert(
                elements.errorAlert,
                isFailureRetry ? orderData.error_message || '' : '',
                'alert-danger'
            );
            setTxidValidationHint('');

            if (elements.orderLabel) {
                elements.orderLabel.textContent = `#${orderData.order_id}`;
            }
            if (elements.orderAmountDisplay) {
                elements.orderAmountDisplay.textContent = `$${orderData.amount} ${orderData.currency}`;
            }
            if (elements.orderUsdtDisplay) {
                elements.orderUsdtDisplay.textContent = `${orderData.amount} USDT (BEP-20)`;
            }
            if (elements.exactOrderAmountNote) {
                elements.exactOrderAmountNote.textContent = `$${orderData.amount} ${orderData.currency || 'USD'}`;
            }
            if (elements.orderExpiresDisplay) {
                elements.orderExpiresDisplay.textContent = orderData.expires_at_display || '24 hours';
            }
            if (elements.orderReusedNote) {
                elements.orderReusedNote.classList.toggle('d-none', !orderData.reused);
            }
            if (elements.changeAmountBtn) {
                const isLockedByPayment = ACTIVE_LOCKED_PAYMENT_STATUSES.has(orderData.payment_status);
                const canChange =
                    !isLateExpired
                    && !orderData.already_claimed
                    && !isLockedByPayment
                    && Boolean(orderData.cancel_url);
                elements.changeAmountBtn.classList.toggle('d-none', !canChange);
            }
            if (elements.bep20Gate) {
                elements.bep20Gate.classList.toggle('d-none', isLateExpired);
            }
            if (elements.withdrawalFeeNote) {
                elements.withdrawalFeeNote.classList.toggle('d-none', isLateExpired);
            }
            if (elements.qrAmountSurface) {
                elements.qrAmountSurface.classList.toggle('d-none', isLateExpired);
            }
            if (elements.step2Divider) {
                elements.step2Divider.classList.toggle('d-none', isLateExpired);
            }
            if (elements.step2Grid && elements.step2Grid.classList) {
                elements.step2Grid.classList.toggle('topup-step2-grid-single', isLateExpired);
            }
            if (elements.depositDetails) {
                elements.depositDetails.classList.toggle('d-none', isLateExpired);
            }
            if (elements.manualFallbackToggleWrap) {
                elements.manualFallbackToggleWrap.classList.toggle('d-none', isLateExpired);
            }
            if (elements.amountInput && orderData.amount) {
                elements.amountInput.value = orderData.amount;
            }
            if (elements.addressInput) {
                elements.addressInput.value = orderData.address || '';
            }
            if (elements.qrImg) {
                elements.qrImg.src = orderData.qr_data_uri || '';
            }
            if (elements.bep20Checkbox) {
                const canPreserve = Boolean(opts.preserveBep20Check && orderData && orderData.address);
                if (!canPreserve) {
                    elements.bep20Checkbox.checked = false;
                }
            }
            if (elements.txidInput) {
                elements.txidInput.value = isFailureRetry ? orderData.txhash || '' : '';
            }
            updateAttemptsBadge(getRemainingAttempts(orderData));
            if (elements.txidSection) {
                elements.txidSection.classList.remove('d-none');
            }
            if (elements.claimForm) {
                elements.claimForm.classList.add('d-none');
            }
            if (elements.showClaimFormBtn) {
                elements.showClaimFormBtn.classList.remove('d-none');
            }
            resetAllCopyButtonLabels();
            syncBep20Gate();
            showOnlyStep('instructions');
            if (!isLateExpired && !orderData.address) {
                ensureOrderInstructions();
            }
        }

        function mergeOrderStatusFields(targetOrder, statusData, status) {
            if (!targetOrder) return;
            targetOrder.payment_id = statusData.payment_id || targetOrder.payment_id;
            targetOrder.payment_status = status;
            if (statusData.txhash) {
                targetOrder.txhash = statusData.txhash;
            }
            if (statusData.poll_url) {
                targetOrder.poll_url = statusData.poll_url;
            }
            if (typeof statusData.attempts_remaining === 'number') {
                targetOrder.attempts_remaining = statusData.attempts_remaining;
            }
            if (statusData.error_message !== undefined) {
                targetOrder.error_message = statusData.error_message;
            }
            if (statusData.net_amount !== undefined && statusData.net_amount !== null) {
                targetOrder.net_amount = statusData.net_amount;
            }
        }

        function eventMatchesOrder(detail, orderData) {
            if (!detail || !orderData) return false;
            const matchesPayment = Boolean(
                detail.payment_id && orderData.payment_id && detail.payment_id === orderData.payment_id
            );
            const matchesOrder = Boolean(
                detail.order_id && orderData.order_id && detail.order_id === orderData.order_id
            );
            return matchesPayment || matchesOrder;
        }

        function syncActiveOrderStatusFromPayload(statusData, status) {
            if (!state.activePendingOrder) return;
            const matchesActive =
                eventMatchesOrder(statusData, state.activePendingOrder)
                || Boolean(
                    state.currentOrder
                    && state.currentOrder.order_id === state.activePendingOrder.order_id
                );
            if (!matchesActive) return;

            mergeOrderStatusFields(state.activePendingOrder, statusData, status);
            syncActiveOrderSection(state.activePendingOrder);
        }

        function applyCryptoPaymentStatus(statusData, options) {
            const opts = options || {};
            const status = statusData.payment_status || statusData.status;
            if (!status) return;

            const matchesCurrentOrder = Boolean(
                state.currentOrder
                && (
                    (!statusData.order_id && !statusData.payment_id)
                    || eventMatchesOrder(statusData, state.currentOrder)
                )
            );
            if (matchesCurrentOrder) {
                mergeOrderStatusFields(state.currentOrder, statusData, status);
            }
            syncActiveOrderStatusFromPayload(statusData, status);

            if (!matchesCurrentOrder) {
                return;
            }

            if (status === 'PENDING_VERIFICATION') {
                renderVerifyingOrReviewPanel(statusData, false);
                if (opts.startPoll !== false) {
                    const pollUrl =
                        statusData.poll_url || (state.currentOrder && state.currentOrder.poll_url);
                    const paymentId =
                        statusData.payment_id || (state.currentOrder && state.currentOrder.payment_id);
                    startPolling(pollUrl, paymentId);
                }
                return;
            }

            stopPolling();

            if (status === 'COMPLETED') {
                const confirmedData = Object.assign({}, state.currentOrder || {}, statusData);
                let titleText = 'Deposit Verified & Credited';
                let msgText =
                    statusData.message
                    || statusData.status_message
                    || 'Your deposit has been verified and credited to your wallet.';
                let ctaLinks = null;
                if (statusData.fulfillment_outcome === 'package_activated') {
                    if (documentRef && typeof documentRef.dispatchEvent === 'function') {
                        const detail = { eventType: 'package_activated', durationMs: 8000 };
                        const evt = typeof CustomEvent === 'function'
                            ? new CustomEvent('tutor:suppress-notification-toast', { detail })
                            : { type: 'tutor:suppress-notification-toast', detail };
                        documentRef.dispatchEvent(evt);
                    }
                    titleText = 'Package Activated!';
                    msgText =
                        statusData.message
                        || 'Your deposit was verified and your lesson package is now active.';
                    ctaLinks = [
                        {
                            href: statusData.redirect_url || '/dashboard/student/booking/',
                            label: 'Book a Lesson',
                            primary: true,
                        },
                        {
                            href: '/packages/my/',
                            label: 'My Packages',
                            primary: false,
                        },
                    ];
                } else if (statusData.fulfillment_outcome === 'package_fallback') {
                    titleText = 'Deposit Credited to Wallet';
                    msgText =
                        statusData.message
                        || 'Your deposit was verified and added to your Available Balance.';
                    ctaLinks = [
                        {
                            href: '/wallet/',
                            label: 'Open My Wallet',
                            primary: true,
                        },
                    ];
                } else if (confirmedData.order_purpose === 'SINGLE_LESSON_TOPUP') {
                    titleText = 'Deposit Verified — Ready to Book';
                    const opt = confirmedData.target_lesson_option
                        ? `?lesson_option=${encodeURIComponent(confirmedData.target_lesson_option)}`
                        : '';
                    ctaLinks = [
                        {
                            href: statusData.redirect_url || `/dashboard/student/booking/${opt}`,
                            label: 'Book Lesson Now',
                            primary: true,
                        },
                    ];
                }
                renderConfirmedState(confirmedData, msgText, titleText, ctaLinks);
                return;
            }

            if (status === 'NEEDS_REVIEW') {
                renderVerifyingOrReviewPanel(statusData, true);
                return;
            }

            if (status === 'FAILED' || status === 'REJECTED') {
                const targetOrder = Object.assign({}, state.currentOrder || {}, {
                    payment_status: status,
                    error_message:
                        statusData.error_message
                        || statusData.message
                        || 'Transaction verification failed. Please double-check your transaction hash and try again.',
                    txhash: statusData.txhash || (state.currentOrder && state.currentOrder.txhash) || '',
                    attempts_remaining:
                        typeof statusData.attempts_remaining === 'number'
                            ? statusData.attempts_remaining
                            : getRemainingAttempts(state.currentOrder),
                });
                const keepAck = Boolean(elements.bep20Checkbox && elements.bep20Checkbox.checked);
                renderInstructionsState(targetOrder, { preserveBep20Check: keepAck });
            }
        }

        function pollMatchesTarget(expectedPaymentId) {
            if (!expectedPaymentId) return true;
            if (
                state.currentOrder
                && state.currentOrder.payment_id
                && state.currentOrder.payment_id !== expectedPaymentId
            ) {
                if (
                    !state.activePendingOrder
                    || state.activePendingOrder.payment_id !== expectedPaymentId
                ) {
                    return false;
                }
            }
            return true;
        }

        async function pollPaymentStatus(pollUrl, expectedPaymentId) {
            if (!pollUrl) return;
            try {
                const response = await fetch(pollUrl, {
                    method: 'GET',
                    headers: {
                        'Accept': 'application/json',
                        'X-Requested-With': 'XMLHttpRequest',
                    },
                });
                if (!response.ok) return;
                const data = await response.json();
                if (!data || !data.success) return;
                if (!pollMatchesTarget(expectedPaymentId)) return;
                applyCryptoPaymentStatus(data);
            } catch (_) {
                // Transient network error during poll; retry on next tick.
            }
        }

        function setUsdtGuideOpen(isOpen) {
            if (elements.usdtGuidePanel && elements.usdtGuidePanel.classList) {
                elements.usdtGuidePanel.classList.toggle('d-none', !isOpen);
            }
            if (
                elements.usdtGuideToggleBtn
                && typeof elements.usdtGuideToggleBtn.setAttribute === 'function'
            ) {
                elements.usdtGuideToggleBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
            }
            if (
                isOpen
                && elements.usdtGuidePanel
                && typeof elements.usdtGuidePanel.scrollIntoView === 'function'
            ) {
                elements.usdtGuidePanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            }
        }

        function resetModalToAmountStep() {
            stopPolling();
            state.currentOrder = null;
            setAlert(elements.errorAlert, '');
            setTxidValidationHint('');
            if (elements.bep20Checkbox) {
                elements.bep20Checkbox.checked = false;
            }
            if (elements.claimForm) {
                elements.claimForm.classList.add('d-none');
            }
            if (elements.txidSection) {
                elements.txidSection.classList.remove('d-none');
            }
            syncAmountChips();
            showOnlyStep('amount');
        }

        function restoreOrderState(orderData, options) {
            const opts = options || {};
            if (!orderData) {
                resetModalToAmountStep();
                return;
            }
            state.currentOrder = orderData;
            if (orderData.already_claimed) {
                renderConfirmedState(orderData, DEFAULT_CLAIM_CONFIRMATION_MSG);
                return;
            }
            if (orderData.ingestion_enabled && orderData.payment_status) {
                if (orderData.payment_status === 'FAILED' || orderData.payment_status === 'REJECTED') {
                    renderInstructionsState(orderData);
                } else {
                    applyCryptoPaymentStatus(orderData, opts);
                }
                return;
            }
            renderInstructionsState(orderData);
        }

        function getOpenTermsFn() {
            if (windowRef && typeof windowRef.openTermsAcceptanceModal === 'function') {
                return windowRef.openTermsAcceptanceModal;
            }
            if (typeof openTermsAcceptanceModal === 'function') {
                return openTermsAcceptanceModal;
            }
            return null;
        }

        function handleTermsNotAccepted(data, resumeFn) {
            modalEl.dataset.termsAccepted = 'false';
            const termsModalEl = documentRef.getElementById('termsAcceptanceModal');
            const renderedVersion = termsModalEl ? termsModalEl.dataset.termsVersion : '';
            if (
                data
                && data.terms_version
                && renderedVersion
                && data.terms_version !== renderedVersion
            ) {
                if (windowRef && windowRef.location && typeof windowRef.location.reload === 'function') {
                    windowRef.location.reload();
                }
                return true;
            }

            const openTermsFn = getOpenTermsFn();
            if (!openTermsFn) return false;

            toggleModal(modalEl, windowRef, 'hide');
            return openTermsFn(async function () {
                toggleModal(modalEl, windowRef, 'show');
                await resumeFn();
            });
        }

        function postTopupForm(url, body, buttonEl, busyLabel, defaultLabel) {
            return postWalletForm(
                documentRef,
                url,
                body,
                buttonEl,
                busyLabel,
                defaultLabel,
                elements.errorAlert
            );
        }

        async function submitInitiateOrder() {
            const existingOrder = state.activePendingOrder || parseActiveOrderData(documentRef);
            if (modalEl.dataset.hasActiveAddress !== 'true' && !existingOrder) {
                setAlert(
                    elements.errorAlert,
                    'Deposits are temporarily unavailable because no active receiving address is configured.'
                );
                return;
            }

            const rawAmount = elements.amountInput ? elements.amountInput.value.trim() : '';
            const parsedAmount = Number.parseFloat(rawAmount);
            const minAmount = Number.parseFloat(modalEl.dataset.minAmount || '20.00');
            const currency = modalEl.dataset.currency || 'USD';

            if (!existingOrder) {
                if (!rawAmount || Number.isNaN(parsedAmount) || parsedAmount <= 0) {
                    setAlert(elements.errorAlert, 'Please enter a valid deposit amount.');
                    return;
                }
                if (parsedAmount < minAmount) {
                    setAlert(
                        elements.errorAlert,
                        `Minimum top-up amount is $${minAmount.toFixed(2)} ${currency}.`
                    );
                    return;
                }
            }

            const initiateUrl = modalEl.dataset.initiateUrl;
            if (!initiateUrl) return;

            const result = await postTopupForm(
                initiateUrl,
                `amount=${encodeURIComponent(rawAmount)}`,
                elements.initiateBtn,
                'Preparing Order...',
                'Continue'
            );
            if (elements.initiateBtn && modalEl.dataset.hasActiveAddress !== 'true' && !existingOrder) {
                elements.initiateBtn.disabled = true;
            }
            if (result.networkError) return;

            if (!result.ok) {
                if (result.status === 403 && result.data && result.data.error === 'terms_not_accepted') {
                    if (handleTermsNotAccepted(result.data, submitInitiateOrder)) {
                        return;
                    }
                }
                const errorMsg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to prepare your top-up order. Please try again.';
                setAlert(elements.errorAlert, errorMsg);
                return;
            }

            syncActiveOrderSection(result.data);

            if (result.data.already_claimed) {
                renderConfirmedState(result.data, DEFAULT_CLAIM_CONFIRMATION_MSG);
                return;
            }
            if (
                result.data.ingestion_enabled
                && result.data.payment_status
                && result.data.payment_status !== 'FAILED'
                && result.data.payment_status !== 'REJECTED'
            ) {
                state.currentOrder = result.data;
                applyCryptoPaymentStatus(result.data);
                return;
            }

            renderInstructionsState(result.data);
        }

        async function submitTxidVerification() {
            if (!state.currentOrder || !state.currentOrder.txid_submit_url) return;
            const isLateExpired = Boolean(
                state.currentOrder.is_late_order || state.currentOrder.order_status === 'EXPIRED'
            );
            if (!isLateExpired && (!elements.bep20Checkbox || !elements.bep20Checkbox.checked)) {
                return;
            }

            const rawInput = elements.txidInput ? elements.txidInput.value : '';
            const validation = validateAndNormalizeTxid(rawInput);
            if (!validation.valid) {
                setTxidValidationHint(validation.error);
                return;
            }
            setTxidValidationHint('');

            const result = await postTopupForm(
                state.currentOrder.txid_submit_url,
                `txhash=${encodeURIComponent(validation.txhash)}`,
                elements.submitTxidBtn,
                'Submitting TXID...',
                'Verify Transaction'
            );
            if (result.networkError) return;

            if (!result.ok) {
                if (result.status === 403 && result.data && result.data.error === 'terms_not_accepted') {
                    if (handleTermsNotAccepted(result.data, submitTxidVerification)) {
                        return;
                    }
                }
                if (result.data && typeof result.data.attempts_remaining === 'number') {
                    state.currentOrder.attempts_remaining = result.data.attempts_remaining;
                    updateAttemptsBadge(result.data.attempts_remaining);
                    syncBep20Gate();
                }
                const errorMsg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to submit this transaction hash. Please try again.';
                setAlert(elements.errorAlert, errorMsg, 'alert-danger');
                return;
            }

            applyCryptoPaymentStatus(result.data);
        }

        async function submitPaymentClaim() {
            if (
                !state.currentOrder
                || !state.currentOrder.claim_url
                || !elements.bep20Checkbox
                || !elements.bep20Checkbox.checked
            ) {
                return;
            }

            const txhash = elements.claimTxhashInput ? elements.claimTxhashInput.value.trim() : '';
            const paidAt = elements.claimPaidAtInput ? elements.claimPaidAtInput.value.trim() : '';
            const body = `txhash=${encodeURIComponent(txhash)}&paid_at=${encodeURIComponent(paidAt)}`;

            const result = await postTopupForm(
                state.currentOrder.claim_url,
                body,
                elements.submitClaimBtn,
                'Submitting...',
                'Submit Payment Claim'
            );
            if (result.networkError) return;

            if (!result.ok) {
                if (result.status === 403 && result.data && result.data.error === 'terms_not_accepted') {
                    if (handleTermsNotAccepted(result.data, submitPaymentClaim)) {
                        return;
                    }
                }
                if (result.status === 429) {
                    const rateLimitMsg = (result.data && result.data.error)
                        ? result.data.error
                        : 'Too many declined manual claims. Please wait before submitting another manual claim or use automated TXID verification.';
                    setAlert(elements.errorAlert, rateLimitMsg, 'alert-warning');
                    return;
                }
                const errorMsg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to submit your payment claim. Please try again.';
                setAlert(elements.errorAlert, errorMsg, 'alert-danger');
                return;
            }

            if (
                state.activePendingOrder
                && state.activePendingOrder.order_id === (result.data.order_id || state.currentOrder.order_id)
            ) {
                state.activePendingOrder.already_claimed = true;
                state.activePendingOrder.claimed_txhash = result.data.claimed_txhash || txhash;
                syncActiveOrderSection(state.activePendingOrder);
            }

            renderConfirmedState(
                {
                    order_id: result.data.order_id || state.currentOrder.order_id,
                    amount: state.currentOrder.amount,
                    currency: state.currentOrder.currency,
                    claimed_txhash: result.data.claimed_txhash || txhash,
                },
                result.data.message
            );
        }

        async function cancelPendingOrder(orderToCancel, triggerBtn, errorEl, defaultLabel) {
            if (!orderToCancel || !orderToCancel.cancel_url) return;

            const result = await postWalletForm(
                documentRef,
                orderToCancel.cancel_url,
                '',
                triggerBtn,
                'Cancelling...',
                defaultLabel,
                errorEl
            );
            if (result.networkError) return;

            if (!result.ok) {
                if (result.status === 403 && result.data && result.data.error === 'terms_not_accepted') {
                    if (
                        handleTermsNotAccepted(result.data, function () {
                            return cancelPendingOrder(orderToCancel, triggerBtn, errorEl, defaultLabel);
                        })
                    ) {
                        return;
                    }
                }
                const errorMsg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to cancel this order. Please try again.';
                setAlert(errorEl, errorMsg, 'alert-danger');
                return;
            }

            syncActiveOrderSection(null);
            state.currentOrder = null;
            if (elements.bep20Checkbox) {
                elements.bep20Checkbox.checked = false;
            }
            if (elements.addressInput) {
                elements.addressInput.value = '';
            }
            if (elements.qrImg) {
                elements.qrImg.src = '';
            }
            if (elements.orderReusedNote) {
                elements.orderReusedNote.classList.add('d-none');
            }
            if (elements.claimTxhashInput) {
                elements.claimTxhashInput.value = '';
            }
            if (elements.claimPaidAtInput) {
                elements.claimPaidAtInput.value = '';
            }

            const hasActiveAddress = modalEl.dataset.hasActiveAddress === 'true';
            if (elements.amountInput) {
                elements.amountInput.disabled = !hasActiveAddress;
            }
            if (elements.initiateBtn) {
                elements.initiateBtn.disabled = !hasActiveAddress;
            }

            resetAllCopyButtonLabels();
            syncBep20Gate();
            setAlert(elements.errorAlert, '');
            setAlert(errorEl, '');
            showOnlyStep('amount');
            syncAmountChips();
        }

        async function cancelAndChangeAmount() {
            await cancelPendingOrder(
                state.currentOrder,
                elements.changeAmountBtn,
                elements.errorAlert,
                'Change amount'
            );
        }

        if (elements.initiateForm) {
            elements.initiateForm.addEventListener('submit', async function (e) {
                if (e && typeof e.preventDefault === 'function') {
                    e.preventDefault();
                }

                if (
                    modalEl.dataset.termsRequired === 'true'
                    && modalEl.dataset.termsAccepted !== 'true'
                ) {
                    const openTermsFn = getOpenTermsFn();
                    if (openTermsFn) {
                        toggleModal(modalEl, windowRef, 'hide');
                        openTermsFn(async function () {
                            toggleModal(modalEl, windowRef, 'show');
                            await submitInitiateOrder();
                        });
                        return;
                    }
                }

                await submitInitiateOrder();
            });
        }

        if (elements.bep20Checkbox) {
            elements.bep20Checkbox.addEventListener('change', syncBep20Gate);
        }

        if (elements.changeAmountBtn) {
            elements.changeAmountBtn.addEventListener('click', cancelAndChangeAmount);
        }

        if (elements.copyBtn) {
            elements.copyBtn.addEventListener('click', async function () {
                if (
                    elements.copyBtn.disabled
                    || !elements.bep20Checkbox
                    || !elements.bep20Checkbox.checked
                    || !state.currentOrder
                    || !state.currentOrder.address
                ) {
                    return;
                }
                await copyTextWithFeedback(
                    elements.copyBtn,
                    state.currentOrder.address,
                    'copyAddressTimer'
                );
            });
        }

        if (elements.copyAmountBtn) {
            elements.copyAmountBtn.addEventListener('click', async function () {
                if (!state.currentOrder || !state.currentOrder.amount) {
                    return;
                }
                await copyTextWithFeedback(
                    elements.copyAmountBtn,
                    String(state.currentOrder.amount),
                    'copyAmountTimer'
                );
            });
        }

        for (let i = 0; i < amountChips.length; i++) {
            const chip = amountChips[i];
            chip.addEventListener('click', function () {
                if (chip.disabled || !elements.amountInput) return;
                const rawChipAmount = chip.dataset ? chip.dataset.amount : '';
                const parsedChip = Number.parseFloat(rawChipAmount);
                const minAmount = Number.parseFloat(modalEl.dataset.minAmount || '20.00');
                if (Number.isNaN(parsedChip) || parsedChip < minAmount) return;
                elements.amountInput.value = rawChipAmount;
                setAlert(elements.errorAlert, '');
                syncAmountChips();
            });
        }

        if (elements.amountInput) {
            elements.amountInput.addEventListener('input', syncAmountChips);
        }

        if (elements.showClaimFormBtn) {
            elements.showClaimFormBtn.addEventListener('click', function () {
                if (
                    elements.showClaimFormBtn.disabled
                    || !elements.bep20Checkbox
                    || !elements.bep20Checkbox.checked
                ) {
                    return;
                }
                if (elements.claimForm) {
                    elements.claimForm.classList.remove('d-none');
                }
                elements.showClaimFormBtn.classList.add('d-none');
            });
        }

        if (elements.claimForm) {
            elements.claimForm.addEventListener('submit', async function (e) {
                if (e && typeof e.preventDefault === 'function') {
                    e.preventDefault();
                }
                await submitPaymentClaim();
            });
        }

        if (elements.txidForm) {
            elements.txidForm.addEventListener('submit', async function (e) {
                if (e && typeof e.preventDefault === 'function') {
                    e.preventDefault();
                }
                await submitTxidVerification();
            });
        }

        if (elements.txidInput) {
            elements.txidInput.addEventListener('input', function () {
                setTxidValidationHint('');
            });
        }

        if (elements.showManualClaimFallbackBtn) {
            elements.showManualClaimFallbackBtn.addEventListener('click', function () {
                if (
                    elements.showManualClaimFallbackBtn.disabled
                    || !elements.bep20Checkbox
                    || !elements.bep20Checkbox.checked
                ) {
                    return;
                }
                if (elements.txidSection) {
                    elements.txidSection.classList.add('d-none');
                }
                if (elements.claimForm) {
                    elements.claimForm.classList.remove('d-none');
                }
            });
        }

        if (elements.backToTxidFormBtn) {
            elements.backToTxidFormBtn.addEventListener('click', function () {
                if (elements.claimForm) {
                    elements.claimForm.classList.add('d-none');
                }
                if (elements.txidSection) {
                    elements.txidSection.classList.remove('d-none');
                }
            });
        }

        if (elements.usdtGuideToggleBtn) {
            elements.usdtGuideToggleBtn.addEventListener('click', function () {
                const isCurrentlyHidden = Boolean(
                    elements.usdtGuidePanel
                    && elements.usdtGuidePanel.classList
                    && elements.usdtGuidePanel.classList.contains('d-none')
                );
                setUsdtGuideOpen(isCurrentlyHidden);
            });
        }

        if (elements.usdtGuideCloseBtn) {
            elements.usdtGuideCloseBtn.addEventListener('click', function () {
                setUsdtGuideOpen(false);
            });
        }

        function syncInitialActiveOrderState(options) {
            const activeOrder = state.activePendingOrder || parseActiveOrderData(documentRef);
            restoreOrderState(activeOrder, options);
        }

        function openTopupOrTermsModal() {
            if (
                modalEl.dataset.termsRequired === 'true'
                && modalEl.dataset.termsAccepted !== 'true'
            ) {
                const openTermsFn = getOpenTermsFn();
                if (openTermsFn) {
                    openTermsFn(function () {
                        modalEl.dataset.termsAccepted = 'true';
                        toggleModal(modalEl, windowRef, 'show');
                    });
                    return;
                }
            }
            toggleModal(modalEl, windowRef, 'show');
        }

        if (elements.navbarTopupBtn) {
            elements.navbarTopupBtn.addEventListener('click', function (e) {
                if (e && typeof e.preventDefault === 'function') {
                    e.preventDefault();
                }
                openTopupOrTermsModal();
            });
        }

        if (elements.activeOrderContainer) {
            elements.activeOrderContainer.addEventListener('click', async function (e) {
                const target = e && e.target;
                if (!target || typeof target.closest !== 'function') return;

                const continueBtn = target.closest('#activeTopupContinueBtn');
                if (continueBtn) {
                    if (state.activePendingOrder) {
                        restoreOrderState(state.activePendingOrder, { startPoll: true });
                    }
                    openTopupOrTermsModal();
                    return;
                }

                const cancelBtn = target.closest('#activeTopupCancelBtn');
                if (cancelBtn && state.activePendingOrder) {
                    const cardErrorEl =
                        documentRef.getElementById('activeTopupOrderError') || elements.errorAlert;
                    await cancelPendingOrder(
                        state.activePendingOrder,
                        cancelBtn,
                        cardErrorEl,
                        'Cancel Order'
                    );
                }
            });
        }

        const RETURN_TO_BOOKING_KEY = 'tutor:returnToBooking';

        function isSafeRelativePath(path) {
            return typeof path === 'string' && path.startsWith('/') && !path.startsWith('//');
        }

        function getSessionStorage(win) {
            try {
                return win && win.sessionStorage ? win.sessionStorage : null;
            } catch (_) {
                return null;
            }
        }

        function resolveReturnToBookingContext(win) {
            const storage = getSessionStorage(win);
            let stored = null;
            if (storage && typeof storage.getItem === 'function') {
                try {
                    const raw = storage.getItem(RETURN_TO_BOOKING_KEY);
                    if (raw) stored = JSON.parse(raw);
                } catch (_) {
                    stored = null;
                }
            }

            const search = (win && win.location && win.location.search) || '';
            const params = new URLSearchParams(search);
            const nextParam = params.get('next');
            if (nextParam) {
                if (!isSafeRelativePath(nextParam)) {
                    return null;
                }
                const ctx = {
                    next: nextParam,
                    lesson_option: params.get('lesson_option') || '',
                    week_start: params.get('week_start') || '',
                    required_amount:
                        params.get('needed')
                        || (stored && stored.next === nextParam ? stored.required_amount || '' : ''),
                };
                if (storage && typeof storage.setItem === 'function') {
                    try {
                        storage.setItem(RETURN_TO_BOOKING_KEY, JSON.stringify(ctx));
                    } catch (_) {
                        // Ignore storage quota / privacy mode errors
                    }
                }
                return ctx;
            }

            if (stored && isSafeRelativePath(stored.next)) {
                return stored;
            }
            return null;
        }

        function buildReturnToBookingHref(ctx) {
            if (!ctx || !isSafeRelativePath(ctx.next)) return '';
            const [basePath, existingQuery = ''] = ctx.next.split('?');
            const params = new URLSearchParams(existingQuery);
            if (ctx.lesson_option) params.set('lesson_option', ctx.lesson_option);
            if (ctx.week_start) params.set('week_start', ctx.week_start);
            const qs = params.toString();
            return qs ? `${basePath}?${qs}` : basePath;
        }

        const returnToBookingCtx = resolveReturnToBookingContext(windowRef);

        function syncReturnToBookingBanner(availableBalanceValue) {
            if (!returnToBookingCtx || !elements.returnToBookingBanner) return;
            const href = buildReturnToBookingHref(returnToBookingCtx);
            if (!href) return;

            elements.returnToBookingBanner.classList.remove('d-none');
            if (elements.returnToBookingCta) {
                if (typeof elements.returnToBookingCta.setAttribute === 'function') {
                    elements.returnToBookingCta.setAttribute('href', href);
                } else {
                    elements.returnToBookingCta.href = href;
                }
            }

            const requiredNum = Number.parseFloat(returnToBookingCtx.required_amount || '0');
            const availNum = Number.parseFloat(availableBalanceValue);
            const isCovered = (
                !Number.isNaN(availNum)
                && (requiredNum > 0 ? availNum >= requiredNum : availNum > 0)
            );

            if (elements.returnToBookingCta) {
                elements.returnToBookingCta.textContent = isCovered
                    ? 'Continue to Booking \u2192'
                    : 'Back to Booking';
                if (elements.returnToBookingCta.classList) {
                    elements.returnToBookingCta.classList.toggle('btn-primary', isCovered);
                    elements.returnToBookingCta.classList.toggle('btn-outline-secondary', !isCovered);
                }
            }
            if (elements.returnToBookingText) {
                elements.returnToBookingText.textContent = isCovered
                    ? 'Your wallet balance is ready. Continue to complete your booking.'
                    : 'Return to booking when your deposit is ready.';
            }
        }

        syncReturnToBookingBanner(NaN);

        const initialActiveOrder = parseActiveOrderData(documentRef);
        if (isActivePendingOrderData(initialActiveOrder)) {
            state.activePendingOrder = initialActiveOrder;
        }
        const autoOpenTopup = hasTopupQueryParam(windowRef);
        syncInitialActiveOrderState({ startPoll: autoOpenTopup });
        syncAmountChips();

        modalEl.addEventListener('show.bs.modal', function (e) {
            if (
                modalEl.dataset.termsRequired === 'true'
                && modalEl.dataset.termsAccepted !== 'true'
            ) {
                const openTermsFn = getOpenTermsFn();
                if (openTermsFn) {
                    if (e && typeof e.preventDefault === 'function') {
                        e.preventDefault();
                    }
                    openTermsFn(function () {
                        modalEl.dataset.termsAccepted = 'true';
                        toggleModal(modalEl, windowRef, 'show');
                    });
                    return;
                }
            }
            setAlert(elements.errorAlert, '');
            if (state.openingLateOrder) {
                state.openingLateOrder = false;
                return;
            }
            syncInitialActiveOrderState({ startPoll: true });
        });

        modalEl.addEventListener('hidden.bs.modal', function () {
            state.openingLateOrder = false;
            setUsdtGuideOpen(false);
            stopPolling();
        });

        const lateTriggerButtons =
            typeof documentRef.querySelectorAll === 'function'
                ? documentRef.querySelectorAll('.late-txid-trigger-btn')
                : [];
        for (let i = 0; i < lateTriggerButtons.length; i++) {
            const btn = lateTriggerButtons[i];
            btn.addEventListener('click', function () {
                const scriptId = btn && btn.dataset ? btn.dataset.orderPayloadId : '';
                const scriptEl = scriptId ? documentRef.getElementById(scriptId) : null;
                if (!scriptEl || !scriptEl.textContent) return;
                let lateOrder = null;
                try {
                    lateOrder = JSON.parse(scriptEl.textContent);
                } catch (_) {
                    return;
                }
                stopPolling();
                state.openingLateOrder = true;
                restoreOrderState(lateOrder, { startPoll: true });
                openTopupOrTermsModal();
            });
        }

        if (typeof documentRef.addEventListener === 'function') {
            documentRef.addEventListener('tutor:wallet:updated', function (event) {
                const detail = event && event.detail ? event.detail : null;
                if (!detail || detail.available_balance === undefined) return;
                syncReturnToBookingBanner(detail.available_balance);
            });

            documentRef.addEventListener('tutor:topup:updated', async function (event) {
                const detail = event && event.detail ? event.detail : null;
                if (!detail) return;

                const matchedCurrent = eventMatchesOrder(detail, state.currentOrder);
                const matchedActive = eventMatchesOrder(detail, state.activePendingOrder);
                if (!matchedCurrent && !matchedActive) return;

                if (detail.order_status === 'REJECTED') {
                    stopPolling();
                    if (matchedActive) {
                        syncActiveOrderSection(null);
                    }
                    if (matchedCurrent) {
                        resetModalToAmountStep();
                        const hasActiveAddress = modalEl.dataset.hasActiveAddress === 'true';
                        if (elements.amountInput) {
                            elements.amountInput.disabled = !hasActiveAddress;
                        }
                        if (elements.initiateBtn) {
                            elements.initiateBtn.disabled = !hasActiveAddress;
                        }
                        const declineMsg =
                            detail.message
                            || (detail.reason
                                ? `Your payment claim was declined: ${detail.reason}`
                                : 'Your payment claim was declined. You may start a new top-up order.');
                        setAlert(elements.errorAlert, declineMsg, 'alert-danger');
                    }
                    return;
                }

                if (detail.status && detail.status !== 'PENDING_VERIFICATION') {
                    stopPolling();
                }

                if (detail.status === 'COMPLETED' && detail.fulfillment_outcome) {
                    applyCryptoPaymentStatus(detail);
                    return;
                }

                const matchedOrder = matchedCurrent ? state.currentOrder : state.activePendingOrder;
                const pollUrl =
                    (matchedOrder && matchedOrder.poll_url)
                    || (detail.payment_id
                        ? `/wallet/topup/payments/${detail.payment_id}/status/`
                        : '');
                if (pollUrl && typeof fetch === 'function') {
                    await pollPaymentStatus(pollUrl, detail.payment_id);
                    return;
                }
                applyCryptoPaymentStatus(detail);
            });
        }

        if (hasTopupQueryParam(windowRef)) {
            openTopupOrTermsModal();
        }

        const refundController = initRefundControls(documentRef);

        function openExternalOrder(orderData) {
            if (!orderData) return;
            stopPolling();
            state.activePendingOrder = Object.assign({}, orderData);
            state.openingLateOrder = true;
            if (modalEl && modalEl.dataset) {
                modalEl.dataset.termsAccepted = 'true';
            }
            restoreOrderState(orderData, { startPoll: true });
            toggleModal(modalEl, windowRef, 'show');
        }

        return {
            syncBep20Gate: syncBep20Gate,
            submitInitiateOrder: submitInitiateOrder,
            submitPaymentClaim: submitPaymentClaim,
            submitTxidVerification: submitTxidVerification,
            stopPolling: stopPolling,
            openExternalOrder: openExternalOrder,
            submitRefundRequest: refundController ? refundController.submitRefundRequest : null,
            submitPayoutCancelForm: refundController ? refundController.submitPayoutCancelForm : null,
        };
    }

    function initRefundControls(documentRef) {
        const refundModal = documentRef.getElementById('refundModal');
        const payoutsContainer = documentRef.getElementById('studentPayoutsContainer');
        if (!refundModal && !payoutsContainer) return null;

        const refundErrorAlert = documentRef.getElementById('refundErrorAlert');
        const refundStepForm = documentRef.getElementById('refundStepForm');
        const refundStepSubmitted = documentRef.getElementById('refundStepSubmitted');
        const refundRequestForm = documentRef.getElementById('refundRequestForm');
        const refundAmountInput = documentRef.getElementById('refundAmountInput');
        const refundDestinationInput = documentRef.getElementById('refundDestinationInput');
        const refundNotesInput = documentRef.getElementById('refundNotesInput');
        const submitRefundRequestBtn = documentRef.getElementById('submitRefundRequestBtn');
        const refundConfirmationNotice = documentRef.getElementById('refundConfirmationNotice');
        const refundSubmittedMeta = documentRef.getElementById('refundSubmittedMeta');
        const payoutsAlert = documentRef.getElementById('studentPayoutsAlert');
        const refundsBadgeEl = documentRef.getElementById('walletRefundsBadge');
        const availValueEl = documentRef.getElementById('walletAvailableBalanceValue');
        const reservedValueEl = documentRef.getElementById('walletReservedBalanceValue');
        const settledValueEl = documentRef.getElementById('walletSettledBalanceValue');

        function syncRefundsTabBadge(data) {
            if (!refundsBadgeEl) return;
            let count = null;
            if (data && typeof data.active_payouts_count === 'number') {
                count = Math.max(0, data.active_payouts_count);
            } else if (payoutsContainer && typeof payoutsContainer.querySelectorAll === 'function') {
                const activeSection = documentRef.getElementById('studentActivePayoutsSection');
                if (activeSection && typeof activeSection.querySelectorAll === 'function') {
                    count = activeSection.querySelectorAll('[data-student-payout-id]').length;
                } else {
                    count = 0;
                }
            }
            if (count === null) return;
            refundsBadgeEl.textContent = String(count);
            if (refundsBadgeEl.classList) {
                refundsBadgeEl.classList.toggle('d-none', count <= 0);
            }
        }

        function showRefundStep(stepName) {
            if (refundStepForm) {
                refundStepForm.classList.toggle('d-none', stepName !== 'form');
            }
            if (refundStepSubmitted) {
                refundStepSubmitted.classList.toggle('d-none', stepName !== 'submitted');
            }
        }

        async function submitRefundRequest() {
            if (!refundModal || !refundRequestForm) return;
            if (refundModal.dataset.isFrozen === 'true') {
                setAlert(
                    refundErrorAlert,
                    'Your wallet is currently frozen. New refund requests are paused.',
                    'alert-danger'
                );
                return;
            }

            const rawAmount = refundAmountInput ? refundAmountInput.value.trim() : '';
            const parsedAmount = Number.parseFloat(rawAmount);
            const available = Number.parseFloat(refundModal.dataset.availableBalance || '0.00');

            if (!rawAmount || Number.isNaN(parsedAmount) || parsedAmount <= 0) {
                setAlert(refundErrorAlert, 'Refund amount must be greater than $0.00.', 'alert-danger');
                return;
            }
            if (parsedAmount > available) {
                setAlert(
                    refundErrorAlert,
                    `Refund amount cannot exceed your available balance ($${available.toFixed(2)}).`,
                    'alert-danger'
                );
                return;
            }

            const destination = refundDestinationInput ? refundDestinationInput.value.trim() : '';
            if (!destination) {
                setAlert(refundErrorAlert, 'Destination payment details are required.', 'alert-danger');
                return;
            }

            const notes = refundNotesInput ? refundNotesInput.value.trim() : '';
            const requestUrl = refundModal.dataset.requestUrl || refundRequestForm.getAttribute('action') || '';
            if (!requestUrl) return;

            const body =
                `amount=${encodeURIComponent(rawAmount)}`
                + `&destination=${encodeURIComponent(destination)}`
                + `&notes=${encodeURIComponent(notes)}`;

            const result = await postWalletForm(
                documentRef,
                requestUrl,
                body,
                submitRefundRequestBtn,
                'Sending...',
                'Send Confirmation Email',
                refundErrorAlert
            );
            if (result.networkError) return;

            if (!result.ok) {
                const msg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to submit your refund request. Please try again.';
                setAlert(refundErrorAlert, msg, 'alert-danger');
                return;
            }

            setAlert(refundErrorAlert, '');
            if (refundConfirmationNotice && result.data.message) {
                refundConfirmationNotice.textContent = result.data.message;
            }
            if (refundSubmittedMeta) {
                refundSubmittedMeta.textContent =
                    `Request #${result.data.payout_id} · $${result.data.amount_gross} ${result.data.currency || 'USD'}`;
            }
            if (payoutsContainer && typeof result.data.payouts_html === 'string') {
                payoutsContainer.innerHTML = result.data.payouts_html;
            }
            syncRefundsTabBadge(result.data);
            if (refundAmountInput) refundAmountInput.value = '';
            if (refundNotesInput) refundNotesInput.value = '';
            showRefundStep('submitted');
        }

        async function submitPayoutCancelForm(formEl) {
            if (!formEl) return;
            const actionUrl = (typeof formEl.getAttribute === 'function' ? formEl.getAttribute('action') : '') || formEl.action || '';
            if (!actionUrl) return;
            const submitBtn = typeof formEl.querySelector === 'function'
                ? formEl.querySelector('button[type="submit"]')
                : null;

            const result = await postWalletForm(
                documentRef,
                actionUrl,
                '',
                submitBtn,
                'Cancelling...',
                'Cancel',
                payoutsAlert
            );
            if (result.networkError) return;

            if (!result.ok) {
                const msg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to cancel this refund request.';
                setAlert(payoutsAlert, msg, 'alert-danger');
                return;
            }

            setAlert(payoutsAlert, result.data.message || 'Refund request cancelled.', 'alert-success');
            if (payoutsContainer && typeof result.data.payouts_html === 'string') {
                payoutsContainer.innerHTML = result.data.payouts_html;
            }
            syncRefundsTabBadge(result.data);
            if (availValueEl && result.data.available_balance !== undefined) {
                availValueEl.textContent = `$${result.data.available_balance}`;
            }
            if (reservedValueEl && result.data.reserved_balance !== undefined) {
                reservedValueEl.textContent = `$${result.data.reserved_balance}`;
            }
            if (settledValueEl && result.data.settled_balance !== undefined) {
                settledValueEl.textContent = `$${result.data.settled_balance}`;
            }
            if (refundModal && result.data.available_balance !== undefined) {
                refundModal.dataset.availableBalance = result.data.available_balance;
            }
        }

        if (refundModal && refundModal.dataset.refundModalBound !== 'true') {
            refundModal.dataset.refundModalBound = 'true';
            refundModal.addEventListener('show.bs.modal', function () {
                setAlert(refundErrorAlert, '');
                showRefundStep('form');
            });
            if (refundRequestForm) {
                refundRequestForm.addEventListener('submit', async function (e) {
                    if (e && typeof e.preventDefault === 'function') {
                        e.preventDefault();
                    }
                    await submitRefundRequest();
                });
            }
        }

        if (payoutsContainer && payoutsContainer.dataset.payoutCancelBound !== 'true') {
            payoutsContainer.dataset.payoutCancelBound = 'true';
            payoutsContainer.addEventListener('submit', async function (e) {
                const target = e && e.target;
                if (
                    target
                    && target.classList
                    && target.classList.contains('student-payout-cancel-form')
                ) {
                    if (typeof e.preventDefault === 'function') {
                        e.preventDefault();
                    }
                    await submitPayoutCancelForm(target);
                }
            });
        }

        return {
            submitRefundRequest: submitRefundRequest,
            submitPayoutCancelForm: submitPayoutCancelForm,
        };
    }

    return {
        initStudentWallet: initStudentWallet,
    };
}));
