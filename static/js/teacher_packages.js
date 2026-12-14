/**
 * teacher_packages.js - Teacher Packages Dashboard controller for custom offer
 * form field visibility, active toggling, Extend Expiry modal, and Clawback Preview.
 */

(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        root.TeacherPackages = factory();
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

    function syncCustomOfferFormGroups(doc) {
        const pricingModeSelect = doc.getElementById('id_pricing_mode');
        const visibilitySelect = doc.getElementById('id_visibility');
        const discountGroups = doc.querySelectorAll('.custom-offer-discount-group');
        const fixedGroups = doc.querySelectorAll('.custom-offer-fixed-group');
        const eligibleGroups = doc.querySelectorAll('.custom-offer-eligible-group');

        if (pricingModeSelect) {
            const isFixed = pricingModeSelect.value === 'FIXED_PRICE';
            for (let i = 0; i < discountGroups.length; i++) {
                discountGroups[i].classList.toggle('d-none', isFixed);
            }
            for (let i = 0; i < fixedGroups.length; i++) {
                fixedGroups[i].classList.toggle('d-none', !isFixed);
            }
        }
        if (visibilitySelect) {
            const isPrivate = visibilitySelect.value === 'PRIVATE';
            for (let i = 0; i < eligibleGroups.length; i++) {
                eligibleGroups[i].classList.toggle('d-none', !isPrivate);
            }
        }
    }

    function initEligibleStudentsPicker(doc) {
        const pickerWrap = doc.getElementById('eligibleStudentsPickerWrap');
        const searchInput = doc.getElementById('eligibleStudentsSearchInput');
        const checklist = doc.getElementById('eligibleStudentsChecklist');
        const countBadge = doc.getElementById('eligibleStudentsSelectedCount');
        const chipsContainer = doc.getElementById('eligibleStudentsSelectedChips');
        const emptyNote = doc.getElementById('eligibleStudentsEmptyNote');
        if (!checklist) return null;

        function isOpen() {
            return !checklist.classList.contains('d-none');
        }

        function openDropdown() {
            checklist.classList.remove('d-none');
            if (searchInput && typeof searchInput.setAttribute === 'function') {
                searchInput.setAttribute('aria-expanded', 'true');
            }
            filterStudentRows();
        }

        function closeDropdown() {
            checklist.classList.add('d-none');
            if (searchInput && typeof searchInput.setAttribute === 'function') {
                searchInput.setAttribute('aria-expanded', 'false');
            }
        }

        function targetInsidePicker(target) {
            if (!target) return false;
            if (pickerWrap && typeof pickerWrap.contains === 'function') {
                return pickerWrap.contains(target);
            }
            if (target === searchInput || target === checklist || target === pickerWrap) {
                return true;
            }
            if (typeof target.closest === 'function') {
                return Boolean(
                    target.closest('#eligibleStudentsPickerWrap')
                    || target.closest('#eligibleStudentsChecklist')
                );
            }
            return false;
        }

        function getRows() {
            const checkboxes = checklist.querySelectorAll('.eligible-student-checkbox');
            const rows = [];
            for (let i = 0; i < checkboxes.length; i++) {
                const cb = checkboxes[i];
                if (cb.tagName && cb.tagName.toUpperCase() !== 'INPUT') continue;
                const row = typeof cb.closest === 'function' ? cb.closest('li') : null;
                const label = typeof cb.closest === 'function' ? cb.closest('label') : null;
                rows.push({
                    checkbox: cb,
                    row: row || label || cb,
                    text: label ? (label.textContent || '').trim() : (cb.value || ''),
                });
            }
            return rows;
        }

        function renderSelectedSummary() {
            const rows = getRows();
            const selected = [];
            for (let i = 0; i < rows.length; i++) {
                if (rows[i].checkbox.checked) {
                    selected.push(rows[i]);
                }
            }
            if (countBadge) {
                countBadge.textContent = `${selected.length} selected`;
            }
            if (chipsContainer) {
                chipsContainer.innerHTML = '';
                chipsContainer.classList.toggle('d-none', selected.length === 0);
                for (let i = 0; i < selected.length; i++) {
                    const item = selected[i];
                    const chip = doc.createElement('button');
                    chip.type = 'button';
                    chip.className = 'btn btn-link p-0 text-decoration-none eligible-students-chip';
                    chip.textContent = `${item.text.split(' · ')[0]} ×`;
                    chip.setAttribute('aria-label', `Remove ${item.text}`);
                    chip.dataset.studentValue = String(item.checkbox.value || '');
                    chip.addEventListener('click', function (e) {
                        if (e && typeof e.stopPropagation === 'function') {
                            e.stopPropagation();
                        }
                        item.checkbox.checked = false;
                        renderSelectedSummary();
                    });
                    chipsContainer.appendChild(chip);
                }
            }
        }

        function filterStudentRows() {
            const query = searchInput ? (searchInput.value || '').trim().toLowerCase() : '';
            const rows = getRows();
            let visibleCount = 0;
            for (let i = 0; i < rows.length; i++) {
                const match = !query || rows[i].text.toLowerCase().indexOf(query) !== -1;
                rows[i].row.classList.toggle('d-none', !match);
                if (match) visibleCount += 1;
            }
            if (emptyNote) {
                emptyNote.classList.toggle('d-none', visibleCount > 0 || rows.length === 0);
            }
        }

        if (searchInput) {
            searchInput.addEventListener('focus', openDropdown);
            searchInput.addEventListener('click', openDropdown);
            searchInput.addEventListener('input', function () {
                if (!isOpen()) openDropdown();
                else filterStudentRows();
            });
        }
        checklist.addEventListener('change', function () {
            renderSelectedSummary();
        });
        doc.addEventListener('click', function (e) {
            if (!isOpen()) return;
            if (!targetInsidePicker(e && e.target)) {
                closeDropdown();
            }
        });
        doc.addEventListener(
            'keydown',
            function (e) {
                if (e && e.key === 'Escape' && isOpen()) {
                    if (typeof e.preventDefault === 'function') e.preventDefault();
                    if (typeof e.stopPropagation === 'function') e.stopPropagation();
                    if (typeof e.stopImmediatePropagation === 'function') {
                        e.stopImmediatePropagation();
                    }
                    closeDropdown();
                }
            },
            true
        );

        closeDropdown();
        renderSelectedSummary();
        filterStudentRows();
        return {
            openDropdown: openDropdown,
            closeDropdown: closeDropdown,
            isOpen: isOpen,
            filterStudentRows: filterStudentRows,
            renderSelectedSummary: renderSelectedSummary,
        };
    }

    function initTeacherPackages(doc, win) {
        const documentRef = doc || (typeof document !== 'undefined' ? document : null);
        const windowRef = win || (typeof window !== 'undefined' ? window : null);
        if (!documentRef) return null;

        const boundMarker =
            documentRef.getElementById('createCustomOfferModal')
            || documentRef.getElementById('extendExpiryModal')
            || documentRef.getElementById('teacherClawbackPreviewModal')
            || documentRef.querySelector('.standard-tier-form')
            || documentRef.querySelector('.btn-copy-offer-link')
            || documentRef.getElementById('studentPackagesFilterForm')
            || documentRef.body;
        if (boundMarker && boundMarker.dataset) {
            if (boundMarker.dataset.teacherPackagesBound === 'true') {
                return null;
            }
            boundMarker.dataset.teacherPackagesBound = 'true';
        }

        syncCustomOfferFormGroups(documentRef);
        const studentPicker = initEligibleStudentsPicker(documentRef);

        const pricingModeSelect = documentRef.getElementById('id_pricing_mode');
        const visibilitySelect = documentRef.getElementById('id_visibility');
        if (pricingModeSelect) {
            pricingModeSelect.addEventListener('change', function () {
                syncCustomOfferFormGroups(documentRef);
            });
        }
        if (visibilitySelect) {
            visibilitySelect.addEventListener('change', function () {
                syncCustomOfferFormGroups(documentRef);
            });
        }

        const createModal = documentRef.getElementById('createCustomOfferModal');
        if (createModal && createModal.dataset && createModal.dataset.openOnLoad === 'true') {
            toggleModal(createModal, windowRef, 'show');
        }

        const extendModal = documentRef.getElementById('extendExpiryModal');
        const extendForm = documentRef.getElementById('extendExpiryForm');
        const extendSummary = documentRef.getElementById('extendExpirySummary');
        const extendError = documentRef.getElementById('extendExpiryErrorAlert');
        const extendDateInput = documentRef.getElementById('extendExpiryDateInput');
        const extendReasonInput = documentRef.getElementById('extendExpiryReasonInput');
        const extendSubmitBtn = documentRef.getElementById('extendExpirySubmitBtn');

        const clawbackModal = documentRef.getElementById('teacherClawbackPreviewModal');
        const clawbackError = documentRef.getElementById('teacherClawbackErrorAlert');
        const clawbackMeta = documentRef.getElementById('teacherClawbackStudentMeta');
        const clawbackTotalPaid = documentRef.getElementById('teacherClawbackTotalPaid');
        const clawbackUsedRegular = documentRef.getElementById('teacherClawbackUsedRegular');
        const clawbackAmount = documentRef.getElementById('teacherClawbackAmount');
        const clawbackRefund = documentRef.getElementById('teacherClawbackRefund');
        const clawbackBlockNote = documentRef.getElementById('teacherClawbackBlockNote');

        function initStandardTierDirtyTracking() {
            const forms = documentRef.querySelectorAll('.standard-tier-form');
            for (let i = 0; i < forms.length; i++) {
                const form = forms[i];
                const saveBtn = form.querySelector('.btn-save-standard-tier');
                if (!saveBtn) continue;

                const controls = form.querySelectorAll('input, select, textarea');
                const tracked = [];
                for (let j = 0; j < controls.length; j++) {
                    const el = controls[j];
                    if ((el.type || '').toLowerCase() === 'hidden') continue;
                    const isBool = el.type === 'checkbox' || el.type === 'radio';
                    tracked.push({
                        el: el,
                        isBool: isBool,
                        initial: isBool ? Boolean(el.checked) : String(el.value || ''),
                    });
                }

                function syncSaveState() {
                    let dirty = false;
                    for (let k = 0; k < tracked.length; k++) {
                        const item = tracked[k];
                        const current = item.isBool
                            ? Boolean(item.el.checked)
                            : String(item.el.value || '');
                        if (current !== item.initial) {
                            dirty = true;
                            break;
                        }
                    }
                    saveBtn.disabled = !dirty;
                }

                for (let k = 0; k < tracked.length; k++) {
                    tracked[k].el.addEventListener('input', syncSaveState);
                    tracked[k].el.addEventListener('change', syncSaveState);
                }
                syncSaveState();
            }
        }

        function initStudentPackagesAutoFilter() {
            const filterForm = documentRef.getElementById('studentPackagesFilterForm');
            if (!filterForm) return;

            function submitFilters() {
                if (typeof filterForm.requestSubmit === 'function') {
                    filterForm.requestSubmit();
                } else if (typeof filterForm.submit === 'function') {
                    filterForm.submit();
                }
            }

            const studentSelect = documentRef.getElementById('filterStudentSelect');
            const statusSelect = documentRef.getElementById('filterStatusSelect');
            if (studentSelect) {
                studentSelect.addEventListener('change', submitFilters);
            }
            if (statusSelect) {
                statusSelect.addEventListener('change', submitFilters);
            }
        }

        async function copyOfferLink(btn) {
            if (!btn || btn.disabled) return false;
            const rawPath = btn.dataset ? btn.dataset.copyOfferLink : '';
            if (!rawPath) return false;

            const origin = windowRef && windowRef.location && windowRef.location.origin
                ? windowRef.location.origin
                : '';
            const fullUrl = origin && rawPath.charAt(0) === '/' ? `${origin}${rawPath}` : rawPath;
            const clipboard = windowRef && windowRef.navigator && windowRef.navigator.clipboard
                ? windowRef.navigator.clipboard
                : (typeof navigator !== 'undefined' ? navigator.clipboard : null);

            if (!clipboard || typeof clipboard.writeText !== 'function') {
                return false;
            }
            try {
                await clipboard.writeText(fullUrl);
            } catch (_) {
                return false;
            }

            if (!btn.dataset) btn.dataset = {};
            if (!btn.dataset.originalLabel) {
                btn.dataset.originalLabel = (btn.textContent || 'Copy Offer Link').trim() || 'Copy Offer Link';
            }
            const originalLabel = btn.dataset.originalLabel;

            const clearTimer = windowRef && typeof windowRef.clearTimeout === 'function'
                ? windowRef.clearTimeout.bind(windowRef)
                : clearTimeout;
            const setTimer = windowRef && typeof windowRef.setTimeout === 'function'
                ? windowRef.setTimeout.bind(windowRef)
                : setTimeout;

            if (btn._copyResetTimer) {
                clearTimer(btn._copyResetTimer);
            }
            btn.textContent = 'Copied! ✓';
            btn._copyResetTimer = setTimer(function () {
                btn.textContent = originalLabel;
                btn._copyResetTimer = null;
            }, 2000);
            return true;
        }

        function resolveTabUrlPersistence() {
            if (windowRef && windowRef.TutorApp && typeof windowRef.TutorApp.initTabUrlPersistence === 'function') {
                return windowRef.TutorApp.initTabUrlPersistence;
            }
            if (typeof require === 'function') {
                try {
                    const mainMod = require('./main.js');
                    if (mainMod && typeof mainMod.initTabUrlPersistence === 'function') {
                        return mainMod.initTabUrlPersistence;
                    }
                } catch (_) {
                    return null;
                }
            }
            return null;
        }

        function initPackagesTabPersistence() {
            const persistFn = resolveTabUrlPersistence();
            if (typeof persistFn !== 'function') return;

            const offersTab = documentRef.getElementById('teacherOffersTab');
            const studentsTab = documentRef.getElementById('teacherStudentPackagesTab');
            persistFn({
                tabsContainer: documentRef.getElementById('teacherPackagesTabs'),
                defaultKey: 'offers',
                windowRef: windowRef,
                tabMap: {
                    offers: offersTab,
                    teacherofferspane: offersTab,
                    students: studentsTab,
                    teacherstudentpackagespane: studentsTab,
                },
            });
        }

        initStandardTierDirtyTracking();
        initStudentPackagesAutoFilter();
        initPackagesTabPersistence();

        async function toggleOfferActive(btn) {
            const url = btn.dataset ? btn.dataset.toggleUrl : '';
            if (!url) return null;
            btn.disabled = true;
            try {
                const response = await fetch(url, {
                    method: 'POST',
                    headers: {
                        'Accept': 'application/json',
                        'X-Requested-With': 'XMLHttpRequest',
                        'X-CSRFToken': getCsrfToken(documentRef),
                    },
                    body: '',
                });
                const data = await response.json();
                if (response.ok && data && data.success) {
                    const row = btn.closest('tr');
                    const badge = row ? row.querySelector('.offer-status-badge') : null;
                    if (badge) {
                        badge.textContent = data.is_active ? 'Active' : 'Archived';
                        badge.className = data.is_active
                            ? 'badge offer-status-badge bg-success-subtle text-success'
                            : 'badge offer-status-badge text-bg-secondary';
                    }
                    const copyBtn = row ? row.querySelector('.btn-copy-offer-link') : null;
                    if (copyBtn) {
                        copyBtn.disabled = !data.is_active;
                        const nextTitle = data.is_active
                            ? 'Copy direct storefront link'
                            : 'Activate offer to copy link';
                        copyBtn.title = nextTitle;
                        if (typeof copyBtn.setAttribute === 'function') {
                            copyBtn.setAttribute('title', nextTitle);
                        }
                    }
                    btn.textContent = data.is_active ? 'Deactivate' : 'Activate';
                }
                return data;
            } finally {
                btn.disabled = false;
            }
        }

        async function submitExtendExpiry() {
            if (!extendForm) return null;
            const actionUrl = extendForm.getAttribute('action') || extendForm.action || '';
            if (!actionUrl) return null;
            if (extendError) {
                extendError.textContent = '';
                extendError.classList.add('d-none');
            }
            if (extendSubmitBtn) extendSubmitBtn.disabled = true;

            const body = new URLSearchParams();
            body.set('new_expires_date', extendDateInput ? extendDateInput.value : '');
            body.set('reason', extendReasonInput ? extendReasonInput.value : '');

            let response;
            let data = null;
            try {
                response = await fetch(actionUrl, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/x-www-form-urlencoded',
                        'Accept': 'application/json',
                        'X-Requested-With': 'XMLHttpRequest',
                        'X-CSRFToken': getCsrfToken(documentRef),
                    },
                    body: body.toString(),
                });
                data = await response.json();
            } catch (_) {
                if (extendSubmitBtn) extendSubmitBtn.disabled = false;
                if (extendError) {
                    extendError.textContent = 'Network error. Please try again.';
                    extendError.classList.remove('d-none');
                }
                return null;
            }

            if (extendSubmitBtn) extendSubmitBtn.disabled = false;
            if (!response.ok || !data || !data.success) {
                if (extendError) {
                    extendError.textContent = (data && data.error) || 'Could not extend expiration.';
                    extendError.classList.remove('d-none');
                }
                return { ok: false, status: response.status, data: data };
            }

            toggleModal(extendModal, windowRef, 'hide');
            const statusBadge = documentRef.querySelector(`[data-pkg-status-badge="${data.package_id}"]`);
            if (statusBadge && data.status_display) {
                statusBadge.textContent = data.status_display;
            }
            const expiryCell = documentRef.querySelector(`[data-pkg-expiry-cell="${data.package_id}"]`);
            if (expiryCell && data.expires_at_display) {
                expiryCell.textContent = data.expires_at_display;
            }
            return { ok: true, status: response.status, data: data };
        }

        function resetClawbackPreviewFields() {
            if (clawbackMeta) clawbackMeta.textContent = '—';
            if (clawbackTotalPaid) clawbackTotalPaid.textContent = '$0.00';
            if (clawbackUsedRegular) clawbackUsedRegular.textContent = '$0.00';
            if (clawbackAmount) clawbackAmount.textContent = '$0.00';
            if (clawbackRefund) clawbackRefund.textContent = '$0.00';
        }

        async function openClawbackPreview(previewUrl) {
            if (!previewUrl) return null;
            resetClawbackPreviewFields();
            if (clawbackError) {
                clawbackError.textContent = '';
                clawbackError.classList.add('d-none');
            }
            if (clawbackBlockNote) {
                clawbackBlockNote.textContent = '';
                clawbackBlockNote.classList.add('d-none');
            }
            toggleModal(clawbackModal, windowRef, 'show');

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
                if (clawbackError) {
                    clawbackError.textContent = 'Network error loading refund breakdown.';
                    clawbackError.classList.remove('d-none');
                }
                return null;
            }

            if (!response.ok || !data || !data.success) {
                if (clawbackError) {
                    clawbackError.textContent = (data && data.error) || 'Failed to load preview.';
                    clawbackError.classList.remove('d-none');
                }
                return null;
            }
            if (clawbackMeta) {
                clawbackMeta.textContent = `${data.student_name} · ${data.title} (${data.status_display})`;
            }
            if (clawbackTotalPaid) clawbackTotalPaid.textContent = `$${data.total_paid}`;
            if (clawbackUsedRegular) clawbackUsedRegular.textContent = `$${data.used_at_regular}`;
            if (clawbackAmount) clawbackAmount.textContent = `$${data.clawback_amount}`;
            if (clawbackRefund) clawbackRefund.textContent = `$${data.refund_amount}`;
            if (!data.can_cancel && clawbackBlockNote) {
                clawbackBlockNote.textContent = data.block_reason || '';
                clawbackBlockNote.classList.toggle('d-none', !data.block_reason);
            }
            return data;
        }

        documentRef.addEventListener('click', function (e) {
            const copyBtn = e.target && typeof e.target.closest === 'function'
                ? e.target.closest('.btn-copy-offer-link')
                : null;
            if (copyBtn) {
                copyOfferLink(copyBtn);
                return;
            }

            const toggleBtn = e.target && typeof e.target.closest === 'function'
                ? e.target.closest('.btn-toggle-offer-active')
                : null;
            if (toggleBtn) {
                toggleOfferActive(toggleBtn);
                return;
            }

            const extBtn = e.target && typeof e.target.closest === 'function'
                ? e.target.closest('.btn-open-extend-expiry')
                : null;
            if (extBtn && extendForm) {
                extendForm.action = extBtn.dataset.extendUrl || '';
                if (extendSummary) {
                    extendSummary.textContent =
                        `${extBtn.dataset.studentName || ''} · ${extBtn.dataset.packageTitle || ''}`;
                }
                if (extendDateInput) {
                    extendDateInput.min = extBtn.dataset.minDate || '';
                    extendDateInput.value = extBtn.dataset.minDate || '';
                }
                if (extendReasonInput) extendReasonInput.value = '';
                if (extendError) {
                    extendError.textContent = '';
                    extendError.classList.add('d-none');
                }
                toggleModal(extendModal, windowRef, 'show');
                return;
            }

            const prevBtn = e.target && typeof e.target.closest === 'function'
                ? e.target.closest('.btn-open-teacher-clawback-preview')
                : null;
            if (prevBtn) {
                openClawbackPreview(prevBtn.dataset.previewUrl);
            }
        });

        if (extendForm) {
            extendForm.addEventListener('submit', function (e) {
                if (e && typeof e.preventDefault === 'function') e.preventDefault();
                submitExtendExpiry();
            });
        }

        return {
            syncCustomOfferFormGroups: function () { syncCustomOfferFormGroups(documentRef); },
            studentPicker: studentPicker,
            copyOfferLink: copyOfferLink,
            toggleOfferActive: toggleOfferActive,
            submitExtendExpiry: submitExtendExpiry,
            openClawbackPreview: openClawbackPreview,
        };
    }

    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('DOMContentLoaded', function () {
            initTeacherPackages(document, window);
        });
    }

    return {
        initTeacherPackages: initTeacherPackages,
        syncCustomOfferFormGroups: syncCustomOfferFormGroups,
    };
}));
