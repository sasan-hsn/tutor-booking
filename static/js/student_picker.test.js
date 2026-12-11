const { test, describe } = require('node:test');
const assert = require('node:assert');

const StudentPicker = require('./student_picker.js');

function createMockElement(tagName, attrs = {}) {
    const classes = new Set((attrs.className || '').split(/\s+/).filter(Boolean));
    const listeners = {};
    const el = {
        tagName: tagName.toUpperCase(),
        attributes: {},
        dataset: { ...(attrs.dataset || {}) },
        style: {},
        children: [],
        parentElement: null,
        _value: attrs.value !== undefined ? String(attrs.value) : '',
        _textContent: attrs.textContent || '',
        _innerHTML: '',
        type: attrs.type || '',
        checked: Boolean(attrs.checked),
        disabled: Boolean(attrs.disabled),
        selected: Boolean(attrs.selected),
        id: attrs.id || '',
        name: attrs.name || '',
        placeholder: attrs.placeholder || '',
        focused: false,
        classList: {
            add(...names) {
                names.forEach((n) => classes.add(n));
            },
            remove(...names) {
                names.forEach((n) => classes.delete(n));
            },
            toggle(name, force) {
                if (force === undefined) {
                    if (classes.has(name)) classes.delete(name);
                    else classes.add(name);
                } else if (force) {
                    classes.add(name);
                } else {
                    classes.delete(name);
                }
            },
            contains(name) {
                return classes.has(name);
            },
        },
        get className() {
            return Array.from(classes).join(' ');
        },
        set className(val) {
            classes.clear();
            String(val || '').split(/\s+/).filter(Boolean).forEach((n) => classes.add(n));
        },
        get value() {
            return el._value;
        },
        set value(val) {
            el._value = String(val);
            if (el.tagName === 'SELECT') {
                el.options.forEach((opt) => {
                    opt.selected = opt.value === el._value;
                });
            }
        },
        get textContent() {
            if (el.children.length > 0 && !el._textContent) {
                return el.children.map((c) => c.textContent).join(' ');
            }
            return el._textContent;
        },
        set textContent(val) {
            el._textContent = String(val);
            el.children = [];
        },
        get innerHTML() {
            return el._innerHTML;
        },
        set innerHTML(val) {
            el._innerHTML = String(val);
            if (val === '') el.children = [];
        },
        get options() {
            return el.children.filter((c) => c.tagName === 'OPTION');
        },
        get selectedIndex() {
            return el.options.findIndex((o) => o.value === el._value);
        },
        setAttribute(k, v) {
            el.attributes[k] = String(v);
            if (k === 'id') el.id = String(v);
            if (k.startsWith('data-')) {
                const camel = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
                el.dataset[camel] = String(v);
            }
        },
        getAttribute(k) {
            return el.attributes[k] !== undefined ? el.attributes[k] : null;
        },
        appendChild(child) {
            child.parentElement = el;
            el.children.push(child);
            return child;
        },
        insertBefore(newNode, refNode) {
            const idx = el.children.indexOf(refNode);
            newNode.parentElement = el;
            if (idx === -1) el.children.push(newNode);
            else el.children.splice(idx, 0, newNode);
            return newNode;
        },
        get nextSibling() {
            if (!el.parentElement) return null;
            const idx = el.parentElement.children.indexOf(el);
            return el.parentElement.children[idx + 1] || null;
        },
        contains(target) {
            if (target === el) return true;
            return el.children.some((c) => c.contains(target));
        },
        matches(selector) {
            if (selector.startsWith('.')) return classes.has(selector.slice(1));
            if (selector.startsWith('[data-')) {
                const key = selector.slice(6, -1).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
                return el.dataset[key] !== undefined;
            }
            return el.tagName.toLowerCase() === selector.toLowerCase();
        },
        closest(selector) {
            let cur = el;
            while (cur) {
                if (cur.matches && cur.matches(selector)) return cur;
                cur = cur.parentElement;
            }
            return null;
        },
        querySelectorAll(selector) {
            const results = [];
            function walk(node) {
                for (const child of node.children) {
                    if (matchesComplex(child, selector)) results.push(child);
                    walk(child);
                }
            }
            walk(el);
            return results;
        },
        querySelector(selector) {
            return el.querySelectorAll(selector)[0] || null;
        },
        addEventListener(evt, fn) {
            if (!listeners[evt]) listeners[evt] = [];
            listeners[evt].push(fn);
        },
        dispatchEvent(evt) {
            const eventObj = typeof evt === 'string' ? { type: evt } : evt;
            eventObj.target = eventObj.target || el;
            eventObj.preventDefault = eventObj.preventDefault || (() => {});
            eventObj.stopPropagation = eventObj.stopPropagation || (() => {});
            (listeners[eventObj.type] || []).forEach((fn) => fn(eventObj));
        },
        focus() {
            el.focused = true;
        },
        scrollIntoView() {},
    };
    return el;
}

function matchesComplex(el, selector) {
    return selector.split(',').some((part) => {
        const s = part.trim();
        if (s === 'input[type="checkbox"]') {
            return el.tagName === 'INPUT' && el.type === 'checkbox';
        }
        if (s.startsWith('[') && s.endsWith(']')) {
            const inner = s.slice(1, -1);
            if (inner.includes('=')) {
                const [k, v] = inner.split('=');
                const cleanV = v.replace(/['"]/g, '');
                return el.getAttribute(k) === cleanV || (k.startsWith('data-') && el.dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] === cleanV);
            }
            return el.getAttribute(inner) !== null || (inner.startsWith('data-') && el.dataset[inner.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] !== undefined);
        }
        if (s.startsWith('.')) {
            return el.classList.contains(s.slice(1));
        }
        return el.tagName.toLowerCase() === s.toLowerCase();
    });
}

function createMockDocument(rootChildren = []) {
    const docListeners = {};
    const body = createMockElement('body');
    rootChildren.forEach((c) => body.appendChild(c));
    return {
        body,
        createElement(tag) {
            return createMockElement(tag);
        },
        querySelectorAll(sel) {
            return body.querySelectorAll(sel);
        },
        querySelector(sel) {
            return body.querySelector(sel);
        },
        addEventListener(evt, fn) {
            if (!docListeners[evt]) docListeners[evt] = [];
            docListeners[evt].push(fn);
        },
        dispatchEvent(evt) {
            (docListeners[evt.type] || []).forEach((fn) => fn(evt));
        },
    };
}

describe('StudentPicker Component', () => {
    test('single-select preserves pre-selected initial value, filters by name/username/email, and supports clear button', () => {
        const container = createMockElement('div');
        const select = createMockElement('select', { id: 'filterStudentSelect', value: '22' });
        select.setAttribute('data-student-picker', 'single');

        const optAll = createMockElement('option', { value: '', textContent: 'All Students' });
        const optAlice = createMockElement('option', {
            value: '11',
            textContent: 'Alice Johnson',
            dataset: { search: 'Alice Johnson alice_j alice@example.com' },
        });
        const optBob = createMockElement('option', {
            value: '22',
            textContent: 'Bob Smith',
            dataset: { search: 'Bob Smith bob_s bob@example.com' },
            selected: true,
        });
        select.appendChild(optAll);
        select.appendChild(optAlice);
        select.appendChild(optBob);
        container.appendChild(select);

        const doc = createMockDocument([container]);
        StudentPicker.enhanceStudentPickers(doc);

        const picker = container.querySelector('.student-picker');
        assert.notStrictEqual(picker, null);
        const trigger = picker.querySelector('.student-picker-trigger');
        const label = picker.querySelector('.student-picker-label');
        const clearBtn = picker.querySelector('.student-picker-clear');
        const searchInput = picker.querySelector('.student-picker-search');
        const panel = picker.querySelector('.student-picker-panel');
        const emptyNote = picker.querySelector('.student-picker-empty');

        // Pre-selected value renders immediately and clear button is visible
        assert.strictEqual(label.textContent, 'Bob Smith');
        assert.strictEqual(clearBtn.classList.contains('d-none'), false);
        assert.strictEqual(trigger.getAttribute('aria-expanded'), 'false');

        // Open panel and filter by email
        trigger.dispatchEvent({ type: 'click' });
        assert.strictEqual(panel.classList.contains('d-none'), false);
        assert.strictEqual(trigger.getAttribute('aria-expanded'), 'true');

        searchInput.value = 'alice@example';
        searchInput.dispatchEvent({ type: 'input' });

        const options = picker.querySelectorAll('.student-picker-option');
        const visibleTexts = options.filter((o) => !o.classList.contains('d-none')).map((o) => o.dataset.value);
        assert.deepStrictEqual(visibleTexts, ['11']);
        assert.strictEqual(emptyNote.classList.contains('d-none'), true);

        // Non-matching query displays empty state
        searchInput.value = 'zzzz-nonexistent';
        searchInput.dispatchEvent({ type: 'input' });
        assert.strictEqual(emptyNote.classList.contains('d-none'), false);

        // Clear button resets selection to '' and dispatches change
        let changeCount = 0;
        select.addEventListener('change', () => { changeCount += 1; });
        clearBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(select.value, '');
        assert.strictEqual(label.textContent, 'All Students');
        assert.strictEqual(clearBtn.classList.contains('d-none'), true);
        assert.strictEqual(changeCount, 1);
    });

    test('single-select keyboard navigation: ArrowDown, ArrowUp, Enter selects, and Escape closes & resets search state', () => {
        const container = createMockElement('div');
        const select = createMockElement('select', { id: 'manualTopupStudent', value: '' });
        select.setAttribute('data-student-picker', 'single');

        select.appendChild(createMockElement('option', { value: '', textContent: 'Select a student...', selected: true }));
        select.appendChild(createMockElement('option', {
            value: '101',
            textContent: 'Sara Lee (sara@example.com)',
            dataset: { search: 'Sara Lee sara_l sara@example.com' },
        }));
        select.appendChild(createMockElement('option', {
            value: '102',
            textContent: 'Tariq Noor (tariq@example.com)',
            dataset: { search: 'Tariq Noor tariq_n tariq@example.com' },
        }));
        container.appendChild(select);

        const doc = createMockDocument([container]);
        StudentPicker.enhanceStudentPickers(doc);

        const picker = container.querySelector('.student-picker');
        const trigger = picker.querySelector('.student-picker-trigger');
        const searchInput = picker.querySelector('.student-picker-search');
        const panel = picker.querySelector('.student-picker-panel');
        const label = picker.querySelector('.student-picker-label');

        // Open and type query that narrows list, then press Escape -> closes & resets search
        trigger.dispatchEvent({ type: 'click' });
        searchInput.value = 'tariq';
        searchInput.dispatchEvent({ type: 'input' });
        assert.strictEqual(picker.querySelectorAll('.student-picker-option').filter((o) => !o.classList.contains('d-none')).length, 1);

        searchInput.dispatchEvent({ type: 'keydown', key: 'Escape' });
        assert.strictEqual(panel.classList.contains('d-none'), true);
        assert.strictEqual(trigger.getAttribute('aria-expanded'), 'false');
        assert.strictEqual(searchInput.value, '');
        assert.strictEqual(picker.querySelectorAll('.student-picker-option').filter((o) => !o.classList.contains('d-none')).length, 3);
        assert.strictEqual(trigger.focused, true);

        // Re-open, navigate with ArrowDown -> ArrowDown -> ArrowUp -> Enter
        trigger.dispatchEvent({ type: 'click' });
        searchInput.dispatchEvent({ type: 'keydown', key: 'ArrowDown' }); // index 0 ('')
        searchInput.dispatchEvent({ type: 'keydown', key: 'ArrowDown' }); // index 1 ('101')
        searchInput.dispatchEvent({ type: 'keydown', key: 'ArrowDown' }); // index 2 ('102')
        searchInput.dispatchEvent({ type: 'keydown', key: 'ArrowUp' });   // index 1 ('101')

        let changeTriggered = false;
        select.addEventListener('change', () => { changeTriggered = true; });
        searchInput.dispatchEvent({ type: 'keydown', key: 'Enter' });

        assert.strictEqual(select.value, '101');
        assert.strictEqual(label.textContent, 'Sara Lee (sara@example.com)');
        assert.strictEqual(changeTriggered, true);
        assert.strictEqual(panel.classList.contains('d-none'), true);
    });

    test('multi-select checkbox mode filters by data-search, updates count, clears, and handles Escape', () => {
        const dropdown = createMockElement('div', { className: 'student-filter-dropdown' });
        dropdown.setAttribute('data-student-picker', 'multi');

        const btn = createMockElement('button', { className: 'student-filter-btn' });
        const countBadge = createMockElement('span', { className: 'student-picker-count d-none' });
        countBadge.setAttribute('data-student-picker-count', '');
        btn.appendChild(countBadge);

        const panel = createMockElement('div', { className: 'student-filter-panel' });
        panel.setAttribute('data-student-picker-panel', '');
        const search = createMockElement('input', { type: 'search', className: 'student-filter-search' });
        search.setAttribute('data-student-picker-search', '');
        const clearBtn = createMockElement('button', { className: 'student-picker-multi-clear d-none', textContent: 'Clear' });
        clearBtn.setAttribute('data-student-picker-clear', '');

        const list = createMockElement('div', { className: 'student-filter-list' });
        const opt1 = createMockElement('label', {
            className: 'student-filter-option',
            dataset: { search: 'Maya Lin maya_l maya@example.com' },
        });
        const cb1 = createMockElement('input', { type: 'checkbox', className: 'student-checkbox', value: '501' });
        opt1.appendChild(cb1);
        opt1.appendChild(createMockElement('span', { textContent: 'Maya Lin' }));

        const opt2 = createMockElement('label', {
            className: 'student-filter-option',
            dataset: { search: 'Liam Patel liam_p liam@example.com' },
        });
        const cb2 = createMockElement('input', { type: 'checkbox', className: 'student-checkbox', value: '502' });
        opt2.appendChild(cb2);
        opt2.appendChild(createMockElement('span', { textContent: 'Liam Patel' }));

        list.appendChild(opt1);
        list.appendChild(opt2);

        const emptyNote = createMockElement('div', { className: 'student-picker-empty d-none', textContent: 'No matching students.' });
        emptyNote.setAttribute('data-student-picker-empty', '');

        panel.appendChild(search);
        panel.appendChild(clearBtn);
        panel.appendChild(list);
        panel.appendChild(emptyNote);
        dropdown.appendChild(btn);
        dropdown.appendChild(panel);

        const doc = createMockDocument([dropdown]);
        StudentPicker.enhanceStudentPickers(doc);

        // Filter by email
        search.value = 'liam@example';
        search.dispatchEvent({ type: 'input' });
        assert.strictEqual(opt1.classList.contains('d-none'), true);
        assert.strictEqual(opt2.classList.contains('d-none'), false);
        assert.strictEqual(emptyNote.classList.contains('d-none'), true);

        // Empty state when nothing matches
        search.value = 'nomatch';
        search.dispatchEvent({ type: 'input' });
        assert.strictEqual(emptyNote.classList.contains('d-none'), false);

        // Escape clears search and restores all rows
        search.dispatchEvent({ type: 'keydown', key: 'Escape' });
        assert.strictEqual(search.value, '');
        assert.strictEqual(opt1.classList.contains('d-none'), false);
        assert.strictEqual(opt2.classList.contains('d-none'), false);
        assert.strictEqual(emptyNote.classList.contains('d-none'), true);

        // Checking boxes via keyboard ArrowDown + Enter updates count badge and clear button unchecks all
        search.dispatchEvent({ type: 'keydown', key: 'ArrowDown' });
        search.dispatchEvent({ type: 'keydown', key: 'ArrowDown' });
        search.dispatchEvent({ type: 'keydown', key: 'Enter' });
        assert.strictEqual(cb2.checked, true);
        assert.strictEqual(countBadge.textContent, '1');

        cb1.checked = true;
        cb1.dispatchEvent({ type: 'change' });
        assert.strictEqual(countBadge.textContent, '2');
        assert.strictEqual(countBadge.classList.contains('d-none'), false);
        assert.strictEqual(clearBtn.classList.contains('d-none'), false);

        clearBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(cb1.checked, false);
        assert.strictEqual(cb2.checked, false);
        assert.strictEqual(countBadge.classList.contains('d-none'), true);
        assert.strictEqual(clearBtn.classList.contains('d-none'), true);
    });
});
