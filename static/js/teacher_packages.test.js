const { test, describe } = require('node:test');
const assert = require('node:assert');

const TeacherPackages = require('./teacher_packages.js');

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
        type: attrs.type || '',
        checked: Boolean(attrs.checked),
        disabled: Boolean(attrs.disabled),
        id: attrs.id || '',
        name: attrs.name || '',
        title: attrs.title || '',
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
        },
        get textContent() {
            return el._textContent;
        },
        set textContent(val) {
            el._textContent = String(val);
        },
        setAttribute(k, v) {
            el.attributes[k] = String(v);
            if (k === 'id') el.id = String(v);
            if (k === 'title') el.title = String(v);
            if (k === 'disabled') el.disabled = true;
        },
        removeAttribute(k) {
            delete el.attributes[k];
            if (k === 'disabled') el.disabled = false;
        },
        getAttribute(k) {
            if (k === 'title' && el.title) return el.title;
            return el.attributes[k] !== undefined ? el.attributes[k] : null;
        },
        appendChild(child) {
            child.parentElement = el;
            el.children.push(child);
            return child;
        },
        closest(selector) {
            let cur = el;
            while (cur) {
                if (matchesSelector(cur, selector)) return cur;
                cur = cur.parentElement;
            }
            return null;
        },
        querySelector(selector) {
            return el.querySelectorAll(selector)[0] || null;
        },
        querySelectorAll(selector) {
            const results = [];
            function walk(node) {
                for (const child of node.children) {
                    if (matchesSelector(child, selector)) results.push(child);
                    walk(child);
                }
            }
            walk(el);
            return results;
        },
        addEventListener(type, fn) {
            if (!listeners[type]) listeners[type] = [];
            listeners[type].push(fn);
        },
        dispatchEvent(event) {
            if (!event.target) event.target = el;
            if (listeners[event.type]) {
                listeners[event.type].forEach((fn) => fn(event));
            }
        },
    };
    return el;
}

function matchesSelector(el, selector) {
    return selector.split(',').some((raw) => {
        const s = raw.trim();
        if (!s) return false;
        if (s.startsWith('#')) return el.id === s.slice(1);
        if (s.startsWith('.')) return el.classList.contains(s.slice(1));
        if (s === 'input, select, textarea') {
            return ['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName);
        }
        return el.tagName === s.toUpperCase();
    });
}

function createMockDocument() {
    const body = createMockElement('body');
    const docListeners = {};
    const doc = {
        body,
        cookie: 'csrftoken=testtoken',
        getElementById(id) {
            return body.querySelector(`#${id}`);
        },
        querySelector(selector) {
            return body.querySelector(selector);
        },
        querySelectorAll(selector) {
            return body.querySelectorAll(selector);
        },
        createElement(tag) {
            return createMockElement(tag);
        },
        addEventListener(type, fn) {
            if (!docListeners[type]) docListeners[type] = [];
            docListeners[type].push(fn);
        },
        dispatchEvent(event) {
            if (docListeners[event.type]) {
                docListeners[event.type].forEach((fn) => fn(event));
            }
        },
    };
    return doc;
}

describe('Teacher Packages JS Controller', () => {
    test('Save Tier button tracks dirty state per card and re-disables when reverted', () => {
        const doc = createMockDocument();

        const form1 = createMockElement('form', { className: 'standard-tier-form' });
        const title1 = createMockElement('input', { type: 'text', value: '5-Lesson Pack' });
        const discount1 = createMockElement('input', { type: 'number', value: '5.00' });
        const active1 = createMockElement('input', { type: 'checkbox', checked: true });
        const save1 = createMockElement('button', {
            type: 'submit',
            className: 'btn btn-sm btn-primary btn-save-standard-tier',
            disabled: true,
        });
        form1.appendChild(title1);
        form1.appendChild(discount1);
        form1.appendChild(active1);
        form1.appendChild(save1);

        const form2 = createMockElement('form', { className: 'standard-tier-form' });
        const title2 = createMockElement('input', { type: 'text', value: '10-Lesson Pack' });
        const save2 = createMockElement('button', {
            type: 'submit',
            className: 'btn btn-sm btn-primary btn-save-standard-tier',
            disabled: true,
        });
        form2.appendChild(title2);
        form2.appendChild(save2);

        doc.body.appendChild(form1);
        doc.body.appendChild(form2);

        TeacherPackages.initTeacherPackages(doc, {});

        assert.strictEqual(save1.disabled, true);
        assert.strictEqual(save2.disabled, true);

        // Edit discount in card 1 -> only save1 enables
        discount1.value = '10.00';
        discount1.dispatchEvent({ type: 'input', target: discount1 });
        assert.strictEqual(save1.disabled, false);
        assert.strictEqual(save2.disabled, true);

        // Revert discount -> save1 disables again
        discount1.value = '5.00';
        discount1.dispatchEvent({ type: 'input', target: discount1 });
        assert.strictEqual(save1.disabled, true);

        // Toggle checkbox -> save1 enables, then revert -> disables
        active1.checked = false;
        active1.dispatchEvent({ type: 'change', target: active1 });
        assert.strictEqual(save1.disabled, false);
        active1.checked = true;
        active1.dispatchEvent({ type: 'change', target: active1 });
        assert.strictEqual(save1.disabled, true);
    });

    test('Copy Offer Link copies /?buy_offer=<id>#rates, shows 2s Copied! ✓, skips disabled, and handles clipboard errors', async () => {
        const doc = createMockDocument();
        const copiedTexts = [];
        let shouldReject = false;
        const timers = [];

        const win = {
            location: { origin: 'https://englishwithmary.ir' },
            navigator: {
                clipboard: {
                    writeText(text) {
                        if (shouldReject) {
                            return Promise.reject(new Error('Clipboard blocked'));
                        }
                        copiedTexts.push(text);
                        return Promise.resolve();
                    },
                },
            },
            setTimeout(fn, ms) {
                timers.push({ fn, ms });
                return timers.length;
            },
            clearTimeout() {},
        };

        const activeBtn = createMockElement('button', {
            type: 'button',
            className: 'btn btn-sm btn-outline-secondary btn-copy-offer-link',
            textContent: 'Copy Offer Link',
            dataset: { copyOfferLink: '/?buy_offer=42#rates' },
        });
        const disabledBtn = createMockElement('button', {
            type: 'button',
            className: 'btn btn-sm btn-outline-secondary btn-copy-offer-link',
            textContent: 'Copy Offer Link',
            disabled: true,
            dataset: { copyOfferLink: '/?buy_offer=99#rates' },
        });
        doc.body.appendChild(activeBtn);
        doc.body.appendChild(disabledBtn);

        const controller = TeacherPackages.initTeacherPackages(doc, win);

        // Disabled button click does not copy
        doc.dispatchEvent({ type: 'click', target: disabledBtn });
        await Promise.resolve();
        assert.strictEqual(copiedTexts.length, 0);
        assert.strictEqual(disabledBtn.textContent, 'Copy Offer Link');

        // Active button click copies full URL and shows 2s Copied! ✓
        await controller.copyOfferLink(activeBtn);
        assert.deepStrictEqual(copiedTexts, ['https://englishwithmary.ir/?buy_offer=42#rates']);
        assert.strictEqual(activeBtn.textContent, 'Copied! ✓');
        assert.strictEqual(timers.length, 1);
        assert.strictEqual(timers[0].ms, 2000);

        // Timer restores original label
        timers[0].fn();
        assert.strictEqual(activeBtn.textContent, 'Copy Offer Link');

        // Clipboard failure is swallowed gracefully without throwing
        shouldReject = true;
        await assert.doesNotReject(() => controller.copyOfferLink(activeBtn));
        assert.strictEqual(activeBtn.textContent, 'Copy Offer Link');
    });

    test('Student Packages filter form auto-submits on student or status dropdown change', () => {
        const doc = createMockDocument();
        let submitCount = 0;

        const form = createMockElement('form', { id: 'studentPackagesFilterForm' });
        form.submit = function () {
            submitCount += 1;
        };
        const studentSelect = createMockElement('select', { id: 'filterStudentSelect', name: 'student' });
        const statusSelect = createMockElement('select', { id: 'filterStatusSelect', name: 'status' });
        form.appendChild(studentSelect);
        form.appendChild(statusSelect);
        doc.body.appendChild(form);

        TeacherPackages.initTeacherPackages(doc, {});

        studentSelect.value = '7';
        studentSelect.dispatchEvent({ type: 'change', target: studentSelect });
        assert.strictEqual(submitCount, 1);

        statusSelect.value = 'ACTIVE';
        statusSelect.dispatchEvent({ type: 'change', target: statusSelect });
        assert.strictEqual(submitCount, 2);
    });

    test('restores active Teacher Packages tab from URL query/hash and updates URL via replaceState', () => {
        const doc = createMockDocument();
        const shownTabs = [];
        const replacedUrls = [];

        const tabsList = createMockElement('ul', { id: 'teacherPackagesTabs' });
        const offersTab = createMockElement('button', {
            id: 'teacherOffersTab',
            dataset: { tabKey: 'offers' },
        });
        const studentsTab = createMockElement('button', {
            id: 'teacherStudentPackagesTab',
            dataset: { tabKey: 'students' },
        });
        tabsList.appendChild(offersTab);
        tabsList.appendChild(studentsTab);
        doc.body.appendChild(tabsList);

        const win = {
            location: {
                pathname: '/packages/teacher/',
                search: '?tab=students',
                hash: '',
            },
            history: {
                replaceState: (_state, _title, url) => {
                    replacedUrls.push(url);
                },
            },
            bootstrap: {
                Tab: {
                    getOrCreateInstance: (el) => ({
                        show: () => {
                            shownTabs.push(el.id);
                        },
                    }),
                },
            },
        };

        TeacherPackages.initTeacherPackages(doc, win);
        assert.deepStrictEqual(shownTabs, ['teacherStudentPackagesTab']);

        tabsList.dispatchEvent({ type: 'shown.bs.tab', target: offersTab });
        assert.strictEqual(replacedUrls[replacedUrls.length - 1], '/packages/teacher/');

        tabsList.dispatchEvent({ type: 'shown.bs.tab', target: studentsTab });
        assert.strictEqual(replacedUrls[replacedUrls.length - 1], '/packages/teacher/?tab=students');

        // Hash #students also restores students tab on fresh mount
        const doc2 = createMockDocument();
        const tabsList2 = createMockElement('ul', { id: 'teacherPackagesTabs' });
        const offersTab2 = createMockElement('button', {
            id: 'teacherOffersTab',
            dataset: { tabKey: 'offers' },
        });
        const studentsTab2 = createMockElement('button', {
            id: 'teacherStudentPackagesTab',
            dataset: { tabKey: 'students' },
        });
        tabsList2.appendChild(offersTab2);
        tabsList2.appendChild(studentsTab2);
        doc2.body.appendChild(tabsList2);

        shownTabs.length = 0;
        win.location = {
            pathname: '/packages/teacher/',
            search: '',
            hash: '#students',
        };
        TeacherPackages.initTeacherPackages(doc2, win);
        assert.deepStrictEqual(shownTabs, ['teacherStudentPackagesTab']);
    });
});
