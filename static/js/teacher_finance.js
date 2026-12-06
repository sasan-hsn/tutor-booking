/**
 * teacher_finance.js - Teacher Finance tab controller for manual top-up modal,
 * client-side UUID idempotency token generation, claim pre-fill, and AJAX refresh.
 */

(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        root.TeacherFinance = factory();
    }
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    function getCsrfToken(doc) {
        const documentRef = doc || (typeof document !== 'undefined' ? document : null);
        if (!documentRef || !documentRef.cookie) return '';
        const cookies = documentRef.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, 10) === 'csrftoken=') {
                return decodeURIComponent(cookie.substring(10));
            }
        }
        return '';
    }

    function generateIdempotencyToken() {
        if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
            return crypto.randomUUID();
        }
        return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) {
            const r = (Math.random() * 16) | 0;
            const v = c === 'x' ? r : (r & 0x3) | 0x8;
            return v.toString(16);
        });
    }

    function clearErrorAlert(errorAlertEl) {
        if (!errorAlertEl) return;
        errorAlertEl.textContent = '';
        errorAlertEl.classList.add('d-none');
    }

    function showErrorAlert(errorAlertEl, message) {
        if (!errorAlertEl) return;
        errorAlertEl.textContent = message;
        errorAlertEl.classList.remove('d-none');
    }

    function setReceivingAddressFormExpanded(elements, expanded, options) {
        if (elements.receivingAddressFormContainer) {
            elements.receivingAddressFormContainer.classList.toggle('d-none', !expanded);
        }
        const changeBtn = (options && options.triggerBtn) || (
            elements.financeReceivingAddressContainer
            && typeof elements.financeReceivingAddressContainer.querySelector === 'function'
                ? elements.financeReceivingAddressContainer.querySelector('.btn-change-receiving-address')
                : null
        );
        if (changeBtn && typeof changeBtn.setAttribute === 'function') {
            changeBtn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
        }
        clearErrorAlert(elements.receivingAddressErrorAlert);
        if (expanded) {
            if (elements.receivingAddressInput && typeof elements.receivingAddressInput.focus === 'function') {
                elements.receivingAddressInput.focus();
            }
        } else if (options && options.clearInputs) {
            if (elements.receivingAddressInput) elements.receivingAddressInput.value = '';
            if (elements.receivingAddressPassword) elements.receivingAddressPassword.value = '';
        }
    }

    function setFormValues(elements, values) {
        if (elements.manualTopupStudent) elements.manualTopupStudent.value = String(values.studentId || '');
        if (elements.manualTopupTargetOffer) elements.manualTopupTargetOffer.value = String(values.targetOfferId || '');
        if (elements.manualTopupAmount) elements.manualTopupAmount.value = String(values.amount || '');
        if (elements.manualTopupReference) elements.manualTopupReference.value = String(values.reference || '');
        if (elements.manualTopupNotes) elements.manualTopupNotes.value = String(values.notes || '');
        if (elements.manualTopupIdempotencyKey) {
            elements.manualTopupIdempotencyKey.value = generateIdempotencyToken();
        }
        clearErrorAlert(elements.manualTopupErrorAlert);
    }

    function parseManualTopupOfferData(doc) {
        const scriptEl = doc && typeof doc.getElementById === 'function'
            ? doc.getElementById('manualTopupOfferData')
            : null;
        if (!scriptEl || !scriptEl.textContent) return null;
        try {
            return JSON.parse(scriptEl.textContent);
        } catch (_) {
            return null;
        }
    }

    function syncManualTopupOfferUI(elements, offerData, options) {
        if (!elements || !elements.manualTopupTargetOffer) return;
        const opts = options || {};
        const offerIdStr = String(elements.manualTopupTargetOffer.value || '').trim();
        const studentIdStr = elements.manualTopupStudent
            ? String(elements.manualTopupStudent.value || '').trim()
            : '';
        const minTopup = (offerData && offerData.min_topup_amount) || '20.00';
        const currency = (offerData && offerData.currency) || 'USD';

        if (!offerIdStr || !offerData || !Array.isArray(offerData.offers)) {
            if (elements.manualTopupAmount) {
                elements.manualTopupAmount.min = minTopup;
            }
            if (elements.manualTopupAmountHint) {
                elements.manualTopupAmountHint.textContent = `Minimum top-up: $${minTopup} ${currency}`;
            }
            if (elements.manualTopupOfferShortfallNote) {
                elements.manualTopupOfferShortfallNote.textContent = '';
                elements.manualTopupOfferShortfallNote.classList.add('d-none');
            }
            return;
        }

        const offer = offerData.offers.find(function (item) {
            return String(item.id) === offerIdStr;
        });
        if (!offer) return;

        if (elements.manualTopupAmount) {
            elements.manualTopupAmount.min = '0.01';
        }
        if (elements.manualTopupAmountHint) {
            elements.manualTopupAmountHint.textContent =
                `Package checkout: any positive amount (> $0.00) accepted; larger deposits leave remainder in Available Balance.`;
        }

        const studentAvail = studentIdStr && offerData.student_balances
            ? Number.parseFloat(offerData.student_balances[studentIdStr] || '0.00')
            : 0;
        const offerTotal = Number.parseFloat(offer.total_price || '0.00');
        const shortfall = Math.max(0, Math.round((offerTotal - studentAvail) * 100) / 100);

        const isPrivateBlocked = Boolean(
            offer.visibility === 'PRIVATE'
            && studentIdStr
            && Array.isArray(offer.eligible_student_ids)
            && offer.eligible_student_ids.indexOf(Number.parseInt(studentIdStr, 10)) === -1
        );

        if (elements.manualTopupOfferShortfallNote) {
            elements.manualTopupOfferShortfallNote.classList.remove('d-none', 'text-warning', 'text-danger');
            if (isPrivateBlocked) {
                elements.manualTopupOfferShortfallNote.classList.add('text-danger');
                elements.manualTopupOfferShortfallNote.textContent =
                    'This private offer is not assigned to the selected student.';
            } else if (shortfall <= 0) {
                elements.manualTopupOfferShortfallNote.classList.add('text-warning');
                elements.manualTopupOfferShortfallNote.textContent =
                    `Student's Available Balance ($${studentAvail.toFixed(2)}) already covers this package ($${offerTotal.toFixed(2)}). Enter a positive amount (> $0.00) to credit and activate the package.`;
            } else {
                elements.manualTopupOfferShortfallNote.textContent =
                    `Package total: $${offerTotal.toFixed(2)} · Available: $${studentAvail.toFixed(2)} · Shortfall pre-filled: $${shortfall.toFixed(2)}`;
            }
        }

        if (opts.prefillAmount !== false && elements.manualTopupAmount && !isPrivateBlocked) {
            if (shortfall > 0) {
                elements.manualTopupAmount.value = shortfall.toFixed(2);
            } else if (elements.manualTopupAmount.value === '0' || elements.manualTopupAmount.value === '0.00') {
                elements.manualTopupAmount.value = '';
            }
        }
    }

    function resetManualTopupForm(elements, offerData) {
        setFormValues(elements, {});
        if (offerData !== undefined) {
            syncManualTopupOfferUI(elements, offerData, { prefillAmount: false });
        }
    }

    function prefillManualTopupForm(claimData, elements, offerData) {
        setFormValues(elements, claimData || {});
        if (offerData !== undefined) {
            syncManualTopupOfferUI(elements, offerData, { prefillAmount: false });
        }
    }

    function callBootstrapMethod(el, componentName, methodName) {
        if (
            el
            && typeof window !== 'undefined'
            && window.bootstrap
            && window.bootstrap[componentName]
            && typeof window.bootstrap[componentName].getOrCreateInstance === 'function'
        ) {
            const instance = window.bootstrap[componentName].getOrCreateInstance(el);
            if (instance && typeof instance[methodName] === 'function') {
                instance[methodName]();
            }
        }
    }

    function toggleModal(modalEl, action) {
        callBootstrapMethod(modalEl, 'Modal', action);
    }

    function activateTab(tabEl) {
        callBootstrapMethod(tabEl, 'Tab', 'show');
    }

    function setNotificationToastSuppression(documentRef, eventType, options) {
        if (
            !documentRef
            || typeof documentRef.dispatchEvent !== 'function'
            || typeof CustomEvent !== 'function'
        ) {
            return;
        }
        const detail = Object.assign({ eventType: eventType }, options || {});
        documentRef.dispatchEvent(new CustomEvent('tutor:suppress-notification-toast', { detail: detail }));
    }

    function showFinanceToast(message, containerEl, doc, options) {
        const documentRef = doc || (typeof document !== 'undefined' ? document : null);
        if (!containerEl || !documentRef) return null;

        const isError = Boolean(options && options.isError);
        const toastEl = documentRef.createElement('div');
        toastEl.className = 'toast align-items-center border-0 shadow notification-toast';
        toastEl.setAttribute('role', 'alert');
        toastEl.setAttribute('aria-live', 'assertive');
        toastEl.setAttribute('aria-atomic', 'true');

        const flexRow = documentRef.createElement('div');
        flexRow.className = 'd-flex';

        const toastBody = documentRef.createElement('div');
        toastBody.className = 'toast-body d-flex gap-2 align-items-center flex-grow-1';

        const icon = documentRef.createElement('i');
        icon.className = isError
            ? 'bi bi-exclamation-triangle-fill text-danger fs-5'
            : 'bi bi-check-circle-fill text-success fs-5';
        toastBody.appendChild(icon);

        const textEl = documentRef.createElement('span');
        textEl.className = 'small fw-medium text-dark';
        textEl.textContent = message;
        toastBody.appendChild(textEl);

        const closeBtn = documentRef.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'btn-close me-2 m-auto';
        closeBtn.setAttribute('data-bs-dismiss', 'toast');
        closeBtn.setAttribute('aria-label', 'Close');

        flexRow.appendChild(toastBody);
        flexRow.appendChild(closeBtn);
        toastEl.appendChild(flexRow);
        containerEl.appendChild(toastEl);

        if (typeof window !== 'undefined' && window.bootstrap && typeof window.bootstrap.Toast === 'function') {
            const toast = new window.bootstrap.Toast(toastEl, { delay: 5000, autohide: true });
            toast.show();
            toastEl.addEventListener('hidden.bs.toast', function () {
                toastEl.remove();
            });
        }

        return toastEl;
    }

    async function copyTextToClipboard(copyBtn) {
        const text = copyBtn && copyBtn.dataset ? copyBtn.dataset.copyText : '';
        if (!text) return false;

        const clipboard = (typeof navigator !== 'undefined' && navigator.clipboard)
            ? navigator.clipboard
            : null;
        if (!clipboard || typeof clipboard.writeText !== 'function') {
            return false;
        }

        try {
            await clipboard.writeText(text);
        } catch (_) {
            return false;
        }

        const icon = typeof copyBtn.querySelector === 'function' ? copyBtn.querySelector('i') : null;
        if (icon) {
            if (copyBtn._copyFeedbackTimer) {
                clearTimeout(copyBtn._copyFeedbackTimer);
            }
            icon.className = 'bi bi-check2 text-success';
            copyBtn._copyFeedbackTimer = setTimeout(function () {
                icon.className = 'bi bi-clipboard';
                copyBtn._copyFeedbackTimer = null;
            }, 1500);
        }

        return true;
    }

    function formatRemainingCountdown(deadlineIso, nowMs, expiredLabel) {
        if (!deadlineIso) return '—';
        const deadlineMs = Date.parse(deadlineIso);
        if (Number.isNaN(deadlineMs)) return '—';
        const currentMs = typeof nowMs === 'number' ? nowMs : Date.now();
        const remainingSeconds = Math.floor((deadlineMs - currentMs) / 1000);
        if (remainingSeconds <= 0) return expiredLabel;
        const days = Math.floor(remainingSeconds / 86400);
        const hours = Math.floor((remainingSeconds % 86400) / 3600);
        const minutes = Math.floor((remainingSeconds % 3600) / 60);
        if (days > 0) return `${days}d ${hours}h left`;
        if (hours > 0) return `${hours}h ${minutes}m left`;
        return `${Math.max(minutes, 1)}m left`;
    }

    function formatDisputeCountdown(deadlineIso, nowMs) {
        return formatRemainingCountdown(deadlineIso, nowMs, 'Auto-expiring');
    }

    function formatAddressCountdown(activatesAtIso, nowMs) {
        return formatRemainingCountdown(activatesAtIso, nowMs, 'Activating soon');
    }

    function updateCountdownBadges(containerEl, selector, dataKey, formatterFn, nowMs) {
        if (!containerEl || typeof containerEl.querySelectorAll !== 'function') return;
        const badges = containerEl.querySelectorAll(selector);
        for (let i = 0; i < badges.length; i++) {
            const badge = badges[i];
            const isoValue = badge.dataset ? badge.dataset[dataKey] : '';
            badge.textContent = formatterFn(isoValue, nowMs);
        }
    }

    function updateDisputeCountdowns(containerEl, nowMs) {
        updateCountdownBadges(
            containerEl,
            '[data-dispute-deadline]',
            'disputeDeadline',
            formatDisputeCountdown,
            nowMs
        );
    }

    function updateAddressCountdowns(containerEl, nowMs) {
        updateCountdownBadges(
            containerEl,
            '[data-address-activates-at]',
            'addressActivatesAt',
            formatAddressCountdown,
            nowMs
        );
    }

    function resolveNeedsActionCount(elements, data) {
        if (
            data
            && typeof data.needs_action_count === 'number'
            && Number.isFinite(data.needs_action_count)
        ) {
            return Math.max(0, data.needs_action_count);
        }
        if (
            elements.financeOverviewContainer
            && typeof elements.financeOverviewContainer.querySelector === 'function'
        ) {
            const countEl = elements.financeOverviewContainer.querySelector(
                '[data-needs-action-count]'
            );
            const rawCount = countEl && countEl.dataset ? countEl.dataset.needsActionCount : '';
            if (/^\d+$/.test(String(rawCount).trim())) {
                return parseInt(rawCount, 10);
            }
        }
        return null;
    }

    function syncNeedsActionState(elements, data) {
        const count = resolveNeedsActionCount(elements, data);
        if (count === null) return;

        if (elements.financeNeedsActionBadge) {
            elements.financeNeedsActionBadge.textContent = String(count);
            elements.financeNeedsActionBadge.classList.toggle('d-none', count <= 0);
        }
        if (elements.financeNeedsActionEmptyState) {
            elements.financeNeedsActionEmptyState.classList.toggle('d-none', count > 0);
        }
    }

    function applyFinanceHtmlUpdates(elements, data) {
        if (!data) return;
        if (elements.financeOverviewContainer && typeof data.overview_html === 'string') {
            elements.financeOverviewContainer.innerHTML = data.overview_html;
        }
        if (elements.financeCryptoReviewContainer && typeof data.crypto_review_html === 'string') {
            elements.financeCryptoReviewContainer.innerHTML = data.crypto_review_html;
        }
        if (elements.financeClaimsContainer && typeof data.claims_html === 'string') {
            elements.financeClaimsContainer.innerHTML = data.claims_html;
        }
        if (elements.financePayoutsContainer && typeof data.payouts_html === 'string') {
            elements.financePayoutsContainer.innerHTML = data.payouts_html;
        }
        if (
            elements.financePayoutHistoryContainer
            && typeof data.payout_history_html === 'string'
        ) {
            elements.financePayoutHistoryContainer.innerHTML = data.payout_history_html;
        }
        if (elements.financeDisputesContainer && typeof data.disputes_html === 'string') {
            elements.financeDisputesContainer.innerHTML = data.disputes_html;
            updateDisputeCountdowns(elements.financeDisputesContainer);
        }
        if (elements.financeLedgerContainer && typeof data.ledger_html === 'string') {
            elements.financeLedgerContainer.innerHTML = data.ledger_html;
        }
        if (
            elements.financeReceivingAddressContainer
            && typeof data.receiving_address_html === 'string'
        ) {
            elements.financeReceivingAddressContainer.innerHTML = data.receiving_address_html;
            updateAddressCountdowns(elements.financeReceivingAddressContainer);
        }
        syncNeedsActionState(elements, data);
    }

    async function postFinanceRequest(url, documentRef, body) {
        const fetchOptions = {
            method: 'POST',
            headers: {
                'X-Requested-With': 'XMLHttpRequest',
                'X-CSRFToken': getCsrfToken(documentRef),
            },
        };
        if (body !== undefined) {
            fetchOptions.body = body;
        }
        const response = await fetch(url, fetchOptions);
        let data = null;
        try {
            data = await response.json();
        } catch (_) {
            data = null;
        }
        return { ok: response.ok && Boolean(data && data.success), data: data };
    }

    function bindFinanceFormSubmit(options) {
        const {
            form,
            modal,
            errorAlert,
            submitBtn,
            defaultLabel,
            fallbackError,
            defaultSuccessMessage,
            elements,
            documentRef,
            onSuccess,
            onError,
        } = options;
        if (!form) return;

        form.addEventListener('submit', async function (e) {
            if (e && typeof e.preventDefault === 'function') {
                e.preventDefault();
            }

            clearErrorAlert(errorAlert);
            if (typeof options.beforeSubmit === 'function') {
                options.beforeSubmit();
            }

            const originalLabel = submitBtn ? submitBtn.textContent : '';
            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = 'Processing...';
            }

            try {
                const formData = new FormData(form);
                const result = await postFinanceRequest(form.action, documentRef, formData);
                if (!result.ok) {
                    const errMsg = (result.data && result.data.error) ? result.data.error : fallbackError;
                    showErrorAlert(errorAlert, errMsg);
                    if (typeof onError === 'function') {
                        onError(result.data);
                    }
                    return;
                }

                applyFinanceHtmlUpdates(elements, result.data);
                toggleModal(modal, 'hide');
                if (typeof onSuccess === 'function') {
                    onSuccess(result.data);
                }
                showFinanceToast(
                    result.data.message || defaultSuccessMessage,
                    elements.notificationToastContainer,
                    documentRef
                );
            } catch (_) {
                showErrorAlert(errorAlert, 'Network error. Please try again.');
                if (typeof onError === 'function') {
                    onError(null);
                }
            } finally {
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.textContent = originalLabel || defaultLabel;
                }
            }
        });
    }

    function openPayoutActionModal(options) {
        const {
            triggerBtn,
            form,
            summaryEl,
            inputEl,
            errorAlert,
            modal,
            verb,
        } = options;
        if (!triggerBtn || !form) return;

        form.action = triggerBtn.dataset.actionUrl || '';
        if (summaryEl) {
            const studentName = triggerBtn.dataset.studentName || 'Student';
            const amount = triggerBtn.dataset.amount || '0.00';
            const payoutId = triggerBtn.dataset.payoutId || '';
            summaryEl.textContent = `${verb} refund request #${payoutId} ($${amount}) for ${studentName}.`;
        }
        if (inputEl) {
            inputEl.value = '';
        }
        clearErrorAlert(errorAlert);
        toggleModal(modal, 'show');
    }

    function openCryptoSimpleActionModal(options) {
        const {
            triggerBtn,
            form,
            summaryEl,
            inputEl,
            errorAlert,
            modal,
            summaryText,
        } = options;
        if (!triggerBtn || !form) return;

        form.action = triggerBtn.dataset.actionUrl || '';
        if (summaryEl) {
            summaryEl.textContent = summaryText;
        }
        if (inputEl) {
            inputEl.value = '';
        }
        clearErrorAlert(errorAlert);
        toggleModal(modal, 'show');
    }

    function openCryptoManualCreditModal(triggerBtn, elements, isOverride) {
        if (!triggerBtn || !elements.manualCryptoCreditForm) return;
        const paymentId = triggerBtn.dataset.paymentId || '';
        const studentName = triggerBtn.dataset.studentName || 'Student';
        const hasStudent = triggerBtn.dataset.hasStudent === 'true';
        const tokenSymbol = triggerBtn.dataset.tokenSymbol || 'Non-USDT';

        elements.manualCryptoCreditForm.action = triggerBtn.dataset.actionUrl || '';
        if (elements.manualCryptoCreditModalLabel) {
            elements.manualCryptoCreditModalLabel.textContent = isOverride
                ? 'Approve Deposit Manually'
                : 'Manual USD Credit';
        }
        if (elements.manualCryptoCreditSummary) {
            elements.manualCryptoCreditSummary.textContent = isOverride
                ? `Approve deposit #${paymentId} (${studentName}) manually after verifying the transfer on BscScan.`
                : `Enter agreed USD value for ${tokenSymbol} deposit #${paymentId} (${studentName}).`;
        }
        if (elements.manualCryptoCreditWarning) {
            elements.manualCryptoCreditWarning.classList.toggle('d-none', !isOverride);
        }
        if (elements.manualCryptoCreditStudentGroup) {
            elements.manualCryptoCreditStudentGroup.classList.toggle('d-none', hasStudent);
        }
        if (elements.manualCryptoCreditStudent) {
            elements.manualCryptoCreditStudent.value = '';
            elements.manualCryptoCreditStudent.required = !hasStudent;
        }
        if (elements.manualCryptoCreditAmount) {
            elements.manualCryptoCreditAmount.value = '';
        }
        if (elements.manualCryptoCreditNotes) {
            elements.manualCryptoCreditNotes.value = '';
        }
        if (elements.manualCryptoCreditNotesLabel) {
            elements.manualCryptoCreditNotesLabel.textContent = isOverride
                ? 'Verification Notes'
                : 'Audit Notes';
        }
        clearErrorAlert(elements.manualCryptoCreditErrorAlert);
        toggleModal(elements.manualCryptoCreditModal, 'show');
    }

    async function handleDirectFinanceAction(triggerBtn, options) {
        const actionUrl = triggerBtn && triggerBtn.dataset ? triggerBtn.dataset.actionUrl : '';
        if (!actionUrl) return;

        const {
            elements,
            documentRef,
            defaultSuccessMessage,
            fallbackError,
        } = options;

        triggerBtn.disabled = true;
        try {
            const result = await postFinanceRequest(actionUrl, documentRef);
            if (result.ok) {
                applyFinanceHtmlUpdates(elements, result.data);
                showFinanceToast(
                    result.data.message || defaultSuccessMessage,
                    elements.notificationToastContainer,
                    documentRef
                );
            } else {
                const errMsg = (result.data && result.data.error)
                    ? result.data.error
                    : fallbackError;
                showFinanceToast(
                    errMsg,
                    elements.notificationToastContainer,
                    documentRef,
                    { isError: true }
                );
            }
        } catch (_) {
            showFinanceToast(
                'Network error. Please try again.',
                elements.notificationToastContainer,
                documentRef,
                { isError: true }
            );
        } finally {
            triggerBtn.disabled = false;
        }
    }

    function prefillClaimByIdFromQuery(elements, win) {
        const windowRef = win || (typeof window !== 'undefined' ? window : null);
        const search = (windowRef && windowRef.location && windowRef.location.search) || '';
        if (!search || !elements.financeClaimsContainer || typeof elements.financeClaimsContainer.querySelector !== 'function') {
            return;
        }
        const params = new URLSearchParams(search);
        const rawClaimId = (params.get('claim_id') || '').trim();
        if (!/^\d+$/.test(rawClaimId)) return;

        const claimBtn = elements.financeClaimsContainer.querySelector(
            `.btn-credit-deposit[data-order-id="${rawClaimId}"]`
        );
        if (!claimBtn || !claimBtn.dataset) return;

        prefillManualTopupForm(
            {
                studentId: claimBtn.dataset.studentId,
                amount: claimBtn.dataset.amount,
                reference: claimBtn.dataset.reference,
                notes: claimBtn.dataset.notes,
            },
            elements
        );
        activateTab(elements.financeNeedsActionTab);
        toggleModal(elements.manualTopupModal, 'show');
    }

    function initTeacherFinance(doc, win) {
        const documentRef = doc || (typeof document !== 'undefined' ? document : null);
        if (!documentRef) return;

        const elements = {
            openManualTopupBtn: documentRef.getElementById('openManualTopupBtn'),
            manualTopupModal: documentRef.getElementById('manualTopupModal'),
            manualTopupForm: documentRef.getElementById('manualTopupForm'),
            manualTopupStudent: documentRef.getElementById('manualTopupStudent'),
            manualTopupTargetOffer: documentRef.getElementById('manualTopupTargetOffer'),
            manualTopupOfferShortfallNote: documentRef.getElementById('manualTopupOfferShortfallNote'),
            manualTopupAmount: documentRef.getElementById('manualTopupAmount'),
            manualTopupAmountHint: documentRef.getElementById('manualTopupAmountHint'),
            manualTopupReference: documentRef.getElementById('manualTopupReference'),
            manualTopupNotes: documentRef.getElementById('manualTopupNotes'),
            manualTopupIdempotencyKey: documentRef.getElementById('manualTopupIdempotencyKey'),
            manualTopupErrorAlert: documentRef.getElementById('manualTopupErrorAlert'),
            manualTopupSubmitBtn: documentRef.getElementById('manualTopupSubmitBtn'),
            completePayoutModal: documentRef.getElementById('completePayoutModal'),
            completePayoutForm: documentRef.getElementById('completePayoutForm'),
            completePayoutSummary: documentRef.getElementById('completePayoutSummary'),
            completePayoutTxhash: documentRef.getElementById('completePayoutTxhash'),
            completePayoutErrorAlert: documentRef.getElementById('completePayoutErrorAlert'),
            completePayoutSubmitBtn: documentRef.getElementById('completePayoutSubmitBtn'),
            rejectPayoutModal: documentRef.getElementById('rejectPayoutModal'),
            rejectPayoutForm: documentRef.getElementById('rejectPayoutForm'),
            rejectPayoutSummary: documentRef.getElementById('rejectPayoutSummary'),
            rejectPayoutReason: documentRef.getElementById('rejectPayoutReason'),
            rejectPayoutErrorAlert: documentRef.getElementById('rejectPayoutErrorAlert'),
            rejectPayoutSubmitBtn: documentRef.getElementById('rejectPayoutSubmitBtn'),
            resolveDisputeModal: documentRef.getElementById('resolveDisputeModal'),
            resolveDisputeForm: documentRef.getElementById('resolveDisputeForm'),
            resolveDisputeSummary: documentRef.getElementById('resolveDisputeSummary'),
            resolveDisputeConsequence: documentRef.getElementById('resolveDisputeConsequence'),
            resolveDisputeResolution: documentRef.getElementById('resolveDisputeResolution'),
            resolveDisputeErrorAlert: documentRef.getElementById('resolveDisputeErrorAlert'),
            resolveDisputeSubmitBtn: documentRef.getElementById('resolveDisputeSubmitBtn'),
            financeOverviewContainer: documentRef.getElementById('financeOverviewContainer'),
            financeNeedsActionTab: documentRef.getElementById('financeNeedsActionTab'),
            financeNeedsActionBadge: documentRef.getElementById('financeNeedsActionBadge'),
            financeNeedsActionEmptyState: documentRef.getElementById('financeNeedsActionEmptyState'),
            financeCryptoReviewContainer: documentRef.getElementById('financeCryptoReviewContainer'),
            financeClaimsContainer: documentRef.getElementById('financeClaimsContainer'),
            financePayoutsContainer: documentRef.getElementById('financePayoutsContainer'),
            financePayoutHistoryContainer: documentRef.getElementById('financePayoutHistoryContainer'),
            financeDisputesContainer: documentRef.getElementById('financeDisputesContainer'),
            financeLedgerContainer: documentRef.getElementById('financeLedgerContainer'),
            financeReceivingAddressContainer: documentRef.getElementById('financeReceivingAddressContainer'),
            assignCryptoModal: documentRef.getElementById('assignCryptoModal'),
            assignCryptoForm: documentRef.getElementById('assignCryptoForm'),
            assignCryptoSummary: documentRef.getElementById('assignCryptoSummary'),
            assignCryptoStudent: documentRef.getElementById('assignCryptoStudent'),
            assignCryptoErrorAlert: documentRef.getElementById('assignCryptoErrorAlert'),
            assignCryptoSubmitBtn: documentRef.getElementById('assignCryptoSubmitBtn'),
            manualCryptoCreditModal: documentRef.getElementById('manualCryptoCreditModal'),
            manualCryptoCreditModalLabel: documentRef.getElementById('manualCryptoCreditModalLabel'),
            manualCryptoCreditForm: documentRef.getElementById('manualCryptoCreditForm'),
            manualCryptoCreditSummary: documentRef.getElementById('manualCryptoCreditSummary'),
            manualCryptoCreditWarning: documentRef.getElementById('manualCryptoCreditWarning'),
            manualCryptoCreditStudentGroup: documentRef.getElementById('manualCryptoCreditStudentGroup'),
            manualCryptoCreditStudent: documentRef.getElementById('manualCryptoCreditStudent'),
            manualCryptoCreditAmount: documentRef.getElementById('manualCryptoCreditAmount'),
            manualCryptoCreditNotes: documentRef.getElementById('manualCryptoCreditNotes'),
            manualCryptoCreditNotesLabel: documentRef.getElementById('manualCryptoCreditNotesLabel'),
            manualCryptoCreditErrorAlert: documentRef.getElementById('manualCryptoCreditErrorAlert'),
            manualCryptoCreditSubmitBtn: documentRef.getElementById('manualCryptoCreditSubmitBtn'),
            rejectCryptoModal: documentRef.getElementById('rejectCryptoModal'),
            rejectCryptoForm: documentRef.getElementById('rejectCryptoForm'),
            rejectCryptoSummary: documentRef.getElementById('rejectCryptoSummary'),
            rejectCryptoReason: documentRef.getElementById('rejectCryptoReason'),
            rejectCryptoErrorAlert: documentRef.getElementById('rejectCryptoErrorAlert'),
            rejectCryptoSubmitBtn: documentRef.getElementById('rejectCryptoSubmitBtn'),
            declineClaimModal: documentRef.getElementById('declineClaimModal'),
            declineClaimForm: documentRef.getElementById('declineClaimForm'),
            declineClaimSummary: documentRef.getElementById('declineClaimSummary'),
            declineClaimReason: documentRef.getElementById('declineClaimReason'),
            declineClaimErrorAlert: documentRef.getElementById('declineClaimErrorAlert'),
            declineClaimSubmitBtn: documentRef.getElementById('declineClaimSubmitBtn'),
            receivingAddressFormContainer: documentRef.getElementById('receivingAddressFormContainer'),
            receivingAddressForm: documentRef.getElementById('receivingAddressForm'),
            receivingAddressInput: documentRef.getElementById('receivingAddressInput'),
            receivingAddressPassword: documentRef.getElementById('receivingAddressPassword'),
            receivingAddressErrorAlert: documentRef.getElementById('receivingAddressErrorAlert'),
            receivingAddressSubmitBtn: documentRef.getElementById('receivingAddressSubmitBtn'),
            cancelChangeAddressBtn: documentRef.getElementById('cancelChangeAddressBtn'),
            notificationToastContainer: documentRef.getElementById('notificationToastContainer'),
        };

        updateDisputeCountdowns(elements.financeDisputesContainer);
        updateAddressCountdowns(elements.financeReceivingAddressContainer);
        if (
            (
                elements.financeDisputesContainer
                && typeof elements.financeDisputesContainer.querySelectorAll === 'function'
                && elements.financeDisputesContainer.querySelectorAll('[data-dispute-deadline]').length > 0
            )
            || (
                elements.financeReceivingAddressContainer
                && typeof elements.financeReceivingAddressContainer.querySelectorAll === 'function'
                && elements.financeReceivingAddressContainer.querySelectorAll('[data-address-activates-at]').length > 0
            )
        ) {
            setInterval(function () {
                updateDisputeCountdowns(elements.financeDisputesContainer);
                updateAddressCountdowns(elements.financeReceivingAddressContainer);
            }, 60000);
        }

        let currentManualTopupOfferData = parseManualTopupOfferData(documentRef);

        if (elements.openManualTopupBtn) {
            elements.openManualTopupBtn.addEventListener('click', function () {
                resetManualTopupForm(elements, currentManualTopupOfferData);
            });
        }

        prefillClaimByIdFromQuery(elements, win);

        if (elements.financeClaimsContainer) {
            elements.financeClaimsContainer.addEventListener('click', function (e) {
                const target = e.target && typeof e.target.closest === 'function' ? e.target : null;
                if (!target) return;

                const claimBtn = target.closest('.btn-credit-deposit');
                if (claimBtn) {
                    prefillManualTopupForm(
                        {
                            studentId: claimBtn.dataset.studentId,
                            amount: claimBtn.dataset.amount,
                            reference: claimBtn.dataset.reference,
                            notes: claimBtn.dataset.notes,
                        },
                        elements,
                        currentManualTopupOfferData
                    );
                    toggleModal(elements.manualTopupModal, 'show');
                    return;
                }

                const declineBtn = target.closest('.btn-decline-claim');
                if (declineBtn) {
                    const orderId = declineBtn.dataset.orderId || '';
                    const studentName = declineBtn.dataset.studentName || 'Student';
                    const amount = declineBtn.dataset.amount || '0.00';
                    openCryptoSimpleActionModal({
                        triggerBtn: declineBtn,
                        form: elements.declineClaimForm,
                        summaryEl: elements.declineClaimSummary,
                        inputEl: elements.declineClaimReason,
                        errorAlert: elements.declineClaimErrorAlert,
                        modal: elements.declineClaimModal,
                        summaryText: `Decline payment claim for Order #${orderId} ($${amount}) from ${studentName}.`,
                    });
                }
            });
        }

        if (elements.financePayoutsContainer) {
            elements.financePayoutsContainer.addEventListener('click', async function (e) {
                const target = e.target && typeof e.target.closest === 'function' ? e.target : null;
                if (!target) return;

                const processingBtn = target.closest('.btn-mark-payout-processing');
                if (processingBtn) {
                    await handleDirectFinanceAction(processingBtn, {
                        elements: elements,
                        documentRef: documentRef,
                        defaultSuccessMessage: 'Refund request marked as processing.',
                        fallbackError: 'Unable to mark refund request as processing.',
                    });
                    return;
                }

                const completeBtn = target.closest('.btn-complete-payout');
                if (completeBtn) {
                    openPayoutActionModal({
                        triggerBtn: completeBtn,
                        form: elements.completePayoutForm,
                        summaryEl: elements.completePayoutSummary,
                        inputEl: elements.completePayoutTxhash,
                        errorAlert: elements.completePayoutErrorAlert,
                        modal: elements.completePayoutModal,
                        verb: 'Complete',
                    });
                    return;
                }

                const rejectBtn = target.closest('.btn-reject-payout');
                if (rejectBtn) {
                    openPayoutActionModal({
                        triggerBtn: rejectBtn,
                        form: elements.rejectPayoutForm,
                        summaryEl: elements.rejectPayoutSummary,
                        inputEl: elements.rejectPayoutReason,
                        errorAlert: elements.rejectPayoutErrorAlert,
                        modal: elements.rejectPayoutModal,
                        verb: 'Decline',
                    });
                }
            });
        }

        if (elements.financeCryptoReviewContainer) {
            elements.financeCryptoReviewContainer.addEventListener('click', async function (e) {
                const target = e.target && typeof e.target.closest === 'function' ? e.target : null;
                if (!target) return;

                const approveBtn = target.closest('.btn-crypto-approve');
                if (approveBtn) {
                    await handleDirectFinanceAction(approveBtn, {
                        elements: elements,
                        documentRef: documentRef,
                        defaultSuccessMessage: 'Deposit approved and credited.',
                        fallbackError: 'Unable to approve deposit.',
                    });
                    return;
                }

                const reverifyBtn = target.closest('.btn-crypto-reverify');
                if (reverifyBtn) {
                    await handleDirectFinanceAction(reverifyBtn, {
                        elements: elements,
                        documentRef: documentRef,
                        defaultSuccessMessage: 'Deposit network check completed.',
                        fallbackError: 'Unable to complete network check.',
                    });
                    return;
                }

                const assignBtn = target.closest('.btn-crypto-assign');
                if (assignBtn) {
                    const paymentId = assignBtn.dataset.paymentId || '';
                    const amount = assignBtn.dataset.amount || '0.00';
                    openCryptoSimpleActionModal({
                        triggerBtn: assignBtn,
                        form: elements.assignCryptoForm,
                        summaryEl: elements.assignCryptoSummary,
                        inputEl: elements.assignCryptoStudent,
                        errorAlert: elements.assignCryptoErrorAlert,
                        modal: elements.assignCryptoModal,
                        summaryText: `Assign an active student to unclaimed deposit #${paymentId} ($${amount}) and credit their wallet.`,
                    });
                    return;
                }

                const manualCreditBtn = target.closest('.btn-crypto-manual-credit');
                if (manualCreditBtn) {
                    openCryptoManualCreditModal(manualCreditBtn, elements, false);
                    return;
                }

                const overrideBtn = target.closest('.btn-crypto-override');
                if (overrideBtn) {
                    openCryptoManualCreditModal(overrideBtn, elements, true);
                    return;
                }

                const rejectBtn = target.closest('.btn-crypto-reject');
                if (rejectBtn) {
                    const paymentId = rejectBtn.dataset.paymentId || '';
                    const studentName = rejectBtn.dataset.studentName || 'Student';
                    openCryptoSimpleActionModal({
                        triggerBtn: rejectBtn,
                        form: elements.rejectCryptoForm,
                        summaryEl: elements.rejectCryptoSummary,
                        inputEl: elements.rejectCryptoReason,
                        errorAlert: elements.rejectCryptoErrorAlert,
                        modal: elements.rejectCryptoModal,
                        summaryText: `Permanently reject deposit #${paymentId} (${studentName}).`,
                    });
                }
            });
        }

        if (elements.financeDisputesContainer) {
            elements.financeDisputesContainer.addEventListener('click', function (e) {
                const target = e.target && typeof e.target.closest === 'function' ? e.target : null;
                if (!target) return;

                const resolveBtn = target.closest('.btn-resolve-dispute');
                if (!resolveBtn || !elements.resolveDisputeForm) return;

                const resolution = resolveBtn.dataset.resolution || '';
                const studentName = resolveBtn.dataset.studentName || 'Student';
                const amount = resolveBtn.dataset.amount || '0.00';
                const bookingId = resolveBtn.dataset.bookingId || '';
                const isStudentFavor = resolution === 'STUDENT_FAVOR';

                elements.resolveDisputeForm.action = resolveBtn.dataset.actionUrl || '';
                if (elements.resolveDisputeResolution) {
                    elements.resolveDisputeResolution.value = resolution;
                }
                if (elements.resolveDisputeSummary) {
                    const favorLabel = isStudentFavor ? 'Student Favor' : 'Teacher Favor';
                    elements.resolveDisputeSummary.textContent = (
                        `Resolve dispute for Booking #${bookingId} (${studentName}, $${amount}) in ${favorLabel}?`
                    );
                }
                if (elements.resolveDisputeConsequence) {
                    elements.resolveDisputeConsequence.textContent = isStudentFavor
                        ? `Held funds ($${amount}) will be released back to ${studentName}'s available wallet balance.`
                        : `Held funds ($${amount}) will be consumed as completed lesson revenue.`;
                }
                if (elements.resolveDisputeSubmitBtn) {
                    elements.resolveDisputeSubmitBtn.className = isStudentFavor
                        ? 'btn btn-danger'
                        : 'btn btn-primary';
                    elements.resolveDisputeSubmitBtn.textContent = isStudentFavor
                        ? 'Confirm Student Favor'
                        : 'Confirm Teacher Favor';
                }
                clearErrorAlert(elements.resolveDisputeErrorAlert);
                toggleModal(elements.resolveDisputeModal, 'show');
            });
        }

        if (typeof documentRef.addEventListener === 'function') {
            documentRef.addEventListener('click', function (e) {
                const copyBtn = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('[data-copy-text]')
                    : null;
                if (!copyBtn) return;
                copyTextToClipboard(copyBtn);
            });
        }

        bindFinanceFormSubmit({
            form: elements.manualTopupForm,
            modal: elements.manualTopupModal,
            errorAlert: elements.manualTopupErrorAlert,
            submitBtn: elements.manualTopupSubmitBtn,
            defaultLabel: 'Credit Student Wallet',
            fallbackError: 'Unable to process manual top-up. Please check your inputs.',
            defaultSuccessMessage: 'Manual top-up credited successfully.',
            elements: elements,
            documentRef: documentRef,
            beforeSubmit: function () {
                if (elements.manualTopupIdempotencyKey && !elements.manualTopupIdempotencyKey.value) {
                    elements.manualTopupIdempotencyKey.value = generateIdempotencyToken();
                }
            },
            onSuccess: function (data) {
                if (data && data.manual_topup_offer_data) {
                    currentManualTopupOfferData = data.manual_topup_offer_data;
                } else {
                    currentManualTopupOfferData = parseManualTopupOfferData(documentRef);
                }
                resetManualTopupForm(elements, currentManualTopupOfferData);
            },
        });

        if (elements.manualTopupTargetOffer) {
            elements.manualTopupTargetOffer.addEventListener('change', function () {
                syncManualTopupOfferUI(elements, currentManualTopupOfferData, { prefillAmount: true });
            });
        }
        if (elements.manualTopupStudent) {
            elements.manualTopupStudent.addEventListener('change', function () {
                if (elements.manualTopupTargetOffer && elements.manualTopupTargetOffer.value) {
                    syncManualTopupOfferUI(elements, currentManualTopupOfferData, { prefillAmount: true });
                }
            });
        }

        bindFinanceFormSubmit({
            form: elements.completePayoutForm,
            modal: elements.completePayoutModal,
            errorAlert: elements.completePayoutErrorAlert,
            submitBtn: elements.completePayoutSubmitBtn,
            defaultLabel: 'Confirm & Complete Refund',
            fallbackError: 'Unable to complete refund. Please check the payment reference.',
            defaultSuccessMessage: 'Refund completed successfully.',
            elements: elements,
            documentRef: documentRef,
            onSuccess: function () {
                if (elements.completePayoutTxhash) elements.completePayoutTxhash.value = '';
            },
        });

        bindFinanceFormSubmit({
            form: elements.rejectPayoutForm,
            modal: elements.rejectPayoutModal,
            errorAlert: elements.rejectPayoutErrorAlert,
            submitBtn: elements.rejectPayoutSubmitBtn,
            defaultLabel: 'Decline & Return Funds',
            fallbackError: 'Unable to decline refund. Please provide a reason.',
            defaultSuccessMessage: 'Refund declined and funds returned.',
            elements: elements,
            documentRef: documentRef,
            onSuccess: function () {
                if (elements.rejectPayoutReason) elements.rejectPayoutReason.value = '';
            },
        });

        bindFinanceFormSubmit({
            form: elements.resolveDisputeForm,
            modal: elements.resolveDisputeModal,
            errorAlert: elements.resolveDisputeErrorAlert,
            submitBtn: elements.resolveDisputeSubmitBtn,
            defaultLabel: 'Confirm Resolution',
            fallbackError: 'Unable to resolve this dispute. Please try again.',
            defaultSuccessMessage: 'Dispute resolved successfully.',
            elements: elements,
            documentRef: documentRef,
            beforeSubmit: function () {
                setNotificationToastSuppression(documentRef, 'dispute_resolved', {
                    durationMs: 10000,
                });
            },
            onSuccess: function () {
                setNotificationToastSuppression(documentRef, 'dispute_resolved', {
                    durationMs: 5000,
                });
            },
            onError: function () {
                setNotificationToastSuppression(documentRef, 'dispute_resolved', {
                    active: false,
                });
            },
        });

        if (elements.financeReceivingAddressContainer) {
            elements.financeReceivingAddressContainer.addEventListener('click', function (e) {
                const changeBtn = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('.btn-change-receiving-address')
                    : null;
                if (!changeBtn) return;
                setReceivingAddressFormExpanded(elements, true, { triggerBtn: changeBtn });
            });
        }

        if (elements.cancelChangeAddressBtn) {
            elements.cancelChangeAddressBtn.addEventListener('click', function () {
                setReceivingAddressFormExpanded(elements, false, { clearInputs: true });
            });
        }

        bindFinanceFormSubmit({
            form: elements.receivingAddressForm,
            modal: null,
            errorAlert: elements.receivingAddressErrorAlert,
            submitBtn: elements.receivingAddressSubmitBtn,
            defaultLabel: 'Save Address',
            fallbackError: 'Unable to update deposit wallet address. Please check your inputs.',
            defaultSuccessMessage: 'Deposit wallet address updated.',
            elements: elements,
            documentRef: documentRef,
            onSuccess: function () {
                if (elements.receivingAddressInput) elements.receivingAddressInput.value = '';
                if (elements.receivingAddressPassword) elements.receivingAddressPassword.value = '';
                const hasActiveAddress = Boolean(
                    elements.financeReceivingAddressContainer
                    && typeof elements.financeReceivingAddressContainer.querySelector === 'function'
                    && elements.financeReceivingAddressContainer.querySelector('#activeReceivingAddressCard')
                );
                if (hasActiveAddress) {
                    if (elements.cancelChangeAddressBtn) {
                        elements.cancelChangeAddressBtn.classList.remove('d-none');
                    }
                    setReceivingAddressFormExpanded(elements, false);
                }
            },
            onError: function () {
                if (elements.receivingAddressPassword) elements.receivingAddressPassword.value = '';
            },
        });

        bindFinanceFormSubmit({
            form: elements.assignCryptoForm,
            modal: elements.assignCryptoModal,
            errorAlert: elements.assignCryptoErrorAlert,
            submitBtn: elements.assignCryptoSubmitBtn,
            defaultLabel: 'Assign & Credit Wallet',
            fallbackError: 'Unable to assign student and credit deposit.',
            defaultSuccessMessage: 'Deposit assigned and credited.',
            elements: elements,
            documentRef: documentRef,
            onSuccess: function () {
                if (elements.assignCryptoStudent) elements.assignCryptoStudent.value = '';
            },
        });

        bindFinanceFormSubmit({
            form: elements.manualCryptoCreditForm,
            modal: elements.manualCryptoCreditModal,
            errorAlert: elements.manualCryptoCreditErrorAlert,
            submitBtn: elements.manualCryptoCreditSubmitBtn,
            defaultLabel: 'Credit Student Wallet',
            fallbackError: 'Unable to credit deposit. Please check your inputs.',
            defaultSuccessMessage: 'Deposit credited.',
            elements: elements,
            documentRef: documentRef,
            onSuccess: function () {
                if (elements.manualCryptoCreditStudent) elements.manualCryptoCreditStudent.value = '';
                if (elements.manualCryptoCreditAmount) elements.manualCryptoCreditAmount.value = '';
                if (elements.manualCryptoCreditNotes) elements.manualCryptoCreditNotes.value = '';
            },
        });

        bindFinanceFormSubmit({
            form: elements.rejectCryptoForm,
            modal: elements.rejectCryptoModal,
            errorAlert: elements.rejectCryptoErrorAlert,
            submitBtn: elements.rejectCryptoSubmitBtn,
            defaultLabel: 'Reject Deposit',
            fallbackError: 'Unable to reject deposit. Please provide a rejection reason.',
            defaultSuccessMessage: 'Deposit rejected.',
            elements: elements,
            documentRef: documentRef,
            onSuccess: function () {
                if (elements.rejectCryptoReason) elements.rejectCryptoReason.value = '';
            },
        });

        bindFinanceFormSubmit({
            form: elements.declineClaimForm,
            modal: elements.declineClaimModal,
            errorAlert: elements.declineClaimErrorAlert,
            submitBtn: elements.declineClaimSubmitBtn,
            defaultLabel: 'Decline Claim',
            fallbackError: 'Unable to decline payment claim. Please provide a reason.',
            defaultSuccessMessage: 'Payment claim declined.',
            elements: elements,
            documentRef: documentRef,
            onSuccess: function () {
                if (elements.declineClaimReason) elements.declineClaimReason.value = '';
            },
        });
    }

    return {
        generateIdempotencyToken: generateIdempotencyToken,
        prefillManualTopupForm: prefillManualTopupForm,
        resetManualTopupForm: resetManualTopupForm,
        syncManualTopupOfferUI: syncManualTopupOfferUI,
        showFinanceToast: showFinanceToast,
        copyTextToClipboard: copyTextToClipboard,
        formatDisputeCountdown: formatDisputeCountdown,
        formatAddressCountdown: formatAddressCountdown,
        initTeacherFinance: initTeacherFinance,
    };
}));
