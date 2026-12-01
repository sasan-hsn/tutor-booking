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
            errorAlert: documentRef.getElementById('topupErrorAlert'),
            stepAmount: documentRef.getElementById('topupStepAmount'),
            stepInstructions: documentRef.getElementById('topupStepInstructions'),
            stepConfirmed: documentRef.getElementById('topupStepConfirmed'),
            initiateForm: documentRef.getElementById('topupInitiateForm'),
            amountInput: documentRef.getElementById('topupAmountInput'),
            initiateBtn: documentRef.getElementById('initiateTopupBtn'),
            orderLabel: documentRef.getElementById('topupOrderLabel'),
            orderAmountDisplay: documentRef.getElementById('topupOrderAmountDisplay'),
            orderExpiresDisplay: documentRef.getElementById('topupOrderExpiresDisplay'),
            orderReusedNote: documentRef.getElementById('topupOrderReusedNote'),
            changeAmountBtn: documentRef.getElementById('changeTopupAmountBtn'),
            bep20Checkbox: documentRef.getElementById('bep20AckCheckbox'),
            depositPreview: documentRef.getElementById('topupDepositPreview'),
            depositLockOverlay: documentRef.getElementById('topupDepositLockOverlay'),
            depositDetails: documentRef.getElementById('topupDepositDetails'),
            qrImg: documentRef.getElementById('topupQrImg'),
            addressInput: documentRef.getElementById('topupDepositAddressText'),
            copyBtn: documentRef.getElementById('copyTopupAddressBtn'),
            showClaimFormBtn: documentRef.getElementById('showClaimFormBtn'),
            claimForm: documentRef.getElementById('topupClaimForm'),
            claimTxhashInput: documentRef.getElementById('claimTxhashInput'),
            claimPaidAtInput: documentRef.getElementById('claimPaidAtInput'),
            submitClaimBtn: documentRef.getElementById('submitClaimBtn'),
            confirmationTitle: documentRef.getElementById('topupConfirmedTitle'),
            confirmationMsg: documentRef.getElementById('topupClaimConfirmationMsg'),
            confirmationMeta: documentRef.getElementById('topupClaimConfirmationMeta'),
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
        };

        const state = {
            currentOrder: null,
            copyTimer: null,
            pollTimer: null,
            pollingPaymentId: null,
            openingLateOrder: false,
            instructionsFetchPromise: null,
        };

        async function ensureOrderInstructions() {
            if (
                !state.currentOrder
                || state.currentOrder.is_late_order
                || state.currentOrder.order_status === 'EXPIRED'
            ) {
                return false;
            }
            if (state.currentOrder.address && state.currentOrder.qr_data_uri) {
                return true;
            }
            if (state.instructionsFetchPromise) {
                return state.instructionsFetchPromise;
            }
            const initiateUrl = modalEl.dataset.initiateUrl;
            if (!initiateUrl || typeof fetch !== 'function') {
                return false;
            }
            const targetOrderId = state.currentOrder.order_id;
            state.instructionsFetchPromise = (async function () {
                try {
                    const response = await fetch(initiateUrl, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/x-www-form-urlencoded',
                            'Accept': 'application/json',
                            'X-Requested-With': 'XMLHttpRequest',
                            'X-CSRFToken': getCsrfToken(documentRef),
                        },
                        body: `amount=${encodeURIComponent(state.currentOrder.amount || '')}`,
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
            const suffix = attemptsRemaining === 1 ? 'attempt remaining' : 'attempts remaining';
            elements.attemptsRemainingBadge.textContent = `${attemptsRemaining} ${suffix}`;
        }

        function setTxidValidationHint(message) {
            if (!elements.txidValidationHint) return;
            elements.txidValidationHint.textContent = message || '';
            elements.txidValidationHint.classList.toggle('d-none', !message);
        }

        function syncBep20Gate() {
            const isLateExpired = Boolean(
                state.currentOrder
                && (state.currentOrder.is_late_order || state.currentOrder.order_status === 'EXPIRED')
            );
            const isChecked = Boolean(elements.bep20Checkbox && elements.bep20Checkbox.checked);
            const hasOrder = Boolean(state.currentOrder && state.currentOrder.address);
            if (!isLateExpired && isChecked && state.currentOrder && !hasOrder) {
                ensureOrderInstructions();
            }
            const unlocked = isChecked && hasOrder;
            const attemptsRemaining = getRemainingAttempts(state.currentOrder);
            const txidUnlocked = (isLateExpired || unlocked) && attemptsRemaining > 0;

            if (elements.depositPreview) {
                elements.depositPreview.classList.toggle('topup-deposit-blurred', !unlocked);
                if (typeof elements.depositPreview.setAttribute === 'function') {
                    elements.depositPreview.setAttribute('aria-hidden', unlocked ? 'false' : 'true');
                }
            }
            if (elements.depositLockOverlay) {
                elements.depositLockOverlay.classList.toggle('d-none', unlocked);
            }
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

        function resetCopyButtonLabel() {
            if (!elements.copyBtn) return;
            const span = elements.copyBtn.querySelector('span');
            if (span) span.textContent = 'Copy';
        }

        function renderConfirmedState(orderData, message, titleText) {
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
            resetCopyButtonLabel();
            syncBep20Gate();
            showOnlyStep('instructions');
            if (!isLateExpired && !orderData.address) {
                ensureOrderInstructions();
            }
        }

        function applyCryptoPaymentStatus(statusData, options) {
            const opts = options || {};
            const status = statusData.payment_status || statusData.status;
            if (!status) return;

            if (state.currentOrder) {
                state.currentOrder.payment_id = statusData.payment_id || state.currentOrder.payment_id;
                state.currentOrder.payment_status = status;
                if (statusData.txhash) {
                    state.currentOrder.txhash = statusData.txhash;
                }
                if (statusData.poll_url) {
                    state.currentOrder.poll_url = statusData.poll_url;
                }
                if (typeof statusData.attempts_remaining === 'number') {
                    state.currentOrder.attempts_remaining = statusData.attempts_remaining;
                }
                if (statusData.error_message !== undefined) {
                    state.currentOrder.error_message = statusData.error_message;
                }
                if (statusData.net_amount !== undefined && statusData.net_amount !== null) {
                    state.currentOrder.net_amount = statusData.net_amount;
                }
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
                renderConfirmedState(
                    confirmedData,
                    statusData.message
                        || statusData.status_message
                        || 'Your deposit has been verified and credited to your wallet.',
                    'Deposit Verified & Credited'
                );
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
                if (
                    expectedPaymentId
                    && state.currentOrder
                    && state.currentOrder.payment_id
                    && state.currentOrder.payment_id !== expectedPaymentId
                ) {
                    return;
                }
                applyCryptoPaymentStatus(data);
            } catch (_) {
                // Transient network error during poll; retry on next tick.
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
            if (orderData.is_late_order || orderData.order_status === 'EXPIRED') {
                renderInstructionsState(orderData);
                return;
            }
            resetModalToAmountStep();
            if (elements.amountInput && orderData.amount) {
                elements.amountInput.value = orderData.amount;
            }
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
            const existingOrder = parseActiveOrderData(documentRef);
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
                'Continue to Deposit Instructions'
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
                const errorMsg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to submit your payment claim. Please try again.';
                setAlert(elements.errorAlert, errorMsg);
                return;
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

        async function cancelAndChangeAmount() {
            if (!state.currentOrder || !state.currentOrder.cancel_url) return;

            const result = await postTopupForm(
                state.currentOrder.cancel_url,
                '',
                elements.changeAmountBtn,
                'Cancelling...',
                'Change amount'
            );
            if (result.networkError) return;

            if (!result.ok) {
                if (result.status === 403 && result.data && result.data.error === 'terms_not_accepted') {
                    if (handleTermsNotAccepted(result.data, cancelAndChangeAmount)) {
                        return;
                    }
                }
                const errorMsg = (result.data && result.data.error)
                    ? result.data.error
                    : 'Unable to cancel this order. Please try again.';
                setAlert(elements.errorAlert, errorMsg);
                return;
            }

            state.currentOrder = null;
            const activeOrderScript = documentRef.getElementById('topupActiveOrderData');
            if (activeOrderScript) {
                activeOrderScript.textContent = '';
            }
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

            resetCopyButtonLabel();
            syncBep20Gate();
            setAlert(elements.errorAlert, '');
            showOnlyStep('amount');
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

                const nav = (windowRef && windowRef.navigator)
                    || (typeof navigator !== 'undefined' ? navigator : null);
                const clipboard = (nav && nav.clipboard) ? nav.clipboard : null;
                if (!clipboard || typeof clipboard.writeText !== 'function') return;

                try {
                    await clipboard.writeText(state.currentOrder.address);
                } catch (_) {
                    return;
                }

                const span = elements.copyBtn.querySelector('span');
                if (span) {
                    if (state.copyTimer) clearTimeout(state.copyTimer);
                    span.textContent = 'Copied!';
                    state.copyTimer = setTimeout(function () {
                        resetCopyButtonLabel();
                        state.copyTimer = null;
                    }, 2000);
                }
            });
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

        function syncInitialActiveOrderState(options) {
            const activeOrder = parseActiveOrderData(documentRef);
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

        const autoOpenTopup = hasTopupQueryParam(windowRef);
        syncInitialActiveOrderState({ startPoll: autoOpenTopup });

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
            documentRef.addEventListener('tutor:topup:updated', async function (event) {
                const detail = event && event.detail ? event.detail : null;
                if (!detail || !state.currentOrder) return;

                const matchesPayment =
                    detail.payment_id
                    && state.currentOrder.payment_id
                    && detail.payment_id === state.currentOrder.payment_id;
                const matchesOrder =
                    detail.order_id
                    && state.currentOrder.order_id
                    && detail.order_id === state.currentOrder.order_id;
                if (!matchesPayment && !matchesOrder) return;

                if (detail.status && detail.status !== 'PENDING_VERIFICATION') {
                    stopPolling();
                }

                const pollUrl =
                    state.currentOrder.poll_url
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

        return {
            syncBep20Gate: syncBep20Gate,
            submitInitiateOrder: submitInitiateOrder,
            submitPaymentClaim: submitPaymentClaim,
            submitTxidVerification: submitTxidVerification,
            stopPolling: stopPolling,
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
        const availValueEl = documentRef.getElementById('walletAvailableBalanceValue');
        const reservedValueEl = documentRef.getElementById('walletReservedBalanceValue');
        const settledValueEl = documentRef.getElementById('walletSettledBalanceValue');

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
