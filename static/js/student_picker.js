(function (root, factory) {
    if (typeof define === 'function' && define.amd) {
        define([], factory);
    } else if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        root.StudentPicker = factory();
    }
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    let instanceCounter = 0;

    function normalizeQuery(str) {
        return String(str || '').trim().toLowerCase();
    }

    function matchesSearchTerms(haystack, query) {
        if (!query) return true;
        const normalized = normalizeQuery(haystack);
        const tokens = query.split(/\s+/).filter(Boolean);
        return tokens.every((token) => normalized.includes(token));
    }

    function dispatchChange(el) {
        if (typeof Event === 'function') {
            el.dispatchEvent(new Event('change', { bubbles: true }));
        } else if (typeof el.dispatchEvent === 'function') {
            el.dispatchEvent({ type: 'change' });
        }
    }

    function wrapSelectValueProperty(select, onSync) {
        if (typeof HTMLSelectElement === 'undefined' || !HTMLSelectElement.prototype) return;
        const descriptor = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
        if (!descriptor || !descriptor.get || !descriptor.set) return;
        try {
            Object.defineProperty(select, 'value', {
                configurable: true,
                get() {
                    return descriptor.get.call(this);
                },
                set(nextVal) {
                    descriptor.set.call(this, nextVal);
                    onSync();
                },
            });
        } catch (e) {
            // Non-configurable in some test environments; fallback listeners still sync.
        }
    }

    function enhanceSingleSelect(select, doc) {
        if (!select || select.dataset.studentPickerEnhanced === 'true') return null;
        select.dataset.studentPickerEnhanced = 'true';

        const uid = ++instanceCounter;
        const listboxId = `student-picker-listbox-${uid}`;
        const emptyOpt = Array.from(select.options).find((o) => o.value === '');
        const placeholder = select.dataset.placeholder || (emptyOpt ? emptyOpt.textContent.trim() : 'Select a student...');
        const hasClearableOption = Boolean(emptyOpt);

        select.classList.add('student-picker-native-select');
        select.setAttribute('tabindex', '-1');
        select.setAttribute('aria-hidden', 'true');

        const wrapper = doc.createElement('div');
        wrapper.className = 'student-picker';

        const triggerWrap = doc.createElement('div');
        triggerWrap.className = 'student-picker-control';

        const trigger = doc.createElement('button');
        trigger.type = 'button';
        trigger.className = 'student-picker-trigger form-select form-select-sm text-start';
        trigger.setAttribute('role', 'combobox');
        trigger.setAttribute('aria-haspopup', 'listbox');
        trigger.setAttribute('aria-expanded', 'false');
        trigger.setAttribute('aria-controls', listboxId);

        const labelSpan = doc.createElement('span');
        labelSpan.className = 'student-picker-label text-truncate';
        trigger.appendChild(labelSpan);

        const clearBtn = doc.createElement('button');
        clearBtn.type = 'button';
        clearBtn.className = 'student-picker-clear d-none';
        clearBtn.setAttribute('aria-label', 'Clear student selection');
        clearBtn.textContent = '×';

        triggerWrap.appendChild(trigger);
        triggerWrap.appendChild(clearBtn);
        wrapper.appendChild(triggerWrap);

        const panel = doc.createElement('div');
        panel.className = 'student-picker-panel d-none';

        const searchInput = doc.createElement('input');
        searchInput.type = 'search';
        searchInput.className = 'student-picker-search form-control form-control-sm';
        searchInput.placeholder = 'Search name, username, or email...';
        searchInput.setAttribute('aria-label', 'Search students');
        searchInput.setAttribute('autocomplete', 'off');

        const list = doc.createElement('ul');
        list.className = 'student-picker-list list-unstyled mb-0';
        list.setAttribute('id', listboxId);
        list.setAttribute('role', 'listbox');

        const emptyNote = doc.createElement('div');
        emptyNote.className = 'student-picker-empty small text-muted text-center py-2 d-none';
        emptyNote.textContent = 'No matching students found.';

        const optionItems = [];
        Array.from(select.options).forEach((opt, idx) => {
            const li = doc.createElement('li');
            li.className = 'student-picker-option';
            li.setAttribute('role', 'option');
            li.setAttribute('id', `${listboxId}-opt-${idx}`);
            li.setAttribute('aria-selected', opt.selected ? 'true' : 'false');
            li.dataset.value = opt.value;
            const labelText = (opt.textContent || '').trim();
            li.dataset.search = `${labelText} ${(opt.dataset && opt.dataset.search) || ''}`.trim();
            li.textContent = labelText;
            if (opt.disabled) {
                li.classList.add('disabled');
                li.setAttribute('aria-disabled', 'true');
            }
            list.appendChild(li);
            optionItems.push(li);
        });

        panel.appendChild(searchInput);
        panel.appendChild(list);
        panel.appendChild(emptyNote);
        wrapper.appendChild(panel);

        if (select.parentElement) {
            select.parentElement.insertBefore(wrapper, select.nextSibling);
        }

        let highlightedIndex = -1;

        function getVisibleOptions() {
            return optionItems.filter((li) => !li.classList.contains('d-none') && !li.classList.contains('disabled'));
        }

        function updateHighlight(nextIndex) {
            const visible = getVisibleOptions();
            optionItems.forEach((li) => li.classList.remove('is-highlighted'));
            if (visible.length === 0 || nextIndex < 0) {
                highlightedIndex = -1;
                searchInput.setAttribute('aria-activedescendant', '');
                return;
            }
            const clamped = Math.max(0, Math.min(nextIndex, visible.length - 1));
            highlightedIndex = clamped;
            const active = visible[clamped];
            active.classList.add('is-highlighted');
            searchInput.setAttribute('aria-activedescendant', active.getAttribute('id') || '');
            if (typeof active.scrollIntoView === 'function') {
                active.scrollIntoView({ block: 'nearest' });
            }
        }

        function syncFromSelect() {
            const selectedOpt = Array.from(select.options).find((o) => o.value === select.value)
                || select.options[select.selectedIndex];
            const currentVal = select.value;
            const displayText = selectedOpt && currentVal !== ''
                ? selectedOpt.textContent.trim()
                : placeholder;

            labelSpan.textContent = displayText;
            labelSpan.classList.toggle('is-placeholder', currentVal === '');
            clearBtn.classList.toggle('d-none', !hasClearableOption || currentVal === '');

            optionItems.forEach((li) => {
                const isSelected = li.dataset.value === currentVal;
                li.classList.toggle('is-selected', isSelected);
                li.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            });
        }

        function filterOptions() {
            const q = normalizeQuery(searchInput.value);
            let visibleCount = 0;
            optionItems.forEach((li) => {
                const matches = matchesSearchTerms(li.dataset.search, q);
                li.classList.toggle('d-none', !matches);
                if (matches) visibleCount += 1;
            });
            emptyNote.classList.toggle('d-none', visibleCount > 0);
            updateHighlight(visibleCount > 0 ? 0 : -1);
        }

        function openPanel() {
            panel.classList.remove('d-none');
            trigger.setAttribute('aria-expanded', 'true');
            filterOptions();
            const visible = getVisibleOptions();
            const selectedIdx = visible.findIndex((li) => li.dataset.value === select.value);
            if (selectedIdx >= 0) updateHighlight(selectedIdx);
            if (typeof searchInput.focus === 'function') {
                searchInput.focus();
            }
        }

        function closePanel(restoreFocus) {
            panel.classList.add('d-none');
            trigger.setAttribute('aria-expanded', 'false');
            searchInput.value = '';
            optionItems.forEach((li) => li.classList.remove('d-none', 'is-highlighted'));
            emptyNote.classList.add('d-none');
            highlightedIndex = -1;
            if (restoreFocus && typeof trigger.focus === 'function') {
                trigger.focus();
            }
        }

        function selectOption(li) {
            if (!li || li.classList.contains('disabled')) return;
            const nextVal = li.dataset.value;
            const changed = select.value !== nextVal;
            select.value = nextVal;
            syncFromSelect();
            closePanel(true);
            if (changed) {
                dispatchChange(select);
            }
        }

        trigger.addEventListener('click', (e) => {
            if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
            if (panel.classList.contains('d-none')) {
                openPanel();
            } else {
                closePanel(false);
            }
        });

        trigger.addEventListener('keydown', (e) => {
            if (!e) return;
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                openPanel();
            } else if (e.key === 'Escape') {
                e.preventDefault();
                closePanel(true);
            }
        });

        clearBtn.addEventListener('click', (e) => {
            if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
            const changed = select.value !== '';
            select.value = '';
            syncFromSelect();
            closePanel(false);
            if (changed) {
                dispatchChange(select);
            }
        });

        searchInput.addEventListener('input', filterOptions);

        searchInput.addEventListener('keydown', (e) => {
            if (!e) return;
            const visible = getVisibleOptions();
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                updateHighlight(highlightedIndex + 1);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                updateHighlight(highlightedIndex <= 0 ? 0 : highlightedIndex - 1);
            } else if (e.key === 'Enter') {
                e.preventDefault();
                if (highlightedIndex >= 0 && visible[highlightedIndex]) {
                    selectOption(visible[highlightedIndex]);
                }
            } else if (e.key === 'Escape') {
                e.preventDefault();
                closePanel(true);
            }
        });

        optionItems.forEach((li) => {
            li.addEventListener('click', (e) => {
                if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
                selectOption(li);
            });
        });

        select.addEventListener('change', syncFromSelect);
        select.addEventListener('invalid', () => {
            if (typeof trigger.focus === 'function') trigger.focus();
        });

        const parentForm = typeof select.closest === 'function' ? select.closest('form') : null;
        if (parentForm) {
            parentForm.addEventListener('reset', () => {
                setTimeout(syncFromSelect, 0);
            });
        }

        const parentModal = typeof select.closest === 'function' ? select.closest('.modal') : null;
        if (parentModal) {
            parentModal.addEventListener('shown.bs.modal', syncFromSelect);
            parentModal.addEventListener('hidden.bs.modal', () => closePanel(false));
        }

        doc.addEventListener('click', (e) => {
            if (e && e.target && !wrapper.contains(e.target)) {
                closePanel(false);
            }
        });

        wrapSelectValueProperty(select, syncFromSelect);
        syncFromSelect();
        return wrapper;
    }

    function enhanceMultiSelect(container, doc) {
        if (!container || container.dataset.studentPickerEnhanced === 'true') return null;
        if (container.dataset.studentPickerManaged === 'true') return null;
        container.dataset.studentPickerEnhanced = 'true';

        const uid = ++instanceCounter;
        const searchInput = container.querySelector('[data-student-picker-search], .student-filter-search');
        const panel = container.querySelector('[data-student-picker-panel], .student-filter-panel');
        const emptyNote = container.querySelector('[data-student-picker-empty]');
        const clearBtn = container.querySelector('[data-student-picker-clear]');
        const countBadge = container.querySelector('[data-student-picker-count]');
        const listEl = container.querySelector('[role="listbox"], .student-filter-list');
        const checkboxes = Array.from(container.querySelectorAll('input[type="checkbox"]'));

        if (listEl && !listEl.getAttribute('id')) {
            listEl.setAttribute('id', `student-picker-multi-list-${uid}`);
        }
        if (listEl) {
            listEl.setAttribute('role', 'listbox');
            listEl.setAttribute('aria-multiselectable', 'true');
        }
        if (searchInput) {
            searchInput.setAttribute('role', 'combobox');
            searchInput.setAttribute('aria-expanded', 'false');
            if (listEl && listEl.getAttribute('id')) {
                searchInput.setAttribute('aria-controls', listEl.getAttribute('id'));
            }
        }

        function getOptionRows() {
            return checkboxes.map((cb, idx) => {
                const row = (typeof cb.closest === 'function'
                    ? (cb.closest('[data-student-picker-option], .student-filter-option, li, label'))
                    : null) || cb.parentElement;
                if (row && !row.getAttribute('id')) {
                    row.setAttribute('id', `student-picker-multi-${uid}-opt-${idx}`);
                }
                if (row) {
                    row.setAttribute('role', 'option');
                    row.setAttribute('aria-selected', cb.checked ? 'true' : 'false');
                }
                const rowText = row ? (row.textContent || '').trim() : '';
                const extraSearch = (row && row.dataset && row.dataset.search) || (cb.dataset && cb.dataset.search) || '';
                return {
                    checkbox: cb,
                    row,
                    searchText: `${rowText} ${extraSearch}`.trim(),
                };
            });
        }

        let highlightedIndex = -1;

        function getVisibleRows() {
            return getOptionRows().filter(({ row }) => row && !row.classList.contains('d-none'));
        }

        function updateHighlight(nextIndex) {
            const allRows = getOptionRows();
            allRows.forEach(({ row }) => row && row.classList.remove('is-highlighted'));
            const visible = getVisibleRows();
            if (visible.length === 0 || nextIndex < 0) {
                highlightedIndex = -1;
                if (searchInput) searchInput.setAttribute('aria-activedescendant', '');
                return;
            }
            const clamped = Math.max(0, Math.min(nextIndex, visible.length - 1));
            highlightedIndex = clamped;
            const activeRow = visible[clamped].row;
            activeRow.classList.add('is-highlighted');
            if (searchInput) {
                searchInput.setAttribute('aria-activedescendant', activeRow.getAttribute('id') || '');
            }
            if (typeof activeRow.scrollIntoView === 'function') {
                activeRow.scrollIntoView({ block: 'nearest' });
            }
        }

        function syncSelectionCount() {
            const selectedCount = checkboxes.filter((cb) => cb.checked).length;
            getOptionRows().forEach(({ checkbox, row }) => {
                if (row) row.setAttribute('aria-selected', checkbox.checked ? 'true' : 'false');
            });
            if (countBadge) {
                countBadge.textContent = String(selectedCount);
                countBadge.classList.toggle('d-none', selectedCount === 0);
            }
            if (clearBtn) {
                clearBtn.classList.toggle('d-none', selectedCount === 0);
            }
        }

        function filterRows() {
            const q = searchInput ? normalizeQuery(searchInput.value) : '';
            const rows = getOptionRows();
            let visibleCount = 0;
            rows.forEach(({ row, searchText }) => {
                if (!row) return;
                const matches = matchesSearchTerms(searchText, q);
                row.classList.toggle('d-none', !matches);
                if (matches) visibleCount += 1;
            });
            if (emptyNote) {
                emptyNote.classList.toggle('d-none', visibleCount > 0);
            }
            updateHighlight(visibleCount > 0 ? 0 : -1);
        }

        function resetSearchAndClose() {
            if (searchInput) {
                searchInput.value = '';
                searchInput.setAttribute('aria-expanded', 'false');
            }
            filterRows();
            updateHighlight(-1);
            if (panel) {
                panel.classList.remove('open');
            }
        }

        if (searchInput) {
            searchInput.addEventListener('focus', () => {
                searchInput.setAttribute('aria-expanded', 'true');
            });
            searchInput.addEventListener('input', filterRows);
            searchInput.addEventListener('keydown', (e) => {
                if (!e) return;
                const visible = getVisibleRows();
                if (e.key === 'ArrowDown') {
                    e.preventDefault();
                    updateHighlight(highlightedIndex + 1);
                } else if (e.key === 'ArrowUp') {
                    e.preventDefault();
                    updateHighlight(highlightedIndex <= 0 ? 0 : highlightedIndex - 1);
                } else if (e.key === 'Escape') {
                    e.preventDefault();
                    resetSearchAndClose();
                } else if (e.key === 'Enter') {
                    const targetRow = visible[highlightedIndex] || (visible.length === 1 ? visible[0] : null);
                    if (targetRow) {
                        e.preventDefault();
                        const cb = targetRow.checkbox;
                        cb.checked = !cb.checked;
                        syncSelectionCount();
                        dispatchChange(cb);
                    }
                }
            });
        }

        checkboxes.forEach((cb) => {
            cb.addEventListener('change', syncSelectionCount);
        });

        if (clearBtn) {
            clearBtn.addEventListener('click', (e) => {
                if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
                checkboxes.forEach((cb) => {
                    if (cb.checked) {
                        cb.checked = false;
                        dispatchChange(cb);
                    }
                });
                syncSelectionCount();
            });
        }

        doc.addEventListener('click', (e) => {
            if (e && e.target && !container.contains(e.target) && searchInput && searchInput.value) {
                searchInput.value = '';
                searchInput.setAttribute('aria-expanded', 'false');
                filterRows();
                updateHighlight(-1);
            }
        });

        syncSelectionCount();
        filterRows();
        updateHighlight(-1);
        return container;
    }

    function enhanceStudentPickers(docRef) {
        const doc = docRef || (typeof document !== 'undefined' ? document : null);
        if (!doc) return [];

        const nodes = Array.from(doc.querySelectorAll('[data-student-picker]'));
        const enhanced = [];
        nodes.forEach((el) => {
            const mode = el.getAttribute ? el.getAttribute('data-student-picker') : '';
            if (el.tagName && el.tagName.toUpperCase() === 'SELECT') {
                const res = enhanceSingleSelect(el, doc);
                if (res) enhanced.push(res);
            } else if (mode === 'multi') {
                const res = enhanceMultiSelect(el, doc);
                if (res) enhanced.push(res);
            }
        });
        return enhanced;
    }

    if (typeof document !== 'undefined') {
        document.addEventListener('DOMContentLoaded', () => enhanceStudentPickers(document));
    }

    return {
        enhanceStudentPickers,
        enhanceSingleSelect,
        enhanceMultiSelect,
        matchesSearchTerms,
    };
}));
