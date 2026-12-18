const { test, describe, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert');

// Simple DOM Mock for Node environment
class MockClassList {
    constructor(element) {
        this.element = element;
        this.classes = new Set();
    }
    add(...names) {
        names.forEach(n => this.classes.add(n));
        this.element._className = Array.from(this.classes).join(' ');
    }
    remove(...names) {
        names.forEach(n => this.classes.delete(n));
        this.element._className = Array.from(this.classes).join(' ');
    }
    contains(name) {
        return this.classes.has(name);
    }
    toggle(name, force) {
        const shouldAdd = force !== undefined ? Boolean(force) : !this.classes.has(name);
        if (shouldAdd) {
            this.add(name);
        } else {
            this.remove(name);
        }
        return shouldAdd;
    }
}

class MockElement {
    constructor(tagName) {
        this.tagName = tagName.toUpperCase();
        this._className = '';
        this.classList = new MockClassList(this);
        this.dataset = {};
        this.style = {};
        this.attributes = {};
        this.children = [];
        this.parentElement = null;
        this._innerHTML = '';
        this._textContent = '';
        this.eventListeners = {};
        this.onclick = null;
    }

    get innerHTML() {
        return this._innerHTML;
    }
    set innerHTML(val) {
        this._innerHTML = val || '';
        if (!val) {
            this.children = [];
        }
    }

    get className() {
        return this._className;
    }
    set className(val) {
        this._className = val || '';
        this.classList.classes = new Set(this._className.split(/\s+/).filter(Boolean));
    }

    get textContent() {
        return this._textContent || this.innerHTML.replace(/<[^>]*>/g, '').trim();
    }
    set textContent(val) {
        this._textContent = val;
        this.innerHTML = val;
    }

    setAttribute(k, v) {
        this.attributes[k] = v;
    }
    getAttribute(k) {
        return this.attributes[k] || null;
    }
    hasAttribute(k) {
        return Object.prototype.hasOwnProperty.call(this.attributes, k);
    }

    get parentNode() {
        return this.parentElement;
    }

    appendChild(child) {
        child.parentElement = this;
        this.children.push(child);
        return child;
    }

    insertBefore(newNode, referenceNode) {
        if (!referenceNode) {
            return this.appendChild(newNode);
        }
        const index = this.children.indexOf(referenceNode);
        if (index === -1) {
            return this.appendChild(newNode);
        }
        newNode.parentElement = this;
        this.children.splice(index, 0, newNode);
        return newNode;
    }

    replaceWith(newElement) {
        if (!this.parentElement) return;
        const index = this.parentElement.children.indexOf(this);
        if (index !== -1) {
            newElement.parentElement = this.parentElement;
            this.parentElement.children.splice(index, 1, newElement);
        }
        this.parentElement = null;
    }

    remove() {
        if (this.parentElement) {
            const index = this.parentElement.children.indexOf(this);
            if (index !== -1) {
                this.parentElement.children.splice(index, 1);
            }
            this.parentElement = null;
        }
    }

    insertAdjacentElement(position, element) {
        if (!this.parentElement && (position === 'beforebegin' || position === 'afterend')) return;
        if (position === 'afterend') {
            const idx = this.parentElement.children.indexOf(this);
            element.parentElement = this.parentElement;
            this.parentElement.children.splice(idx + 1, 0, element);
        } else if (position === 'beforebegin') {
            this.parentElement.insertBefore(element, this);
        } else if (position === 'beforeend') {
            this.appendChild(element);
        }
    }

    closest(selector) {
        let cur = this;
        const selectors = selector.split(',').map(s => s.trim());
        while (cur) {
            for (const sel of selectors) {
                if (sel.startsWith('#') && cur.id === sel.slice(1)) return cur;
                if (sel.startsWith('.') && cur.classList && cur.classList.contains(sel.slice(1))) return cur;
                if (cur.tagName === sel.toUpperCase()) return cur;
            }
            cur = cur.parentElement;
        }
        return null;
    }

    querySelector(selector) {
        return this.querySelectorAll(selector)[0] || null;
    }

    querySelectorAll(selector) {
        const results = [];
        const selectors = selector.split(',').map(s => s.trim());

        function match(el) {
            for (const sel of selectors) {
                if (sel.startsWith('#')) {
                    if (el.id === sel.slice(1)) return true;
                } else if (sel.endsWith(':checked') && sel.startsWith('.')) {
                    const cls = sel.slice(1, -':checked'.length);
                    if (el.classList.contains(cls) && Boolean(el.checked)) return true;
                } else if (sel.startsWith('.')) {
                    const cls = sel.slice(1);
                    if (el.classList.contains(cls)) return true;
                } else if (sel === 'input[type="radio"]') {
                    if (el.tagName === 'INPUT' && el.type === 'radio') return true;
                } else if (sel.startsWith('a.') || sel.startsWith('span.')) {
                    const [tag, cls] = sel.split('.');
                    if (el.tagName === tag.toUpperCase() && el.classList.contains(cls)) return true;
                } else if (sel.toUpperCase() === el.tagName) {
                    return true;
                }
            }
            return false;
        }

        function walk(node) {
            for (const child of node.children) {
                if (match(child)) results.push(child);
                walk(child);
            }
        }
        walk(this);
        return results;
    }

    matches(selector) {
        return selector.split(',').some((raw) => {
            const sel = raw.trim();
            if (sel.startsWith('#')) return this.id === sel.slice(1);
            if (sel.startsWith('.')) return this.classList.contains(sel.slice(1));
            return this.tagName === sel.toUpperCase();
        });
    }

    addEventListener(event, handler) {
        if (!this.eventListeners[event]) this.eventListeners[event] = [];
        this.eventListeners[event].push(handler);
    }

    dispatchEvent(event) {
        if (this.onclick) this.onclick(event);
        if (this.eventListeners[event.type]) {
            this.eventListeners[event.type].forEach(h => h(event));
        }
    }
}

class MockDocument extends MockElement {
    constructor() {
        super('#document');
    }

    createElement(tag) {
        return new MockElement(tag);
    }

    getElementById(id) {
        return this.querySelector(`#${id}`);
    }

    querySelectorAll(selector) {
        // Handle attribute selectors like .lesson-card[data-start-at]
        if (selector === '.lesson-card' || selector.startsWith('.lesson-card[')) {
            const cards = [];
            function walk(node) {
                for (const child of node.children) {
                    if (child.classList.contains('lesson-card')) {
                        if (selector.includes('[data-start-at]')) {
                            if (child.dataset.startAt && child.dataset.endAt) {
                                cards.push(child);
                            }
                        } else {
                            cards.push(child);
                        }
                    }
                    walk(child);
                }
            }
            walk(this);
            return cards;
        }
        return super.querySelectorAll(selector);
    }
}

// Global setup
global.document = new MockDocument();
global.window = {
    location: { pathname: '/teacher/' }
};
global.setInterval = (fn, ms) => {
    return 123;
};
global.clearInterval = (id) => {};

// Import main.js
const {
    initLessonJoinWindowWatcher,
    updateLessonJoinWindows,
    scrollToTargetLessonCard,
    initPasswordToggles,
    initSignupTimezoneDetection,
    initSettingsToasts,
} = require('./main.js');

describe('Lesson Join Window Watcher', () => {
    let card, cardBody, teacherEl, badgeEl;
    const startAt = new Date('2026-10-06T14:00:00Z');
    const endAt = new Date('2026-10-06T14:50:00Z');

    beforeEach(() => {
        global.document = new MockDocument();
        card = global.document.createElement('div');
        card.classList.add('lesson-card');
        card.dataset.startAt = startAt.toISOString();
        card.dataset.endAt = endAt.toISOString();
        card.dataset.status = 'confirmed';
        card.dataset.isTeacher = 'true';
        card.dataset.meetingLink = 'https://meet.google.com/test-room';
        card.dataset.settingsUrl = '/teacher/settings/booking/?next=/teacher/';
        card.dataset.lessonType = 'Regular Lesson';

        cardBody = global.document.createElement('div');
        cardBody.classList.add('lesson-card-body');

        teacherEl = global.document.createElement('span');
        teacherEl.classList.add('lesson-card-teacher');
        teacherEl.textContent = 'Alice Student';
        cardBody.appendChild(teacherEl);

        badgeEl = global.document.createElement('span');
        badgeEl.classList.add('badge-lesson-type');
        badgeEl.textContent = 'Regular Lesson';
        cardBody.appendChild(badgeEl);

        card.appendChild(cardBody);
        global.document.appendChild(card);
    });

    test('outside join window (15m before start): card has no join button or joinable styling', () => {
        const now = new Date('2026-10-06T13:45:00Z'); // 15m before
        updateLessonJoinWindows(now);

        assert.strictEqual(card.classList.contains('lesson-card-joinable'), false);
        const joinBtn = cardBody.querySelector('.btn-join-lesson');
        assert.strictEqual(joinBtn, null);
        assert.strictEqual(cardBody.querySelector('.badge-live'), null);
    });

    test('enters join window (10m before start): dynamically renders Join Lesson button and joinable class', () => {
        const now = new Date('2026-10-06T13:50:00Z'); // 10m before
        updateLessonJoinWindows(now);

        assert.strictEqual(card.classList.contains('lesson-card-joinable'), true);
        const joinBtn = cardBody.querySelector('.btn-join-lesson');
        assert.notStrictEqual(joinBtn, null);
        assert.strictEqual(joinBtn.getAttribute('href') || joinBtn.href, 'https://meet.google.com/test-room');
        assert.strictEqual(joinBtn.target, '_blank');
        assert.strictEqual(joinBtn.rel, 'noopener noreferrer');
        assert.strictEqual(cardBody.querySelector('.badge-live'), null);
    });

    test('teacher without meeting link: renders Set Meeting Link button when entering join window', () => {
        card.dataset.meetingLink = '';
        const now = new Date('2026-10-06T13:52:00Z'); // 8m before
        updateLessonJoinWindows(now);

        assert.strictEqual(card.classList.contains('lesson-card-joinable'), true);
        const setLinkBtn = cardBody.querySelector('.btn-set-meeting-link');
        assert.notStrictEqual(setLinkBtn, null);
        assert.ok(setLinkBtn.textContent.includes('Set Meeting Link'));
        assert.strictEqual(setLinkBtn.getAttribute('href') || setLinkBtn.href, '/teacher/settings/booking/?next=/teacher/');
        assert.strictEqual(cardBody.querySelector('.btn-join-lesson'), null);
    });

    test('student without meeting link: keeps card clean without broken buttons', () => {
        card.dataset.isTeacher = 'false';
        card.dataset.meetingLink = '';
        const now = new Date('2026-10-06T13:55:00Z'); // 5m before
        updateLessonJoinWindows(now);

        assert.strictEqual(card.classList.contains('lesson-card-joinable'), true);
        assert.strictEqual(cardBody.querySelector('.btn-join-lesson'), null);
        assert.strictEqual(cardBody.querySelector('.btn-set-meeting-link'), null);
    });

    test('start_at arrives: dynamically transitions badge to Live Now indicator', () => {
        const now = new Date('2026-10-06T14:00:00Z'); // exactly at start
        updateLessonJoinWindows(now);

        const liveBadge = cardBody.querySelector('.badge-live');
        assert.notStrictEqual(liveBadge, null);
        assert.ok(liveBadge.innerHTML.includes('badge-live-dot'));
        assert.ok(liveBadge.textContent.includes('Live Now'));
        assert.strictEqual(cardBody.querySelector('.badge-lesson-type'), null);
        assert.notStrictEqual(cardBody.querySelector('.btn-join-lesson'), null);
    });

    test('mid lesson: badge remains Live Now and join button remains', () => {
        const now = new Date('2026-10-06T14:25:00Z'); // 25m in
        updateLessonJoinWindows(now);

        assert.notStrictEqual(cardBody.querySelector('.badge-live'), null);
        assert.notStrictEqual(cardBody.querySelector('.btn-join-lesson'), null);
    });

    test('end_at passes (within 10m grace period): teacher transitions to Needs Action but retains Join button', () => {
        const now = new Date('2026-10-06T14:55:00Z'); // 5m after end_at
        updateLessonJoinWindows(now);

        assert.strictEqual(cardBody.querySelector('.badge-live'), null);
        const needsActionBadge = cardBody.querySelector('.badge-needs-action');
        assert.notStrictEqual(needsActionBadge, null);
        assert.ok(needsActionBadge.textContent.includes('Needs Action'));
        assert.strictEqual(card.classList.contains('lesson-card-needs-action'), true);
        assert.notStrictEqual(cardBody.querySelector('.btn-join-lesson'), null);
    });

    test('end_at + 10m passes: removes join button and cleans up joinable styling', () => {
        const now = new Date('2026-10-06T15:00:01Z'); // 10m 1s after end_at
        updateLessonJoinWindows(now);

        assert.strictEqual(cardBody.querySelector('.btn-join-lesson'), null);
        assert.strictEqual(cardBody.querySelector('.btn-set-meeting-link'), null);
        assert.strictEqual(card.classList.contains('lesson-card-joinable'), false);
        assert.strictEqual(card.classList.contains('lesson-card-needs-action'), true);
    });

    test('dynamically inserted Join Lesson button stops event propagation on click', () => {
        const now = new Date('2026-10-06T13:55:00Z');
        updateLessonJoinWindows(now);

        const joinBtn = cardBody.querySelector('.btn-join-lesson');
        assert.notStrictEqual(joinBtn, null);

        let propagationStopped = false;
        const fakeEvent = {
            type: 'click',
            stopPropagation: () => {
                propagationStopped = true;
            }
        };
        joinBtn.dispatchEvent(fakeEvent);
        assert.strictEqual(propagationStopped, true);
    });

    test('non-confirmed booking: never marked joinable', () => {
        card.dataset.status = 'cancelled';
        const now = new Date('2026-10-06T14:05:00Z');
        updateLessonJoinWindows(now);

        assert.strictEqual(card.classList.contains('lesson-card-joinable'), false);
        assert.strictEqual(cardBody.querySelector('.btn-join-lesson'), null);
        assert.strictEqual(cardBody.querySelector('.badge-live'), null);
    });

    test('watcher initialization does not leak or error when no cards exist', () => {
        global.document = new MockDocument();
        assert.doesNotThrow(() => {
            const interval = initLessonJoinWindowWatcher();
            assert.strictEqual(interval, null);
        });
    });
});

describe('Target Lesson Card Scrolling', () => {
    let originalWindow;
    let originalDocument;

    beforeEach(() => {
        originalWindow = global.window;
        originalDocument = global.document;
    });

    afterEach(() => {
        global.window = originalWindow;
        global.document = originalDocument;
    });

    test('scrollToTargetLessonCard scrolls target card into view when hash matches #booking-id', () => {
        const targetElement = new MockElement('div');
        let scrolled = false;
        let scrollOptions = null;
        targetElement.scrollIntoView = (options) => {
            scrolled = true;
            scrollOptions = options;
        };

        const doc = new MockDocument();
        doc.querySelector = (selector) => {
            if (selector === '#booking-42') return targetElement;
            return null;
        };

        global.document = doc;
        global.window = {
            location: { hash: '#booking-42' }
        };

        const result = scrollToTargetLessonCard();
        assert.strictEqual(result, true);
        assert.strictEqual(scrolled, true);
        assert.strictEqual(scrollOptions.behavior, 'smooth');
        assert.strictEqual(scrollOptions.inline, 'center');
    });

    test('scrollToTargetLessonCard safely returns false when no hash or non-booking hash', () => {
        global.document = new MockDocument();
        global.window = {
            location: { hash: '#other-section' }
        };

        assert.strictEqual(scrollToTargetLessonCard(), false);

        global.window.location.hash = '';
        assert.strictEqual(scrollToTargetLessonCard(), false);
    });
});

describe('Auth Password Toggles', () => {
    let originalDocument;

    beforeEach(() => {
        originalDocument = global.document;
    });

    afterEach(() => {
        global.document = originalDocument;
    });

    test('initPasswordToggles wraps password input and toggles visibility and ARIA attributes', () => {
        const doc = new MockDocument();
        const formGroup = doc.createElement('div');
        const input = doc.createElement('input');
        input.type = 'password';
        input.classList.add('form-control');
        formGroup.appendChild(input);
        doc.appendChild(formGroup);

        doc.querySelectorAll = (selector) => {
            if (selector === 'input[type="password"]') {
                return [input];
            }
            return MockDocument.prototype.querySelectorAll.call(doc, selector);
        };

        global.document = doc;
        initPasswordToggles();

        const wrapper = formGroup.querySelector('.password-toggle-wrapper');
        assert.ok(wrapper, 'Expected password input to be wrapped in .password-toggle-wrapper');
        assert.strictEqual(input.classList.contains('has-password-toggle'), true);

        const btn = wrapper.querySelector('button');
        assert.ok(btn, 'Expected toggle button inside wrapper');
        assert.strictEqual(btn.type, 'button');
        assert.strictEqual(btn.getAttribute('aria-pressed'), 'false');
        assert.strictEqual(btn.getAttribute('aria-label'), 'Show password');

        // First click: reveal password
        btn.dispatchEvent({ type: 'click' });
        assert.strictEqual(input.type, 'text');
        assert.strictEqual(btn.getAttribute('aria-pressed'), 'true');
        assert.strictEqual(btn.getAttribute('aria-label'), 'Hide password');

        // Second click: hide password again
        btn.dispatchEvent({ type: 'click' });
        assert.strictEqual(input.type, 'password');
        assert.strictEqual(btn.getAttribute('aria-pressed'), 'false');
        assert.strictEqual(btn.getAttribute('aria-label'), 'Show password');
    });
});

describe('Signup Timezone Detection', () => {
    let originalDocument;
    let originalIntl;

    beforeEach(() => {
        originalDocument = global.document;
        originalIntl = global.Intl;
        global.Intl = {
            DateTimeFormat: () => ({
                resolvedOptions: () => ({ timeZone: 'Europe/London' }),
            }),
        };
    });

    afterEach(() => {
        global.document = originalDocument;
        global.Intl = originalIntl;
    });

    function createSelectWithOptions(optionsConfig) {
        const select = new MockElement('select');
        select.options = optionsConfig.map(({ value, selected }) => {
            const opt = new MockElement('option');
            opt.value = value;
            opt.defaultSelected = Boolean(selected);
            if (selected) {
                opt.setAttribute('selected', '');
            }
            return opt;
        });
        const preselected = select.options.find(o => o.defaultSelected);
        select.value = preselected ? preselected.value : (select.options[0]?.value || '');
        return select;
    }

    test('auto-selects detected browser timezone when no option is pre-selected', () => {
        const select = createSelectWithOptions([
            { value: 'Africa/Abidjan', selected: false },
            { value: 'Europe/London', selected: false },
            { value: 'Asia/Tokyo', selected: false },
        ]);

        const doc = new MockDocument();
        doc.querySelector = (selector) => {
            if (selector === '#signupForm select[name="timezone"]') return select;
            return null;
        };
        global.document = doc;

        initSignupTimezoneDetection();
        assert.strictEqual(select.value, 'Europe/London');
    });

    test('does not overwrite explicitly pre-selected timezone (e.g. failed POST re-render)', () => {
        const select = createSelectWithOptions([
            { value: 'Africa/Abidjan', selected: false },
            { value: 'Europe/London', selected: false },
            { value: 'Asia/Tokyo', selected: true },
        ]);

        const doc = new MockDocument();
        doc.querySelector = (selector) => {
            if (selector === '#signupForm select[name="timezone"]') return select;
            return null;
        };
        global.document = doc;

        initSignupTimezoneDetection();
        assert.strictEqual(select.value, 'Asia/Tokyo');
    });

    test('maps legacy browser timezone aliases from injected JSON data and falls back safely to UTC', () => {
        const { normalizeBrowserTimezone } = require('./main.js');
        const options = ['Africa/Abidjan', 'Asia/Ho_Chi_Minh', 'Asia/Kolkata', 'Asia/Taipei', 'Asia/Tokyo', 'Europe/Kyiv', 'UTC'];

        const doc = new MockDocument();
        const aliasScript = new MockElement('script');
        aliasScript.id = 'timezone-aliases-data';
        aliasScript.textContent = JSON.stringify({
            'Asia/Saigon': 'Asia/Ho_Chi_Minh',
            'Asia/Calcutta': 'Asia/Kolkata',
            'Europe/Kiev': 'Europe/Kyiv',
            'Japan': 'Asia/Tokyo',
            'ROC': 'Asia/Taipei',
        });
        doc.appendChild(aliasScript);
        global.document = doc;

        assert.strictEqual(normalizeBrowserTimezone('Asia/Saigon', options), 'Asia/Ho_Chi_Minh');
        assert.strictEqual(normalizeBrowserTimezone('Asia/Calcutta', options), 'Asia/Kolkata');
        assert.strictEqual(normalizeBrowserTimezone('Europe/Kiev', options), 'Europe/Kyiv');
        assert.strictEqual(normalizeBrowserTimezone('Japan', options), 'Asia/Tokyo');
        assert.strictEqual(normalizeBrowserTimezone('ROC', options), 'Asia/Taipei');
        assert.strictEqual(normalizeBrowserTimezone('Mars/Olympus', options), 'UTC');
    });

    test('renders interactive timezone pill, filters searchable picker with spaces/underscores, and updates select value', () => {
        const select = createSelectWithOptions([
            { value: 'Africa/Abidjan', selected: false },
            { value: 'America/New_York', selected: false },
            { value: 'Asia/Ho_Chi_Minh', selected: false },
            { value: 'Europe/London', selected: false },
            { value: 'UTC', selected: false },
        ]);

        const fieldWrap = new MockElement('div');
        fieldWrap.className = 'mb-3 tz-timezone-field';

        const pillRow = new MockElement('div');
        pillRow.className = 'tz-pill-row';
        pillRow.hidden = true;

        const pillPrefix = new MockElement('span');
        pillPrefix.className = 'tz-pill-prefix';
        pillPrefix.textContent = 'Detected:';

        const pillLabel = new MockElement('strong');
        pillLabel.className = 'tz-pill-label';
        pillLabel.textContent = 'UTC';

        const changeBtn = new MockElement('button');
        changeBtn.className = 'tz-pill-change-btn';
        changeBtn.setAttribute('aria-expanded', 'false');

        const nativeWrap = new MockElement('div');
        nativeWrap.className = 'tz-native-wrap';
        nativeWrap.appendChild(select);

        const panel = new MockElement('div');
        panel.className = 'tz-picker-panel';
        panel.hidden = true;

        const searchInput = new MockElement('input');
        searchInput.className = 'tz-picker-search';
        searchInput.value = '';
        searchInput.focus = () => {};

        const listEl = new MockElement('div');
        listEl.className = 'tz-picker-list';

        pillRow.appendChild(pillPrefix);
        pillRow.appendChild(pillLabel);
        pillRow.appendChild(changeBtn);
        panel.appendChild(searchInput);
        panel.appendChild(listEl);
        fieldWrap.appendChild(pillRow);
        fieldWrap.appendChild(nativeWrap);
        fieldWrap.appendChild(panel);

        const origDateTimeFormat = Intl.DateTimeFormat;
        Intl.DateTimeFormat = () => ({
            resolvedOptions: () => ({ timeZone: 'Asia/Saigon' }),
        });

        try {
            const doc = new MockDocument();
            const aliasScript = new MockElement('script');
            aliasScript.id = 'timezone-aliases-data';
            aliasScript.textContent = JSON.stringify({ 'Asia/Saigon': 'Asia/Ho_Chi_Minh' });
            doc.appendChild(aliasScript);
            doc.appendChild(fieldWrap);
            doc.querySelector = (selector) => {
                if (selector === '#signupForm select[name="timezone"]') return select;
                if (selector === '#timezone-aliases-data') return aliasScript;
                return fieldWrap.querySelector(selector);
            };
            global.document = doc;

            initSignupTimezoneDetection();

            assert.strictEqual(select.value, 'Asia/Ho_Chi_Minh');
            assert.strictEqual(pillRow.hidden, false);
            assert.strictEqual(nativeWrap.hidden, true);
            assert.strictEqual(pillLabel.textContent, 'Asia/Ho_Chi_Minh');

            // Click Change to open searchable picker
            changeBtn.dispatchEvent({ type: 'click', stopPropagation() {} });
            assert.strictEqual(panel.hidden, false);
            assert.strictEqual(changeBtn.getAttribute('aria-expanded'), 'true');
            assert.ok(listEl.children.length >= 5);

            // Search with space ("new york") -> matches "America/New_York"
            searchInput.value = 'new york';
            searchInput.dispatchEvent({ type: 'input' });
            const matchedButtons = listEl.children.filter((el) => el.dataset.timezoneValue);
            assert.strictEqual(matchedButtons.length, 1);
            assert.strictEqual(matchedButtons[0].dataset.timezoneValue, 'America/New_York');

            // Click matched option -> selects timezone, updates pill, closes panel
            matchedButtons[0].dispatchEvent({ type: 'click', stopPropagation() {} });
            assert.strictEqual(select.value, 'America/New_York');
            assert.strictEqual(pillLabel.textContent, 'America/New_York');
            assert.strictEqual(panel.hidden, true);
            assert.strictEqual(changeBtn.getAttribute('aria-expanded'), 'false');
        } finally {
            Intl.DateTimeFormat = origDateTimeFormat;
        }
    });
});

describe('YouTube Facade', () => {
    test('clicking facade button replaces facade with autoplay=1 iframe', () => {
        const { initYouTubeFacades } = require('./main.js');
        const wrapper = new MockElement('div');
        wrapper.className = 'video-wrapper';

        const btn = new MockElement('button');
        btn.className = 'video-facade-btn';
        btn.dataset.youtubeId = 'dQw4w9WgXcQ';
        btn.setAttribute('aria-label', 'Play intro video');
        wrapper.appendChild(btn);

        const doc = new MockDocument();
        doc.querySelectorAll = (selector) => {
            if (selector === '.video-facade-btn[data-youtube-id]') return [btn];
            return [];
        };
        global.document = doc;

        initYouTubeFacades();
        btn.dispatchEvent({ type: 'click' });

        const iframe = wrapper.children.find(c => c.tagName === 'IFRAME');
        assert.ok(iframe, 'Expected an iframe to be injected into .video-wrapper');
        assert.strictEqual(
            iframe.getAttribute('src'),
            'https://www.youtube.com/embed/dQw4w9WgXcQ?autoplay=1&rel=0'
        );
        assert.ok(iframe.hasAttribute('allowfullscreen'));
    });

    test('clicking facade button inside video-wrapper-portrait preserves portrait wrapper class', () => {
        const { initYouTubeFacades } = require('./main.js');
        const wrapper = new MockElement('div');
        wrapper.className = 'video-wrapper video-wrapper-portrait';

        const btn = new MockElement('button');
        btn.className = 'video-facade-btn';
        btn.dataset.youtubeId = 'abc123shorts';
        btn.setAttribute('aria-label', 'Play intro video');
        wrapper.appendChild(btn);

        const doc = new MockDocument();
        doc.querySelectorAll = (selector) => {
            if (selector === '.video-facade-btn[data-youtube-id]') return [btn];
            return [];
        };
        global.document = doc;

        initYouTubeFacades();
        btn.dispatchEvent({ type: 'click' });

        const iframe = wrapper.children.find(c => c.tagName === 'IFRAME');
        assert.ok(iframe, 'Expected an iframe to be injected into portrait .video-wrapper');
        assert.ok(
            wrapper.className.includes('video-wrapper-portrait'),
            'Portrait wrapper class must remain intact after replacing button with iframe'
        );
        assert.strictEqual(
            iframe.getAttribute('src'),
            'https://www.youtube.com/embed/abc123shorts?autoplay=1&rel=0'
        );
    });
});

describe('Booking Week Sync & Mobile Day Strip', () => {
    let originalDocument;
    let originalWindow;
    let originalFetch;

    beforeEach(() => {
        originalDocument = global.document;
        originalWindow = global.window;
        originalFetch = global.fetch;
    });

    afterEach(() => {
        global.document = originalDocument;
        global.window = originalWindow;
        global.fetch = originalFetch;
    });

    test('syncBookingUrlState persists week_start and lesson_option and drops legacy week param', () => {
        const { syncBookingUrlState } = require('./main.js');
        const replaceCalls = [];
        global.window = {
            location: {
                pathname: '/dashboard/student/booking/',
                search: '?week=2026-12-01&foo=bar',
                hash: '',
            },
            history: {
                replaceState: (_state, _title, url) => replaceCalls.push(url),
            },
        };

        syncBookingUrlState('2026-12-15', 'regular_50');
        assert.strictEqual(replaceCalls.length, 1);
        const parsed = new URL(replaceCalls[0], 'https://example.test');
        assert.strictEqual(parsed.searchParams.get('week_start'), '2026-12-15');
        assert.strictEqual(parsed.searchParams.get('lesson_option'), 'regular_50');
        assert.strictEqual(parsed.searchParams.get('week'), null);
        assert.strictEqual(parsed.searchParams.get('foo'), 'bar');
    });

    test('initWeekNav updates This week pill and URL state on Next and Reset clicks', async () => {
        const { initWeekNav } = require('./main.js');
        const replaceCalls = [];

        const dayPicker = new MockElement('div');
        dayPicker.id = 'dayPicker';
        dayPicker.dataset.weekAjaxUrl = '/dashboard/student/booking/week/';
        dayPicker.dataset.currentWeekStart = '2026-12-08';
        dayPicker.dataset.currentDuration = '50';
        dayPicker.dataset.selectedLessonOption = 'regular_50';

        const prevBtn = new MockElement('button');
        prevBtn.id = 'weekPrevBtn';
        prevBtn.dataset.weekStart = '2026-12-01';
        prevBtn.disabled = true;

        const nextBtn = new MockElement('button');
        nextBtn.id = 'weekNextBtn';
        nextBtn.dataset.weekStart = '2026-12-15';

        const resetBtn = new MockElement('button');
        resetBtn.id = 'weekResetBtn';
        resetBtn.dataset.weekStart = '2026-12-08';
        resetBtn.classList.add('d-none');

        const label = new MockElement('span');
        label.id = 'weekRangeLabel';

        const byId = {
            dayPicker,
            weekPrevBtn: prevBtn,
            weekNextBtn: nextBtn,
            weekResetBtn: resetBtn,
            weekRangeLabel: label,
        };

        const doc = new MockDocument();
        doc.getElementById = (id) => byId[id] || null;
        doc.querySelectorAll = () => [];
        global.document = doc;
        global.window = {
            location: {
                pathname: '/dashboard/student/booking/',
                search: '',
                hash: '',
            },
            history: {
                replaceState: (_s, _t, url) => replaceCalls.push(url),
            },
        };

        global.fetch = async (url) => {
            if (url.includes('week_start=2026-12-15')) {
                return {
                    ok: true,
                    json: async () => ({
                        html: '<div class="day-column" data-day-index="0"></div>',
                        week_label: 'Dec 15 – Dec 21, 2026',
                        prev_week_start: '2026-12-08',
                        next_week_start: '2026-12-22',
                        can_go_prev: true,
                        is_future_week: true,
                        duration_minutes: 50,
                    }),
                };
            }
            return {
                ok: true,
                json: async () => ({
                    html: '<div class="day-column" data-day-index="0"></div>',
                    week_label: 'Dec 08 – Dec 14, 2026',
                    prev_week_start: '2026-12-01',
                    next_week_start: '2026-12-15',
                    can_go_prev: false,
                    is_future_week: false,
                    duration_minutes: 50,
                }),
            };
        };

        initWeekNav();

        nextBtn.dispatchEvent({ type: 'click' });
        await new Promise((r) => setTimeout(r, 10));
        assert.strictEqual(label.textContent, 'Dec 15 – Dec 21, 2026');
        assert.strictEqual(resetBtn.classList.contains('d-none'), false);
        assert.strictEqual(dayPicker.dataset.currentWeekStart, '2026-12-15');
        assert.ok(replaceCalls.at(-1).includes('week_start=2026-12-15'));

        resetBtn.dispatchEvent({ type: 'click' });
        await new Promise((r) => setTimeout(r, 10));
        assert.strictEqual(label.textContent, 'Dec 08 – Dec 14, 2026');
        assert.strictEqual(resetBtn.classList.contains('d-none'), true);
        assert.strictEqual(dayPicker.dataset.currentWeekStart, '2026-12-08');
        assert.ok(replaceCalls.at(-1).includes('week_start=2026-12-08'));
    });

    test('syncMobileDayStrip selects first open day or falls back to day 0 with empty state', () => {
        const { syncMobileDayStrip } = require('./main.js');

        function buildStrip(hasSlotsAt2) {
            const dayPicker = new MockElement('div');
            dayPicker.id = 'dayPicker';
            const emptyState = new MockElement('div');
            emptyState.id = 'mobileEmptyWeekState';
            emptyState.classList.add('d-none');

            const pills = [];
            const cols = [];
            for (let i = 0; i < 7; i++) {
                const pill = new MockElement('button');
                pill.classList.add('mobile-day-pill');
                pill.dataset.dayIndex = String(i);
                pill.dataset.hasSlots = (hasSlotsAt2 && i === 2) ? 'true' : 'false';
                pills.push(pill);

                const col = new MockElement('div');
                col.classList.add('day-column');
                col.dataset.dayIndex = String(i);
                cols.push(col);
            }

            dayPicker.querySelectorAll = (sel) => {
                if (sel === '.mobile-day-pill') return pills;
                if (sel === '.day-column') return cols;
                return [];
            };
            dayPicker.querySelector = (sel) => {
                if (sel === '#mobileEmptyWeekState') return emptyState;
                return null;
            };
            return { dayPicker, emptyState, pills, cols };
        }

        // Case 1: slots exist on day index 2
        const withSlots = buildStrip(true);
        syncMobileDayStrip(withSlots.dayPicker);
        assert.strictEqual(withSlots.pills[2].classList.contains('mobile-day-active'), true);
        assert.strictEqual(withSlots.pills[2].getAttribute('aria-selected'), 'true');
        assert.strictEqual(withSlots.cols[2].classList.contains('mobile-day-active'), true);
        assert.strictEqual(withSlots.emptyState.classList.contains('d-none'), true);

        // Clicking day 4 switches active day
        withSlots.pills[4].dispatchEvent({ type: 'click' });
        assert.strictEqual(withSlots.pills[4].classList.contains('mobile-day-active'), true);
        assert.strictEqual(withSlots.pills[2].classList.contains('mobile-day-active'), false);
        assert.strictEqual(withSlots.cols[4].classList.contains('mobile-day-active'), true);

        // Case 2: zero slots in week
        const noSlots = buildStrip(false);
        syncMobileDayStrip(noSlots.dayPicker);
        assert.strictEqual(noSlots.pills[0].classList.contains('mobile-day-active'), true);
        assert.strictEqual(noSlots.cols[0].classList.contains('mobile-day-active'), true);
        assert.strictEqual(noSlots.emptyState.classList.contains('d-none'), false);
    });
});

describe('Student Settings Toasts & Password Toggles', () => {
    test('initSettingsToasts renders toast inside #notificationToastContainer and shows it', () => {
        const toastItem = new MockElement('span');
        toastItem.dataset.toastMessage = 'Profile updated.';
        toastItem.dataset.toastLevel = 'success';

        const source = new MockElement('div');
        source.id = 'settingsToastMessages';
        source.querySelectorAll = (sel) => (sel === '[data-settings-toast]' ? [toastItem] : []);

        const container = new MockElement('div');
        container.id = 'notificationToastContainer';

        const mockDoc = {
            getElementById(id) {
                if (id === 'settingsToastMessages') return source;
                if (id === 'notificationToastContainer') return container;
                return null;
            },
            createElement(tag) {
                return new MockElement(tag);
            },
        };

        let shownCount = 0;
        const mockWin = {
            bootstrap: {
                Toast: class {
                    constructor(el, opts) {
                        this.el = el;
                        this.opts = opts;
                    }
                    show() {
                        shownCount += 1;
                    }
                },
            },
        };

        const created = initSettingsToasts(mockDoc, mockWin);
        assert.strictEqual(created.length, 1);
        assert.strictEqual(container.children.length, 1);
        assert.strictEqual(shownCount, 1);
        assert.ok(created[0].classList.contains('toast'));
        assert.strictEqual(created[0].children[0].children[0].textContent, 'Profile updated.');
    });

    test('initPasswordToggles wraps password input and toggles visibility on click', () => {
        const parent = new MockElement('div');
        const input = new MockElement('input');
        input.type = 'password';
        parent.appendChild(input);
        parent.insertBefore = (newNode, refNode) => {
            const idx = parent.children.indexOf(refNode);
            if (idx >= 0) {
                parent.children.splice(idx, 0, newNode);
            } else {
                parent.children.push(newNode);
            }
            newNode.parentNode = parent;
        };

        global.document = {
            querySelectorAll(sel) {
                return sel === 'input[type="password"]' ? [input] : [];
            },
            createElement(tag) {
                return new MockElement(tag);
            },
        };

        initPasswordToggles();
        assert.strictEqual(input.dataset.passwordToggleInit, 'true');
        const wrapper = parent.children[0];
        const toggleBtn = wrapper.children[1];
        assert.strictEqual(toggleBtn.getAttribute('aria-pressed'), 'false');

        toggleBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(input.type, 'text');
        assert.strictEqual(toggleBtn.getAttribute('aria-pressed'), 'true');
        assert.strictEqual(toggleBtn.getAttribute('aria-label'), 'Hide password');

        toggleBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(input.type, 'password');
        assert.strictEqual(toggleBtn.getAttribute('aria-pressed'), 'false');
        assert.strictEqual(toggleBtn.getAttribute('aria-label'), 'Show password');
    });
});

describe('PR-R2-03 Dashboard Scroll Arrows, Join Window Badges & Modal UX', () => {
    let originalDocument;
    let originalWindow;
    let originalFetch;

    beforeEach(() => {
        originalDocument = global.document;
        originalWindow = global.window;
        originalFetch = global.fetch;
    });

    afterEach(() => {
        global.document = originalDocument;
        global.window = originalWindow;
        global.fetch = originalFetch;
    });

    test('initLessonCardsScroll smart-hides side edge arrows at scroll bounds and when no scroll needed', () => {
        const { initLessonCardsScroll } = require('./main.js');

        const doc = new MockDocument();
        const wrapper = doc.createElement('div');
        wrapper.classList.add('lesson-cards-wrapper');
        const leftArrow = doc.createElement('button');
        leftArrow.classList.add('scroll-arrow', 'scroll-arrow-left');
        const rightArrow = doc.createElement('button');
        rightArrow.classList.add('scroll-arrow', 'scroll-arrow-right');

        const scrollEl = doc.createElement('div');
        scrollEl.id = 'lessonCardsScroll';
        scrollEl.classList.add('lesson-cards-scroll');
        scrollEl.dataset.section = 'upcoming';
        scrollEl.scrollLeft = 0;
        scrollEl.clientWidth = 600;
        scrollEl.scrollWidth = 600;
        const scrollCalls = [];
        scrollEl.scrollBy = (opts) => scrollCalls.push(opts);

        wrapper.appendChild(leftArrow);
        wrapper.appendChild(scrollEl);
        wrapper.appendChild(rightArrow);
        doc.appendChild(wrapper);

        global.document = doc;
        global.window = {
            location: { pathname: '/dashboard/student/', hash: '' },
            addEventListener: () => {},
        };

        initLessonCardsScroll();
        // Fits without scrolling and hasNext=false -> both arrows completely hidden
        assert.strictEqual(leftArrow.classList.contains('is-hidden'), true);
        assert.strictEqual(rightArrow.classList.contains('is-hidden'), true);
        assert.strictEqual(wrapper.classList.contains('has-scroll-right'), false);
        assert.strictEqual(leftArrow.disabled, true);
        assert.strictEqual(rightArrow.disabled, true);

        // Overflowing at scrollLeft = 0 -> leftArrow hidden, rightArrow visible + overflow cue
        scrollEl.scrollWidth = 1000;
        scrollEl.dispatchEvent({ type: 'scroll' });
        assert.strictEqual(leftArrow.classList.contains('is-hidden'), true);
        assert.strictEqual(rightArrow.classList.contains('is-hidden'), false);
        assert.strictEqual(wrapper.classList.contains('has-scroll-right'), true);
        assert.strictEqual(leftArrow.disabled, true);
        assert.strictEqual(rightArrow.disabled, false);

        rightArrow.dispatchEvent({ type: 'click' });
        assert.strictEqual(scrollCalls.length, 1);
        assert.strictEqual(scrollCalls[0].left, 320);

        // Scrolled to middle -> both arrows visible
        scrollEl.scrollLeft = 100;
        scrollEl.dispatchEvent({ type: 'scroll' });
        assert.strictEqual(leftArrow.classList.contains('is-hidden'), false);
        assert.strictEqual(rightArrow.classList.contains('is-hidden'), false);
        assert.strictEqual(wrapper.classList.contains('has-scroll-left'), true);
        assert.strictEqual(wrapper.classList.contains('has-scroll-right'), true);

        // Scrolled to end -> leftArrow visible, rightArrow hidden
        scrollEl.scrollLeft = 400;
        scrollEl.dispatchEvent({ type: 'scroll' });
        assert.strictEqual(leftArrow.classList.contains('is-hidden'), false);
        assert.strictEqual(rightArrow.classList.contains('is-hidden'), true);
        assert.strictEqual(wrapper.classList.contains('has-scroll-right'), false);
    });

    test('updateLessonJoinWindows never re-injects Regular Lesson badge and preserves Package badge', () => {
        const doc = new MockDocument();
        global.document = doc;

        const startAt = new Date('2026-10-06T14:00:00Z');
        const endAt = new Date('2026-10-06T14:50:00Z');

        const card = doc.createElement('div');
        card.classList.add('lesson-card');
        card.dataset.startAt = startAt.toISOString();
        card.dataset.endAt = endAt.toISOString();
        card.dataset.status = 'confirmed';
        card.dataset.isTeacher = 'false';
        card.dataset.meetingLink = 'https://meet.google.com/pkg-room';
        card.dataset.lessonType = 'Regular Lesson';

        const cardBody = doc.createElement('div');
        cardBody.classList.add('lesson-card-body');
        const teacherEl = doc.createElement('span');
        teacherEl.classList.add('lesson-card-teacher');
        teacherEl.textContent = 'Mary Smith';
        const badgesEl = doc.createElement('div');
        badgesEl.classList.add('lesson-card-badges');
        const pkgBadge = doc.createElement('span');
        pkgBadge.classList.add('badge-package-credit');
        pkgBadge.textContent = 'Package';
        badgesEl.appendChild(pkgBadge);
        cardBody.appendChild(teacherEl);
        cardBody.appendChild(badgesEl);
        card.appendChild(cardBody);
        doc.appendChild(card);

        // Enter Live Now
        updateLessonJoinWindows(new Date('2026-10-06T14:15:00Z'));
        assert.notStrictEqual(cardBody.querySelector('.badge-live'), null);
        assert.notStrictEqual(cardBody.querySelector('.badge-package-credit'), null);
        assert.strictEqual(cardBody.querySelector('.badge-lesson-type'), null);

        // Exit Live Now (after end_at for student) -> must NOT inject Regular Lesson badge, must preserve Package
        updateLessonJoinWindows(new Date('2026-10-06T14:55:00Z'));
        assert.strictEqual(cardBody.querySelector('.badge-live'), null);
        assert.strictEqual(cardBody.querySelector('.badge-lesson-type'), null);
        assert.notStrictEqual(cardBody.querySelector('.badge-package-credit'), null);
    });

    test('updateLessonJoinWindows restores Trial Lesson badge and preserves Package badge', () => {
        const doc = new MockDocument();
        global.document = doc;

        const startAt = new Date('2026-10-06T14:00:00Z');
        const endAt = new Date('2026-10-06T14:25:00Z');

        const card = doc.createElement('div');
        card.classList.add('lesson-card');
        card.dataset.startAt = startAt.toISOString();
        card.dataset.endAt = endAt.toISOString();
        card.dataset.status = 'confirmed';
        card.dataset.isTeacher = 'false';
        card.dataset.meetingLink = '';
        card.dataset.lessonType = 'Trial Lesson';

        const cardBody = doc.createElement('div');
        cardBody.classList.add('lesson-card-body');
        const teacherEl = doc.createElement('span');
        teacherEl.classList.add('lesson-card-teacher');
        const badgesEl = doc.createElement('div');
        badgesEl.classList.add('lesson-card-badges');
        const trialBadge = doc.createElement('span');
        trialBadge.classList.add('badge-lesson-type');
        trialBadge.textContent = 'Trial Lesson';
        const pkgBadge = doc.createElement('span');
        pkgBadge.classList.add('badge-package-credit');
        pkgBadge.textContent = 'Package';
        badgesEl.appendChild(trialBadge);
        badgesEl.appendChild(pkgBadge);
        cardBody.appendChild(teacherEl);
        cardBody.appendChild(badgesEl);
        card.appendChild(cardBody);
        doc.appendChild(card);

        updateLessonJoinWindows(new Date('2026-10-06T14:10:00Z'));
        assert.notStrictEqual(cardBody.querySelector('.badge-live'), null);
        assert.notStrictEqual(cardBody.querySelector('.badge-package-credit'), null);

        updateLessonJoinWindows(new Date('2026-10-06T13:45:00Z'));
        assert.strictEqual(cardBody.querySelector('.badge-live'), null);
        const restored = cardBody.querySelector('.badge-lesson-type');
        assert.notStrictEqual(restored, null);
        assert.strictEqual(restored.textContent, 'Trial Lesson');
        assert.notStrictEqual(cardBody.querySelector('.badge-package-credit'), null);
    });

    test('syncReviewStarPicker updates filled/hovered star classes and live label', () => {
        const { initReviewStarPicker } = require('./main.js');
        const doc = new MockDocument();
        const picker = doc.createElement('div');
        picker.id = 'reviewRatingPicker';
        const feedback = doc.createElement('span');
        feedback.id = 'reviewRatingFeedback';
        feedback.textContent = 'Select a rating';

        const radios = [];
        const labels = [];
        for (let r = 1; r <= 5; r++) {
            const radio = doc.createElement('input');
            radio.type = 'radio';
            radio.name = 'rating';
            radio.value = String(r);
            radio.id = `id_rating_${r - 1}`;
            radio.checked = false;
            radios.push(radio);
            picker.appendChild(radio);

            const label = doc.createElement('label');
            label.classList.add('review-star-label');
            label.dataset.rating = String(r);
            labels.push(label);
            picker.appendChild(label);
        }
        picker.appendChild(feedback);
        doc.appendChild(picker);
        global.document = doc;

        initReviewStarPicker(picker);

        // Hover star 3
        labels[2].dispatchEvent({ type: 'mouseenter', target: labels[2] });
        assert.strictEqual(labels[0].classList.contains('is-hovered'), true);
        assert.strictEqual(labels[2].classList.contains('is-hovered'), true);
        assert.strictEqual(labels[3].classList.contains('is-hovered'), false);
        assert.strictEqual(feedback.textContent, '3/5 · Good');

        // Mouseleave with no selection resets
        picker.dispatchEvent({ type: 'mouseleave', target: picker });
        assert.strictEqual(feedback.textContent, 'Select a rating');

        // Select star 5
        radios[4].checked = true;
        radios[4].dispatchEvent({ type: 'change', target: radios[4] });
        assert.strictEqual(labels[4].classList.contains('is-filled'), true);
        assert.strictEqual(feedback.textContent, '5/5 · Excellent!');
    });

    test('Pending Requests strip cancel uses inline confirm and toast without window.confirm/alert', async () => {
        const { initPendingRequestsStrip } = require('./main.js');
        const doc = new MockDocument();
        const strip = doc.createElement('section');
        strip.id = 'pendingRequestsStrip';
        const countEl = doc.createElement('span');
        countEl.id = 'pendingRequestsCount';
        countEl.textContent = '1';
        const card = doc.createElement('div');
        card.classList.add('pending-request-card');
        card.dataset.bookingId = '55';

        const cancelBtn = doc.createElement('button');
        cancelBtn.classList.add('btn-cancel-pending-request');
        const confirmPanel = doc.createElement('div');
        confirmPanel.classList.add('pending-request-confirm', 'd-none');
        const abortBtn = doc.createElement('button');
        abortBtn.classList.add('btn-abort-pending-cancel');
        const confirmBtn = doc.createElement('button');
        confirmBtn.classList.add('btn-confirm-pending-cancel');
        confirmBtn.dataset.bookingId = '55';
        confirmBtn.dataset.cancelUrl = '/dashboard/student/lesson/55/cancel/';

        confirmPanel.appendChild(abortBtn);
        confirmPanel.appendChild(confirmBtn);
        card.appendChild(cancelBtn);
        card.appendChild(confirmPanel);
        strip.appendChild(countEl);
        strip.appendChild(card);

        const toastContainer = doc.createElement('div');
        toastContainer.id = 'notificationToastContainer';

        doc.appendChild(strip);
        doc.appendChild(toastContainer);

        let confirmCalled = false;
        let alertCalled = false;
        global.document = doc;
        global.window = {
            confirm: () => { confirmCalled = true; return true; },
            alert: () => { alertCalled = true; },
            bootstrap: {
                Toast: class {
                    show() {}
                },
            },
        };
        global.fetch = async () => ({
            ok: true,
            status: 200,
            json: async () => ({ success: true }),
        });

        initPendingRequestsStrip(doc);

        cancelBtn.dispatchEvent({ type: 'click', target: cancelBtn });
        strip.dispatchEvent({ type: 'click', target: cancelBtn });
        assert.strictEqual(confirmCalled, false);
        assert.strictEqual(cancelBtn.classList.contains('d-none'), true);
        assert.strictEqual(confirmPanel.classList.contains('d-none'), false);

        strip.dispatchEvent({ type: 'click', target: confirmBtn });
        await new Promise(r => setTimeout(r, 10));

        assert.strictEqual(confirmCalled, false);
        assert.strictEqual(alertCalled, false);
        assert.strictEqual(strip.classList.contains('d-none'), true);
        assert.strictEqual(toastContainer.children.length, 1);
    });

    test('initLessonDetailModalManager uses inline confirm and toast errors instead of window.confirm/alert', async () => {
        const { initLessonDetailModalManager } = require('./main.js');
        const doc = new MockDocument();

        const modalEl = doc.createElement('div');
        modalEl.id = 'lessonDetailModal';
        modalEl.dataset.url = '/dashboard/student/lesson/0/';
        const modalBody = doc.createElement('div');
        modalBody.id = 'lessonDetailModalBody';

        const cancelBtn = doc.createElement('button');
        cancelBtn.id = 'cancelLessonBtn';
        cancelBtn.dataset.cancelUrl = '/dashboard/student/lesson/77/cancel/';
        const cancelConfirm = doc.createElement('div');
        cancelConfirm.id = 'cancelLessonConfirm';
        cancelConfirm.classList.add('d-none');
        const confirmCancelBtn = doc.createElement('button');
        confirmCancelBtn.id = 'confirmCancelLessonBtn';
        confirmCancelBtn.dataset.cancelUrl = '/dashboard/student/lesson/77/cancel/';

        cancelConfirm.appendChild(confirmCancelBtn);
        modalBody.appendChild(cancelBtn);
        modalBody.appendChild(cancelConfirm);
        modalEl.appendChild(modalBody);

        const toastContainer = doc.createElement('div');
        toastContainer.id = 'notificationToastContainer';

        doc.appendChild(modalEl);
        doc.appendChild(toastContainer);

        let confirmCalled = false;
        let alertCalled = false;
        global.document = doc;
        global.confirm = () => { confirmCalled = true; return true; };
        global.alert = () => { alertCalled = true; };
        global.bootstrap = {
            Modal: {
                getOrCreateInstance: () => ({ show() {}, hide() {} }),
            },
            Toast: class {
                show() {}
            },
        };
        global.window = {
            confirm: global.confirm,
            alert: global.alert,
            bootstrap: global.bootstrap,
            location: { reload: () => {} },
        };
        global.fetch = async () => ({
            ok: false,
            status: 400,
            json: async () => ({ error: 'Cannot cancel within window.' }),
        });

        initLessonDetailModalManager();

        modalBody.dispatchEvent({ type: 'click', target: cancelBtn });
        assert.strictEqual(confirmCalled, false);
        assert.strictEqual(cancelConfirm.classList.contains('d-none'), false);

        modalBody.dispatchEvent({ type: 'click', target: confirmCancelBtn });
        await new Promise(r => setTimeout(r, 10));

        assert.strictEqual(confirmCalled, false);
        assert.strictEqual(alertCalled, false);
        assert.strictEqual(toastContainer.children.length, 1);
        assert.ok(toastContainer.children[0].children[0].children[0].textContent.includes('Cannot cancel within window.'));
    });

    test('initLessonRequestsManager uses inline decline confirmation and toast error without window.confirm/alert', async () => {
        const { initLessonRequestsManager } = require('./main.js');
        const doc = new MockDocument();

        const modalEl = doc.createElement('div');
        modalEl.id = 'lessonRequestsModal';
        modalEl.dataset.url = '/dashboard/teacher/requests/';
        modalEl.dataset.respondUrl = '/dashboard/requests/0/respond/';
        const modalBody = doc.createElement('div');
        modalBody.id = 'lessonRequestsModalBody';

        const item = doc.createElement('div');
        item.classList.add('request-item');
        item.dataset.bookingId = '88';

        const actions = doc.createElement('div');
        actions.classList.add('request-actions');
        const declineBtn = doc.createElement('button');
        declineBtn.classList.add('btn-decline');
        declineBtn.dataset.bookingId = '88';
        actions.appendChild(declineBtn);

        const confirmPanel = doc.createElement('div');
        confirmPanel.classList.add('request-decline-confirm', 'd-none');
        const abortBtn = doc.createElement('button');
        abortBtn.classList.add('btn-abort-decline');
        const confirmBtn = doc.createElement('button');
        confirmBtn.classList.add('btn-confirm-decline');
        confirmBtn.dataset.bookingId = '88';
        confirmPanel.appendChild(abortBtn);
        confirmPanel.appendChild(confirmBtn);

        item.appendChild(actions);
        item.appendChild(confirmPanel);
        modalBody.appendChild(item);
        modalEl.appendChild(modalBody);

        const toastContainer = doc.createElement('div');
        toastContainer.id = 'notificationToastContainer';

        doc.appendChild(modalEl);
        doc.appendChild(toastContainer);

        let confirmCalled = false;
        let alertCalled = false;
        global.document = doc;
        global.window = {
            confirm: () => { confirmCalled = true; return true; },
            alert: () => { alertCalled = true; },
            bootstrap: { Toast: class { show() {} } },
        };
        global.fetch = async () => ({ ok: false, status: 500 });

        initLessonRequestsManager(doc);

        modalBody.dispatchEvent({ type: 'click', target: declineBtn });
        assert.strictEqual(confirmCalled, false);
        assert.strictEqual(actions.classList.contains('d-none'), true);
        assert.strictEqual(confirmPanel.classList.contains('d-none'), false);

        modalBody.dispatchEvent({ type: 'click', target: confirmBtn });
        await new Promise(r => setTimeout(r, 10));

        assert.strictEqual(confirmCalled, false);
        assert.strictEqual(alertCalled, false);
        assert.strictEqual(toastContainer.children.length, 1);
    });

    test('Pending Requests strip triggers reload when cancelling last request on pending-only dashboard', async () => {
        const { initPendingRequestsStrip } = require('./main.js');
        const doc = new MockDocument();
        const strip = doc.createElement('section');
        strip.id = 'pendingRequestsStrip';
        const countEl = doc.createElement('span');
        countEl.id = 'pendingRequestsCount';
        countEl.textContent = '1';
        const card = doc.createElement('div');
        card.classList.add('pending-request-card');
        card.dataset.bookingId = '56';
        const confirmBtn = doc.createElement('button');
        confirmBtn.classList.add('btn-confirm-pending-cancel');
        confirmBtn.dataset.cancelUrl = '/dashboard/student/lesson/56/cancel/';
        card.appendChild(confirmBtn);
        strip.appendChild(countEl);
        strip.appendChild(card);

        const pendingOnlyEmpty = doc.createElement('div');
        pendingOnlyEmpty.id = 'pendingOnlyEmptyState';

        doc.appendChild(strip);
        doc.appendChild(pendingOnlyEmpty);

        let reloaded = false;
        global.document = doc;
        global.window = {
            location: { reload: () => { reloaded = true; } },
        };
        global.fetch = async () => ({ ok: true, status: 200, json: async () => ({ success: true }) });

        initPendingRequestsStrip(doc);
        strip.dispatchEvent({ type: 'click', target: confirmBtn });
        await new Promise(r => setTimeout(r, 10));

        assert.strictEqual(reloaded, true);
    });

    test('initCalendarView initializes 5-star review picker when opening #lessonDetailModal', async () => {
        const { initCalendarView } = require('./main.js');
        const doc = new MockDocument();
        const calPage = doc.createElement('div');
        calPage.classList.add('calendar-page');

        const row = doc.createElement('div');
        row.classList.add('calendar-booking-row');
        row.dataset.bookingId = '91';
        calPage.appendChild(row);

        const modalEl = doc.createElement('div');
        modalEl.id = 'lessonDetailModal';
        modalEl.dataset.url = '/dashboard/student/lesson/0/';
        const modalBody = doc.createElement('div');
        modalBody.id = 'lessonDetailModalBody';
        modalEl.appendChild(modalBody);

        doc.appendChild(calPage);
        doc.appendChild(modalEl);

        const picker = doc.createElement('div');
        picker.id = 'reviewRatingPicker';
        const feedback = doc.createElement('span');
        feedback.id = 'reviewRatingFeedback';
        feedback.textContent = 'Select a rating';
        const label = doc.createElement('label');
        label.classList.add('review-star-label');
        label.dataset.rating = '4';
        picker.appendChild(label);
        picker.appendChild(feedback);

        // Attach picker inside modalBody once fetch resolves
        modalBody.querySelector = (sel) => (sel === '#reviewRatingPicker' ? picker : null);

        global.document = doc;
        global.bootstrap = {
            Modal: { getOrCreateInstance: () => ({ show() {}, hide() {} }) },
        };
        global.fetch = async () => ({
            text: async () => '<div id="reviewRatingPicker"></div>',
        });

        initCalendarView();
        doc.dispatchEvent({ type: 'click', target: row });
        await new Promise(r => setTimeout(r, 10));

        assert.strictEqual(picker.dataset.starPickerInit, 'true');
        label.dispatchEvent({ type: 'mouseenter', target: label });
        assert.strictEqual(feedback.textContent, '4/5 · Very Good');
    });
});

describe('PR-R2-04 Student Calendar Mobile Agenda & Unified Toolbar', () => {
    function makeStatusCheckbox(doc, status, checked) {
        const cb = doc.createElement('input');
        cb.type = 'checkbox';
        cb.classList.add('status-checkbox');
        cb.value = status;
        cb.checked = checked;
        return cb;
    }

    function makeBookingDay(doc, { date, dateLabel, isToday = false, currentMonth = true, bookings = [] }) {
        const day = doc.createElement('div');
        day.classList.add('calendar-day');
        if (isToday) {
            day.classList.add('calendar-day-today');
            day.dataset.isToday = 'true';
        }
        if (!currentMonth) {
            day.classList.add('calendar-day-muted');
        } else {
            day.dataset.currentMonth = 'true';
        }
        day.dataset.date = date;
        day.dataset.dateLabel = dateLabel;

        const num = doc.createElement('div');
        num.classList.add('calendar-day-number');
        num.textContent = String(Number(date.split('-')[2]));
        day.appendChild(num);

        const dotsWrap = doc.createElement('div');
        dotsWrap.classList.add('calendar-mobile-dots');
        day.appendChild(dotsWrap);

        const bookingsWrap = doc.createElement('div');
        bookingsWrap.classList.add('calendar-day-bookings');
        day.appendChild(bookingsWrap);

        bookings.forEach((b) => {
            const dot = doc.createElement('span');
            dot.classList.add('calendar-mobile-dot', 'status-dot');
            dot.dataset.status = b.status;
            dot.dataset.bookingId = String(b.id);
            if (b.isLive) dot.dataset.isLive = 'true';
            dotsWrap.appendChild(dot);

            const row = doc.createElement('div');
            row.classList.add('calendar-booking-row');
            row.dataset.status = b.status;
            row.dataset.statusLabel = b.statusLabel;
            row.dataset.bookingId = String(b.id);
            row.dataset.studentId = '10';
            row.dataset.timeLabel = b.timeLabel;
            row.dataset.lessonType = b.lessonType;
            if (b.isLive) row.dataset.isLive = 'true';
            bookingsWrap.appendChild(row);
        });

        const moreBtn = doc.createElement('button');
        moreBtn.classList.add('calendar-more-link');
        day.appendChild(moreBtn);
        return day;
    }

    test('initCalendarView auto-selects today, syncs dots & mobile agenda with filters, and opens lesson modal on card tap', async () => {
        const { initCalendarView } = require('./main.js');
        const doc = new MockDocument();
        const calPage = doc.createElement('div');
        calPage.classList.add('calendar-page');

        const pendingCb = makeStatusCheckbox(doc, 'pending', true);
        const confirmedCb = makeStatusCheckbox(doc, 'confirmed', true);
        const expiredCb = makeStatusCheckbox(doc, 'expired', false);
        calPage.appendChild(pendingCb);
        calPage.appendChild(confirmedCb);
        calPage.appendChild(expiredCb);

        const gridContainer = doc.createElement('div');
        gridContainer.id = 'calendar-grid-container';
        const grid = doc.createElement('div');
        grid.classList.add('calendar-grid');
        grid.dataset.monthLabel = 'December 2026';

        const dec10 = makeBookingDay(doc, {
            date: '2026-12-10',
            dateLabel: 'Thu, Dec 10, 2026',
            bookings: [
                { id: 101, status: 'pending', statusLabel: 'Pending', timeLabel: '10:00 · 50m', lessonType: 'Regular Lesson' },
            ],
        });
        const dec13 = makeBookingDay(doc, {
            date: '2026-12-13',
            dateLabel: 'Sun, Dec 13, 2026',
            isToday: true,
            bookings: [
                { id: 102, status: 'confirmed', statusLabel: 'Confirmed', timeLabel: '14:00 · 50m', lessonType: 'Regular Lesson', isLive: true },
                { id: 103, status: 'expired', statusLabel: 'Expired', timeLabel: '16:00 · 25m', lessonType: 'Trial Lesson' },
            ],
        });
        grid.appendChild(dec10);
        grid.appendChild(dec13);
        gridContainer.appendChild(grid);
        calPage.appendChild(gridContainer);

        const mobileAgenda = doc.createElement('div');
        mobileAgenda.id = 'mobileCalendarAgenda';
        mobileAgenda.classList.add('calendar-mobile-agenda');
        calPage.appendChild(mobileAgenda);

        const modalEl = doc.createElement('div');
        modalEl.id = 'lessonDetailModal';
        modalEl.dataset.url = '/dashboard/student/lesson/0/';
        const modalBody = doc.createElement('div');
        modalBody.id = 'lessonDetailModalBody';
        modalEl.appendChild(modalBody);
        doc.appendChild(calPage);
        doc.appendChild(modalEl);

        let fetchedUrl = null;
        let modalShown = false;
        global.document = doc;
        global.bootstrap = {
            Modal: {
                getOrCreateInstance: () => ({
                    show() {
                        modalShown = true;
                    },
                    hide() {},
                }),
            },
        };
        global.fetch = async (url) => {
            fetchedUrl = url;
            return { text: async () => '<div>Detail 102</div>' };
        };

        initCalendarView();

        // Today (Dec 13) is auto-selected; live lesson visible, expired filtered out
        assert.strictEqual(dec13.classList.contains('calendar-day-selected'), true);
        assert.strictEqual(dec10.classList.contains('calendar-day-selected'), false);

        const agendaCardsInitial = mobileAgenda.querySelectorAll('.calendar-agenda-card');
        assert.strictEqual(agendaCardsInitial.length, 1);
        assert.strictEqual(agendaCardsInitial[0].dataset.bookingId, '102');
        assert.strictEqual(agendaCardsInitial[0].dataset.isLive, 'true');
        const liveBadge = agendaCardsInitial[0].querySelector('.calendar-live-badge');
        assert.notStrictEqual(liveBadge, null);
        assert.ok(liveBadge.querySelectorAll('span').some((el) => el.textContent === 'Live'));

        const dec13Dots = dec13.querySelectorAll('.calendar-mobile-dot');
        assert.strictEqual(dec13Dots[0].classList.contains('filter-hidden'), false);
        assert.strictEqual(dec13Dots[1].classList.contains('filter-hidden'), true);

        // Toggle Expired filter ON -> Dec 13 agenda & dot update immediately
        expiredCb.checked = true;
        doc.dispatchEvent({ type: 'change', target: expiredCb });
        assert.strictEqual(mobileAgenda.querySelectorAll('.calendar-agenda-card').length, 2);
        assert.strictEqual(dec13Dots[1].classList.contains('filter-hidden'), false);

        // Tap Dec 10 cell -> selects Dec 10 and updates agenda
        doc.dispatchEvent({ type: 'click', target: dec10 });
        assert.strictEqual(dec10.classList.contains('calendar-day-selected'), true);
        assert.strictEqual(dec13.classList.contains('calendar-day-selected'), false);
        const dec10Cards = mobileAgenda.querySelectorAll('.calendar-agenda-card');
        assert.strictEqual(dec10Cards.length, 1);
        assert.strictEqual(dec10Cards[0].dataset.bookingId, '101');

        // Tap agenda card -> opens #lessonDetailModal
        doc.dispatchEvent({ type: 'click', target: dec10Cards[0] });
        await new Promise((r) => setTimeout(r, 10));
        assert.strictEqual(modalShown, true);
        assert.strictEqual(fetchedUrl, '/dashboard/student/lesson/101/');
    });

    test('initCalendarView selects first day with lessons on non-today month and navigates via Today button', async () => {
        const { initCalendarView } = require('./main.js');
        const doc = new MockDocument();
        const calPage = doc.createElement('div');
        calPage.classList.add('calendar-page');

        const confirmedCb = makeStatusCheckbox(doc, 'confirmed', true);
        calPage.appendChild(confirmedCb);

        const prevBtn = doc.createElement('button');
        prevBtn.id = 'calendarPrevBtn';
        prevBtn.classList.add('week-nav-arrow');
        prevBtn.dataset.url = '/dashboard/student/calendar/ajax/?year=2026&month=12';
        const monthLabel = doc.createElement('span');
        monthLabel.id = 'calendarMonthLabel';
        monthLabel.classList.add('week-range-label');
        monthLabel.textContent = 'January 2027';
        const nextBtn = doc.createElement('button');
        nextBtn.id = 'calendarNextBtn';
        nextBtn.classList.add('week-nav-arrow');
        nextBtn.dataset.url = '/dashboard/student/calendar/ajax/?year=2027&month=2';
        const todayBtn = doc.createElement('button');
        todayBtn.id = 'calendarTodayBtn';
        todayBtn.classList.add('week-reset-pill');
        todayBtn.dataset.url = '/dashboard/student/calendar/ajax/?year=2026&month=12';
        todayBtn.dataset.todayDate = '2026-12-13';

        calPage.appendChild(prevBtn);
        calPage.appendChild(monthLabel);
        calPage.appendChild(nextBtn);
        calPage.appendChild(todayBtn);

        const gridContainer = doc.createElement('div');
        gridContainer.id = 'calendar-grid-container';

        const janGrid = doc.createElement('div');
        janGrid.classList.add('calendar-grid');
        janGrid.dataset.monthLabel = 'January 2027';
        const jan1 = makeBookingDay(doc, { date: '2027-01-01', dateLabel: 'Fri, Jan 1, 2027', bookings: [] });
        const jan5 = makeBookingDay(doc, {
            date: '2027-01-05',
            dateLabel: 'Tue, Jan 5, 2027',
            bookings: [
                { id: 201, status: 'confirmed', statusLabel: 'Confirmed', timeLabel: '09:00 · 50m', lessonType: 'Regular Lesson' },
            ],
        });
        janGrid.appendChild(jan1);
        janGrid.appendChild(jan5);
        gridContainer.appendChild(janGrid);

        const decGrid = doc.createElement('div');
        decGrid.classList.add('calendar-grid');
        decGrid.dataset.monthLabel = 'December 2026';
        decGrid.dataset.prevUrl = '/dashboard/student/calendar/ajax/?year=2026&month=11';
        decGrid.dataset.nextUrl = '/dashboard/student/calendar/ajax/?year=2027&month=1';
        decGrid.dataset.isCurrentMonth = 'true';
        const dec13 = makeBookingDay(doc, {
            date: '2026-12-13',
            dateLabel: 'Sun, Dec 13, 2026',
            isToday: true,
            bookings: [],
        });
        decGrid.appendChild(dec13);

        Object.defineProperty(gridContainer, 'innerHTML', {
            get() {
                return '';
            },
            set(val) {
                gridContainer.children = [];
                if (val === 'DEC_GRID') {
                    gridContainer.appendChild(decGrid);
                    decGrid.parentElement = gridContainer;
                }
            },
        });

        calPage.appendChild(gridContainer);
        const mobileAgenda = doc.createElement('div');
        mobileAgenda.id = 'mobileCalendarAgenda';
        mobileAgenda.classList.add('calendar-mobile-agenda');
        calPage.appendChild(mobileAgenda);
        doc.appendChild(calPage);

        let fetchedNavUrl = null;
        global.document = doc;
        global.fetch = async (url) => {
            fetchedNavUrl = url;
            return { text: async () => 'DEC_GRID' };
        };

        initCalendarView();

        // Jan 5 is auto-selected because it's the first day with lessons
        assert.strictEqual(jan5.classList.contains('calendar-day-selected'), true);
        assert.strictEqual(jan1.classList.contains('calendar-day-selected'), false);
        assert.strictEqual(mobileAgenda.querySelectorAll('.calendar-agenda-card').length, 1);

        // Clicking Today loads December 2026, updates toolbar labels/URLs, and auto-selects Dec 13
        doc.dispatchEvent({ type: 'click', target: todayBtn });
        await new Promise((r) => setTimeout(r, 10));

        assert.strictEqual(fetchedNavUrl, '/dashboard/student/calendar/ajax/?year=2026&month=12');
        assert.strictEqual(monthLabel.textContent, 'December 2026');
        assert.strictEqual(prevBtn.dataset.url, '/dashboard/student/calendar/ajax/?year=2026&month=11');
        assert.strictEqual(nextBtn.dataset.url, '/dashboard/student/calendar/ajax/?year=2027&month=1');
        assert.strictEqual(dec13.classList.contains('calendar-day-selected'), true);
    });

    test('initLessonDetailModalManager opens #lessonDetailModal when clicking chat Next Lesson summary button', async () => {
        const { initLessonDetailModalManager } = require('./main.js');
        const doc = new MockDocument();

        const modalEl = doc.createElement('div');
        modalEl.id = 'lessonDetailModal';
        modalEl.dataset.url = '/dashboard/student/lesson/0/';
        const modalBody = doc.createElement('div');
        modalBody.id = 'lessonDetailModalBody';
        modalEl.appendChild(modalBody);

        const summaryBtn = doc.createElement('button');
        summaryBtn.classList.add('chat-lesson-summary-btn');
        summaryBtn.dataset.bookingId = '321';

        const joinLink = doc.createElement('a');
        joinLink.classList.add('btn-join-lesson');
        joinLink.setAttribute('href', 'https://meet.example.com/room');

        doc.appendChild(modalEl);
        doc.appendChild(summaryBtn);
        doc.appendChild(joinLink);

        let modalShown = false;
        let fetchedUrl = null;
        global.document = doc;
        global.bootstrap = {
            Modal: { getOrCreateInstance: () => ({ show() { modalShown = true; }, hide() {} }) },
        };
        global.fetch = async (url) => {
            fetchedUrl = url;
            return { text: async () => '<div class="lesson-detail">Loaded</div>' };
        };

        initLessonDetailModalManager();

        // Clicking Join Lesson link does NOT open modal
        doc.dispatchEvent({ type: 'click', target: joinLink });
        assert.strictEqual(modalShown, false);

        // Clicking Next Lesson summary opens #lessonDetailModal for booking 321
        doc.dispatchEvent({ type: 'click', target: summaryBtn });
        await new Promise((r) => setTimeout(r, 10));
        assert.strictEqual(modalShown, true);
        assert.strictEqual(fetchedUrl, '/dashboard/student/lesson/321/');
    });
});

describe('PR-R2-06 Regular Schedule Horizontal Glass Rows', () => {
    function setupRegularScheduleDom(doc) {
        const modalEl = doc.createElement('div');
        modalEl.id = 'scheduleModal';
        modalEl.dataset.url = '/dashboard/teacher/schedule/regular';
        modalEl.dataset.addUrl = '/dashboard/teacher/schedule/regular/add/';
        modalEl.dataset.deleteUrl = '/dashboard/teacher/schedule/regular/0/delete/';

        const errorEl = doc.createElement('div');
        errorEl.id = 'regularScheduleError';
        errorEl.classList.add('d-none');

        const rowsEl = doc.createElement('div');
        rowsEl.id = 'regularScheduleRows';

        modalEl.appendChild(errorEl);
        modalEl.appendChild(rowsEl);
        doc.appendChild(modalEl);

        const toastContainer = doc.createElement('div');
        toastContainer.id = 'notificationToastContainer';
        doc.appendChild(toastContainer);

        return { modalEl, errorEl, rowsEl, toastContainer };
    }

    test('renders 7 weekday glass rows, edits inline with replace_id, toggles Day Off, and copies without alert/confirm', async () => {
        const { initScheduleModal } = require('./main.js');
        assert.strictEqual(typeof initScheduleModal, 'function');

        const doc = new MockDocument();
        const { modalEl, errorEl, rowsEl, toastContainer } = setupRegularScheduleDom(doc);

        let alertCalled = false;
        let confirmCalled = false;
        let availabilityEvents = 0;
        doc.addEventListener('availability:updated', () => { availabilityEvents += 1; });
        global.document = doc;
        global.window = {
            location: { pathname: '/teacher/' },
            alert: () => { alertCalled = true; },
            confirm: () => { confirmCalled = true; return true; },
            bootstrap: { Toast: class { show() {} } },
        };
        global.alert = global.window.alert;
        global.confirm = global.window.confirm;

        let scheduleState = {
            '0': [{ id: 10, start: '09:00', end: '17:00' }],
            '1': [],
            '2': [],
            '3': [],
            '4': [],
            '5': [],
            '6': [],
        };
        let nextId = 20;
        const postCalls = [];

        global.fetch = async (url, options = {}) => {
            if (!options.method || options.method === 'GET') {
                return { ok: true, json: async () => JSON.parse(JSON.stringify(scheduleState)) };
            }
            const bodyStr = options.body ? String(options.body) : '';
            const params = new URLSearchParams(bodyStr);
            postCalls.push({ url, params: Object.fromEntries(params.entries()) });

            if (url === '/dashboard/teacher/schedule/regular/add/') {
                const day = params.get('day_of_week');
                const start = params.get('start_time');
                const end = params.get('end_time');
                const replaceId = params.get('replace_id');
                if (start >= end) {
                    return {
                        ok: false,
                        status: 400,
                        json: async () => ({ error: { end_time: ['End time must be after start time.'] } }),
                    };
                }
                if (replaceId) {
                    scheduleState[day] = scheduleState[day].filter((r) => String(r.id) !== String(replaceId));
                }
                const created = { id: nextId++, start, end };
                scheduleState[day].push(created);
                scheduleState[day].sort((a, b) => a.start.localeCompare(b.start));
                return {
                    ok: true,
                    json: async () => ({ id: created.id, day_of_week: Number(day), start, end }),
                };
            }
            if (url.includes('/delete/')) {
                const match = url.match(/\/regular\/(\d+)\/delete\//);
                const delId = match ? Number(match[1]) : null;
                Object.keys(scheduleState).forEach((d) => {
                    scheduleState[d] = scheduleState[d].filter((r) => r.id !== delId);
                });
                return { ok: true, json: async () => ({ success: true }) };
            }
            return { ok: false, status: 404, json: async () => ({}) };
        };

        initScheduleModal(doc, global.window);
        modalEl.dispatchEvent({ type: 'show.bs.modal' });
        await new Promise((r) => setTimeout(r, 15));

        const rows = rowsEl.querySelectorAll('.schedule-glass-row');
        assert.strictEqual(rows.length, 7);
        assert.strictEqual(rows[0].classList.contains('is-day-off'), false);
        assert.strictEqual(rows[1].classList.contains('is-day-off'), true);

        // Inline edit Monday start time 09:00 -> 10:00 sends replace_id
        const monStartSelect = rows[0].querySelector('.schedule-start-select');
        monStartSelect.value = '10:00';
        monStartSelect.dispatchEvent({ type: 'change', target: monStartSelect });
        await new Promise((r) => setTimeout(r, 15));

        assert.strictEqual(
            postCalls.some((c) => c.url === '/dashboard/teacher/schedule/regular/add/' && c.params.replace_id === '10' && c.params.start_time === '10:00'),
            true
        );

        // Invalid inline edit (start >= end) shows inline error without alert()
        const updatedMonStart = rowsEl.querySelectorAll('.schedule-glass-row')[0].querySelector('.schedule-start-select');
        updatedMonStart.value = '18:00';
        updatedMonStart.dispatchEvent({ type: 'change', target: updatedMonStart });
        await new Promise((r) => setTimeout(r, 15));
        assert.strictEqual(errorEl.classList.contains('d-none'), false);

        // Copy Monday hours to Weekdays (Tue-Fri) via Copy to... popover
        const copyBtn = rowsEl.querySelectorAll('.schedule-glass-row')[0].querySelector('.schedule-copy-btn');
        copyBtn.dispatchEvent({ type: 'click', target: copyBtn });
        const weekdaysPresetBtn = rowsEl.querySelector('.schedule-copy-weekdays-btn');
        assert.ok(weekdaysPresetBtn);
        weekdaysPresetBtn.dispatchEvent({ type: 'click', target: weekdaysPresetBtn });
        const applyCopyBtn = rowsEl.querySelector('.schedule-copy-apply-btn');
        applyCopyBtn.dispatchEvent({ type: 'click', target: applyCopyBtn });
        await new Promise((r) => setTimeout(r, 30));

        // Tue (day 1) now has Monday's 10:00-17:00
        const refreshedRows = rowsEl.querySelectorAll('.schedule-glass-row');
        assert.strictEqual(refreshedRows[1].classList.contains('is-day-off'), false);
        assert.strictEqual(toastContainer.children.length > 0, true);

        // Toggle Tuesday off deletes Tuesday's slot without confirm()
        const tueToggle = refreshedRows[1].querySelector('.schedule-day-toggle');
        tueToggle.checked = false;
        tueToggle.dispatchEvent({ type: 'change', target: tueToggle });
        await new Promise((r) => setTimeout(r, 20));
        assert.strictEqual(rowsEl.querySelectorAll('.schedule-glass-row')[1].classList.contains('is-day-off'), true);
        assert.strictEqual(availabilityEvents >= 3, true);

        assert.strictEqual(alertCalled, false);
        assert.strictEqual(confirmCalled, false);
    });
});

describe('PR-R2-06 Weekly Overrides Mini Month Calendar & Chronological List', () => {
    function setupOverrideDom(doc) {
        const modalEl = doc.createElement('div');
        modalEl.id = 'scheduleModal';
        modalEl.dataset.overrideUrl = '/dashboard/teacher/schedule/overrides/';
        modalEl.dataset.overrideAddUrl = '/dashboard/teacher/schedule/overrides/add/';
        modalEl.dataset.overrideDeleteUrl = '/dashboard/teacher/schedule/overrides/0/delete/';

        const overrideTab = doc.createElement('button');
        overrideTab.id = 'override-tab';

        const errorEl = doc.createElement('div');
        errorEl.id = 'overrideFormError';
        errorEl.classList.add('d-none');

        const conflictPrompt = doc.createElement('div');
        conflictPrompt.id = 'overrideConflictPrompt';
        conflictPrompt.classList.add('d-none');
        const conflictMsg = doc.createElement('span');
        conflictMsg.id = 'overrideConflictMessage';
        const confirmReplaceBtn = doc.createElement('button');
        confirmReplaceBtn.id = 'overrideConfirmReplaceBtn';
        const cancelReplaceBtn = doc.createElement('button');
        cancelReplaceBtn.id = 'overrideCancelReplaceBtn';
        conflictPrompt.appendChild(conflictMsg);
        conflictPrompt.appendChild(confirmReplaceBtn);
        conflictPrompt.appendChild(cancelReplaceBtn);

        const miniCal = doc.createElement('div');
        miniCal.id = 'overrideMiniCalendar';
        const prevMonthBtn = doc.createElement('button');
        prevMonthBtn.id = 'overrideCalPrevMonthBtn';
        const monthLabel = doc.createElement('span');
        monthLabel.id = 'overrideCalMonthLabel';
        const nextMonthBtn = doc.createElement('button');
        nextMonthBtn.id = 'overrideCalNextMonthBtn';
        const calGrid = doc.createElement('div');
        calGrid.id = 'overrideCalGrid';
        miniCal.appendChild(prevMonthBtn);
        miniCal.appendChild(monthLabel);
        miniCal.appendChild(nextMonthBtn);
        miniCal.appendChild(calGrid);

        const selectionSummary = doc.createElement('div');
        selectionSummary.id = 'overrideSelectionSummary';
        const selectionText = doc.createElement('span');
        selectionText.id = 'overrideSelectionText';
        const clearSelectionBtn = doc.createElement('button');
        clearSelectionBtn.id = 'overrideClearSelectionBtn';
        clearSelectionBtn.classList.add('d-none');
        selectionSummary.appendChild(selectionText);
        selectionSummary.appendChild(clearSelectionBtn);

        const existingHint = doc.createElement('div');
        existingHint.id = 'overrideExistingHint';
        existingHint.classList.add('d-none');
        const existingHintText = doc.createElement('span');
        existingHintText.id = 'overrideExistingHintText';
        const inspectRemoveBtn = doc.createElement('button');
        inspectRemoveBtn.id = 'overrideInspectRemoveBtn';
        inspectRemoveBtn.classList.add('d-none');
        existingHint.appendChild(existingHintText);
        existingHint.appendChild(inspectRemoveBtn);

        const modeUnavailableRadio = doc.createElement('input');
        modeUnavailableRadio.type = 'radio';
        modeUnavailableRadio.id = 'overrideModeUnavailable';
        modeUnavailableRadio.checked = true;
        const modeUnavailableCard = doc.createElement('label');
        modeUnavailableCard.classList.add('override-mode-card', 'is-selected');
        modeUnavailableCard.appendChild(modeUnavailableRadio);

        const modeCustomRadio = doc.createElement('input');
        modeCustomRadio.type = 'radio';
        modeCustomRadio.id = 'overrideModeCustom';
        modeCustomRadio.checked = false;
        const modeCustomCard = doc.createElement('label');
        modeCustomCard.classList.add('override-mode-card');
        modeCustomCard.appendChild(modeCustomRadio);

        const customSection = doc.createElement('div');
        customSection.id = 'overrideCustomHoursSection';
        customSection.classList.add('d-none');
        const addIntervalBtn = doc.createElement('button');
        addIntervalBtn.id = 'overrideAddIntervalBtn';
        const customIntervals = doc.createElement('div');
        customIntervals.id = 'overrideCustomIntervals';
        customSection.appendChild(addIntervalBtn);
        customSection.appendChild(customIntervals);

        const saveBtn = doc.createElement('button');
        saveBtn.id = 'overrideSaveBtn';

        const upcomingCount = doc.createElement('span');
        upcomingCount.id = 'upcomingOverridesCount';
        upcomingCount.classList.add('d-none');
        const upcomingList = doc.createElement('div');
        upcomingList.id = 'upcomingOverridesList';

        [
            overrideTab, errorEl, conflictPrompt, miniCal, selectionSummary, existingHint,
            modeUnavailableCard, modeCustomCard, customSection, saveBtn,
            upcomingCount, upcomingList,
        ].forEach((el) => modalEl.appendChild(el));

        doc.appendChild(modalEl);

        const toastContainer = doc.createElement('div');
        toastContainer.id = 'notificationToastContainer';
        doc.appendChild(toastContainer);

        return {
            modalEl, errorEl, conflictPrompt, confirmReplaceBtn,
            prevMonthBtn, monthLabel, nextMonthBtn, calGrid,
            selectionText, clearSelectionBtn, existingHint, existingHintText, inspectRemoveBtn,
            modeUnavailableRadio, modeCustomRadio, customSection, addIntervalBtn, customIntervals,
            saveBtn, upcomingCount, upcomingList, toastContainer,
        };
    }

    function findDayBtn(calGrid, isoDate) {
        return calGrid.querySelectorAll('.override-cal-day').find((b) => b.dataset.date === isoDate);
    }

    test('renders mini month calendar with status dots, 1st/2nd/3rd click range selection, inspect/replace, and dispatches availability:updated', async () => {
        const { initOverrideScheduleModal } = require('./main.js');
        assert.strictEqual(typeof initOverrideScheduleModal, 'function');

        const doc = new MockDocument();
        const dom = setupOverrideDom(doc);

        let alertCalled = false;
        let confirmCalled = false;
        let availabilityEvents = 0;
        doc.addEventListener('availability:updated', () => { availabilityEvents += 1; });
        global.document = doc;
        global.window = {
            location: { pathname: '/teacher/' },
            alert: () => { alertCalled = true; },
            confirm: () => { confirmCalled = true; return true; },
            bootstrap: { Toast: class { show() {} } },
        };
        global.alert = global.window.alert;
        global.confirm = global.window.confirm;

        let upcoming = [
            { id: 1, date: '2026-12-20', date_label: 'Sun, Dec 20, 2026', is_available: true, start: '10:00', end: '13:00' },
        ];
        let nextId = 5;
        const postCalls = [];

        global.fetch = async (url, options = {}) => {
            if (!options.method || options.method === 'GET') {
                return {
                    ok: true,
                    json: async () => ({
                        today: '2026-12-13',
                        days: {},
                        upcoming_overrides: JSON.parse(JSON.stringify(upcoming)),
                    }),
                };
            }
            const params = new URLSearchParams(options.body ? String(options.body) : '');
            postCalls.push({ url, params: Object.fromEntries(params.entries()) });

            if (url === '/dashboard/teacher/schedule/overrides/add/') {
                const startD = params.get('start_date') || params.get('date');
                const endD = params.get('end_date') || startD;
                const isAvail = params.get('is_available') !== 'false';
                const replace = params.get('replace_existing') === 'true';

                if (!isAvail && startD === '2026-12-20' && !replace) {
                    return {
                        ok: false,
                        status: 400,
                        json: async () => ({
                            code: 'override_conflict',
                            error: { __all__: ['An override entry already exists for this date.'] },
                        }),
                    };
                }
                if (replace) {
                    upcoming = upcoming.filter((u) => u.date < startD || u.date > endD);
                }
                const created = {
                    id: nextId++,
                    date: startD,
                    date_label: startD,
                    is_available: isAvail,
                    start: isAvail ? params.get('start_time') : null,
                    end: isAvail ? params.get('end_time') : null,
                };
                upcoming.push(created);
                if (endD && endD !== startD) {
                    upcoming.push({
                        id: nextId++,
                        date: endD,
                        date_label: endD,
                        is_available: isAvail,
                        start: created.start,
                        end: created.end,
                    });
                }
                upcoming.sort((a, b) => a.date.localeCompare(b.date));
                return { ok: true, json: async () => ({ ...created, count: endD !== startD ? 2 : 1 }) };
            }

            if (url.includes('/overrides/') && url.includes('/delete/')) {
                const match = url.match(/\/overrides\/(\d+)\/delete\//);
                const delId = match ? Number(match[1]) : null;
                upcoming = upcoming.filter((u) => u.id !== delId);
                return { ok: true, json: async () => ({ success: true }) };
            }
            return { ok: false, status: 404, json: async () => ({}) };
        };

        initOverrideScheduleModal(doc, global.window);
        dom.modalEl.dispatchEvent({ type: 'show.bs.modal' });
        await new Promise((r) => setTimeout(r, 15));

        assert.strictEqual(dom.monthLabel.textContent, 'December 2026');
        const pastBtn = findDayBtn(dom.calGrid, '2026-12-12');
        const todayBtn = findDayBtn(dom.calGrid, '2026-12-13');
        const dec20Btn = findDayBtn(dom.calGrid, '2026-12-20');
        assert.strictEqual(pastBtn.disabled, true);
        assert.strictEqual(pastBtn.classList.contains('is-past'), true);
        assert.strictEqual(Boolean(todayBtn.disabled), false);
        assert.strictEqual(todayBtn.classList.contains('is-today'), true);
        assert.ok(dec20Btn.querySelector('.override-dot-custom'));

        // Month navigation
        dom.nextMonthBtn.dispatchEvent({ type: 'click', target: dom.nextMonthBtn });
        assert.strictEqual(dom.monthLabel.textContent, 'January 2027');
        dom.prevMonthBtn.dispatchEvent({ type: 'click', target: dom.prevMonthBtn });
        assert.strictEqual(dom.monthLabel.textContent, 'December 2026');

        // Click existing override date 2026-12-20 -> inspects existing custom hours
        const dec20Fresh = findDayBtn(dom.calGrid, '2026-12-20');
        dec20Fresh.dispatchEvent({ type: 'click', target: dec20Fresh });
        assert.strictEqual(dom.existingHint.classList.contains('d-none'), false);
        assert.strictEqual(dom.modeCustomRadio.checked, true);
        assert.strictEqual(dom.customIntervals.querySelector('.override-interval-start').value, '10:00');

        // Switch to Unavailable all day and save -> conflict prompt -> confirm replace -> dispatches availability:updated
        dom.modeUnavailableRadio.checked = true;
        dom.modeCustomRadio.checked = false;
        dom.modeUnavailableRadio.dispatchEvent({ type: 'change', target: dom.modeUnavailableRadio });
        dom.saveBtn.dispatchEvent({ type: 'click', target: dom.saveBtn });
        await new Promise((r) => setTimeout(r, 15));
        assert.strictEqual(dom.conflictPrompt.classList.contains('d-none'), false);

        dom.confirmReplaceBtn.dispatchEvent({ type: 'click', target: dom.confirmReplaceBtn });
        await new Promise((r) => setTimeout(r, 20));
        assert.strictEqual(dom.conflictPrompt.classList.contains('d-none'), true);
        assert.ok(findDayBtn(dom.calGrid, '2026-12-20').querySelector('.override-dot-off'));
        assert.strictEqual(availabilityEvents >= 1, true);

        // 1st click: Dec 24; 2nd click: Dec 26 (range); 3rd click: Dec 28 (fresh start)
        findDayBtn(dom.calGrid, '2026-12-24').dispatchEvent({ type: 'click', target: findDayBtn(dom.calGrid, '2026-12-24') });
        assert.strictEqual(findDayBtn(dom.calGrid, '2026-12-24').classList.contains('is-selected-start'), true);

        findDayBtn(dom.calGrid, '2026-12-26').dispatchEvent({ type: 'click', target: findDayBtn(dom.calGrid, '2026-12-26') });
        assert.strictEqual(findDayBtn(dom.calGrid, '2026-12-24').classList.contains('is-selected-start'), true);
        assert.strictEqual(findDayBtn(dom.calGrid, '2026-12-25').classList.contains('is-in-range'), true);
        assert.strictEqual(findDayBtn(dom.calGrid, '2026-12-26').classList.contains('is-selected-end'), true);
        assert.strictEqual(dom.selectionText.textContent.includes('3 days'), true);

        findDayBtn(dom.calGrid, '2026-12-28').dispatchEvent({ type: 'click', target: findDayBtn(dom.calGrid, '2026-12-28') });
        assert.strictEqual(findDayBtn(dom.calGrid, '2026-12-25').classList.contains('is-in-range'), false);
        assert.strictEqual(findDayBtn(dom.calGrid, '2026-12-28').classList.contains('is-selected-start'), true);

        // 2nd click: Dec 30 -> save range
        findDayBtn(dom.calGrid, '2026-12-30').dispatchEvent({ type: 'click', target: findDayBtn(dom.calGrid, '2026-12-30') });
        dom.saveBtn.dispatchEvent({ type: 'click', target: dom.saveBtn });
        await new Promise((r) => setTimeout(r, 20));
        assert.strictEqual(
            postCalls.some((c) => c.params.start_date === '2026-12-28' && c.params.end_date === '2026-12-30' && c.params.is_available === 'false'),
            true
        );

        // One-click delete removes item and dispatches availability:updated
        const prevEvents = availabilityEvents;
        const delBtns = dom.upcomingList.querySelectorAll('.override-delete-btn');
        const initialLen = delBtns.length;
        delBtns[0].dispatchEvent({ type: 'click', target: delBtns[0] });
        await new Promise((r) => setTimeout(r, 20));
        assert.strictEqual(dom.upcomingList.querySelectorAll('.override-list-item').length, initialLen - 1);
        assert.strictEqual(availabilityEvents > prevEvents, true);
        assert.strictEqual(dom.toastContainer.children.length > 0, true);
        assert.strictEqual(alertCalled, false);
        assert.strictEqual(confirmCalled, false);
    });
});

describe('Table Scroll Cues (initTableScrollCues)', () => {
    test('toggles has-scroll-left/right on scroll, resize, shown.bs.tab, and tutor:tables-updated', () => {
        const { initTableScrollCues } = require('./main.js');
        assert.strictEqual(typeof initTableScrollCues, 'function');

        const doc = new MockDocument();
        const winListeners = {};
        const win = {
            addEventListener: (type, fn) => {
                if (!winListeners[type]) winListeners[type] = [];
                winListeners[type].push(fn);
            },
            dispatchEvent: (event) => {
                (winListeners[event.type] || []).forEach((fn) => fn(event));
            },
        };

        // Table inside hidden tab reports 0 width at initial load
        const hiddenWrap = doc.createElement('div');
        hiddenWrap.classList.add('table-responsive');
        hiddenWrap.clientWidth = 0;
        hiddenWrap.scrollWidth = 0;
        hiddenWrap.scrollLeft = 0;
        const hiddenTable = doc.createElement('table');
        hiddenTable.classList.add('student-roster-table');
        hiddenWrap.appendChild(hiddenTable);
        doc.appendChild(hiddenWrap);

        // Visible non-overflowing table
        const fitWrap = doc.createElement('div');
        fitWrap.classList.add('table-responsive');
        fitWrap.clientWidth = 800;
        fitWrap.scrollWidth = 800;
        fitWrap.scrollLeft = 0;
        const fitTable = doc.createElement('table');
        fitTable.classList.add('student-roster-table');
        fitWrap.appendChild(fitTable);
        doc.appendChild(fitWrap);

        initTableScrollCues(doc, win);

        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-left'), false);
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-right'), false);
        assert.strictEqual(fitWrap.classList.contains('has-scroll-left'), false);
        assert.strictEqual(fitWrap.classList.contains('has-scroll-right'), false);

        // Switching to the hidden tab reveals overflow
        hiddenWrap.clientWidth = 360;
        hiddenWrap.scrollWidth = 720;
        hiddenWrap.scrollLeft = 0;
        doc.dispatchEvent({ type: 'shown.bs.tab' });

        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-left'), false);
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-right'), true);

        // Scrolling mid-way enables both left and right cues
        hiddenWrap.scrollLeft = 120;
        hiddenWrap.dispatchEvent({ type: 'scroll' });
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-left'), true);
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-right'), true);

        // Scrolling to far right hides right cue
        hiddenWrap.scrollLeft = 360;
        hiddenWrap.dispatchEvent({ type: 'scroll' });
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-left'), true);
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-right'), false);

        // Viewport resize where table fits clears both cues
        hiddenWrap.clientWidth = 720;
        hiddenWrap.scrollLeft = 0;
        win.dispatchEvent({ type: 'resize' });
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-left'), false);
        assert.strictEqual(hiddenWrap.classList.contains('has-scroll-right'), false);

        // AJAX-injected table gets bound on tutor:tables-updated
        const ajaxWrap = doc.createElement('div');
        ajaxWrap.classList.add('table-responsive');
        ajaxWrap.clientWidth = 340;
        ajaxWrap.scrollWidth = 680;
        ajaxWrap.scrollLeft = 0;
        const ajaxTable = doc.createElement('table');
        ajaxTable.classList.add('student-roster-table');
        ajaxWrap.appendChild(ajaxTable);
        doc.appendChild(ajaxWrap);

        doc.dispatchEvent({ type: 'tutor:tables-updated' });
        assert.strictEqual(ajaxWrap.classList.contains('has-scroll-right'), true);
        assert.strictEqual(ajaxWrap.classList.contains('has-scroll-left'), false);
    });
});

describe('Cancellation Policy Hash Modal (initCancellationHashModal)', () => {
    let originalWindow;
    let originalBootstrap;

    beforeEach(() => {
        originalWindow = global.window;
        originalBootstrap = global.bootstrap;
    });

    afterEach(() => {
        global.window = originalWindow;
        global.bootstrap = originalBootstrap;
    });

    test('opens #cancellationPolicyModal when URL hash is #cancellation-policy', () => {
        const { initCancellationHashModal } = require('./main.js');
        let shownModal = null;
        const modalEl = new MockElement('div');
        modalEl.id = 'cancellationPolicyModal';

        const doc = new MockDocument();
        doc.getElementById = (id) => (id === 'cancellationPolicyModal' ? modalEl : null);
        global.document = doc;
        global.window = { location: { hash: '#cancellation-policy' } };
        global.bootstrap = {
            Modal: {
                getOrCreateInstance(el) {
                    return { show() { shownModal = el; } };
                },
            },
        };

        assert.strictEqual(initCancellationHashModal(), true);
        assert.strictEqual(shownModal, modalEl);
    });

    test('returns false cleanly when hash is absent or modal element is missing', () => {
        const { initCancellationHashModal } = require('./main.js');
        const doc = new MockDocument();
        doc.getElementById = () => null;
        global.document = doc;
        global.window = { location: { hash: '#rates' } };
        global.bootstrap = {
            Modal: {
                getOrCreateInstance() {
                    throw new Error('Should not open');
                },
            },
        };

        assert.strictEqual(initCancellationHashModal(), false);
    });
});

describe('Availability Preview (/book/) JS Controller (initAvailabilityPreview)', () => {
    let originalDocument;
    let originalWindow;
    let originalFetch;
    let originalIntl;

    beforeEach(() => {
        originalDocument = global.document;
        originalWindow = global.window;
        originalFetch = global.fetch;
        originalIntl = global.Intl;
    });

    afterEach(() => {
        global.document = originalDocument;
        global.window = originalWindow;
        global.fetch = originalFetch;
        global.Intl = originalIntl;
    });

    test('detects browser timezone alias, reloads slots, switches tabs/weeks, and updates via searchable timezone picker', async () => {
        const { initAvailabilityPreview } = require('./main.js');
        assert.strictEqual(typeof initAvailabilityPreview, 'function');

        const doc = new MockDocument();
        const aliasScript = doc.createElement('script');
        aliasScript.id = 'timezone-aliases-data';
        aliasScript.textContent = JSON.stringify({ 'Asia/Saigon': 'Asia/Ho_Chi_Minh' });

        const choicesScript = doc.createElement('script');
        choicesScript.id = 'timezone-choices-data';
        choicesScript.textContent = JSON.stringify([
            'Asia/Ho_Chi_Minh',
            'Asia/Taipei',
            'Asia/Tokyo',
            'Europe/London',
            'UTC',
        ]);

        const fieldWrap = doc.createElement('div');
        fieldWrap.className = 'preview-tz-field tz-timezone-field';
        fieldWrap.dataset.previewTzField = '';

        const pillRow = doc.createElement('div');
        pillRow.className = 'tz-pill-row';
        const pillPrefix = doc.createElement('span');
        pillPrefix.className = 'tz-pill-prefix';
        pillPrefix.dataset.timezonePrefix = '';
        pillPrefix.textContent = 'Timezone:';
        const pillLabel = doc.createElement('strong');
        pillLabel.className = 'tz-pill-label';
        pillLabel.dataset.timezonePillLabel = '';
        pillLabel.textContent = 'UTC';
        const changeBtn = doc.createElement('button');
        changeBtn.className = 'tz-pill-change-btn';
        changeBtn.dataset.timezoneChange = '';
        changeBtn.setAttribute('aria-expanded', 'false');

        const panel = doc.createElement('div');
        panel.className = 'tz-picker-panel';
        panel.dataset.timezonePanel = '';
        panel.hidden = true;
        const searchInput = doc.createElement('input');
        searchInput.className = 'tz-picker-search';
        searchInput.dataset.timezoneSearch = '';
        searchInput.value = '';
        searchInput.focus = () => {};
        const listEl = doc.createElement('div');
        listEl.className = 'tz-picker-list';
        listEl.dataset.timezoneList = '';

        pillRow.appendChild(pillPrefix);
        pillRow.appendChild(pillLabel);
        pillRow.appendChild(changeBtn);
        panel.appendChild(searchInput);
        panel.appendChild(listEl);
        fieldWrap.appendChild(pillRow);
        fieldWrap.appendChild(panel);

        const trialTab = doc.createElement('button');
        trialTab.className = 'nav-link preview-option-tab active';
        trialTab.dataset.lessonOption = 'trial';
        trialTab.dataset.duration = '25';
        trialTab.setAttribute('aria-selected', 'true');

        const reg50Tab = doc.createElement('button');
        reg50Tab.className = 'nav-link preview-option-tab';
        reg50Tab.dataset.lessonOption = 'regular_50';
        reg50Tab.dataset.duration = '50';
        reg50Tab.setAttribute('aria-selected', 'false');

        const prevBtn = doc.createElement('button');
        prevBtn.id = 'weekPrevBtn';
        prevBtn.dataset.weekStart = '2026-12-10';
        prevBtn.disabled = true;

        const nextBtn = doc.createElement('button');
        nextBtn.id = 'weekNextBtn';
        nextBtn.dataset.weekStart = '2026-12-24';

        const resetBtn = doc.createElement('button');
        resetBtn.id = 'weekResetBtn';
        resetBtn.dataset.weekStart = '2026-12-17';
        resetBtn.classList.add('d-none');

        const weekLabel = doc.createElement('span');
        weekLabel.id = 'weekRangeLabel';

        const dayPicker = doc.createElement('div');
        dayPicker.id = 'dayPicker';
        dayPicker.dataset.previewMode = 'true';
        dayPicker.dataset.weekAjaxUrl = '/book/week/';
        dayPicker.dataset.currentWeekStart = '2026-12-17';
        dayPicker.dataset.currentDuration = '25';
        dayPicker.dataset.selectedLessonOption = 'trial';
        dayPicker.dataset.currentTz = 'UTC';
        dayPicker.dataset.tzExplicit = 'false';

        doc.appendChild(aliasScript);
        doc.appendChild(choicesScript);
        doc.appendChild(fieldWrap);
        doc.appendChild(trialTab);
        doc.appendChild(reg50Tab);
        doc.appendChild(prevBtn);
        doc.appendChild(nextBtn);
        doc.appendChild(resetBtn);
        doc.appendChild(weekLabel);
        doc.appendChild(dayPicker);

        const replaceCalls = [];
        const fetchUrls = [];
        global.document = doc;
        global.Intl = {
            DateTimeFormat: () => ({
                resolvedOptions: () => ({ timeZone: 'Asia/Saigon' }),
            }),
        };
        global.window = {
            location: { pathname: '/book/', search: '', hash: '' },
            history: { replaceState: (_s, _t, u) => replaceCalls.push(u) },
        };
        global.fetch = async (url) => {
            fetchUrls.push(url);
            const parsed = new URL(url, 'https://example.test');
            return {
                ok: true,
                json: async () => ({
                    html: `<div class="slots">${parsed.searchParams.get('tz')}</div>`,
                    week_label: 'Dec 24 – Dec 30, 2026',
                    prev_week_start: '2026-12-17',
                    next_week_start: '2026-12-31',
                    can_go_prev: parsed.searchParams.get('week_start') !== '2026-12-17',
                    is_future_week: parsed.searchParams.get('week_start') !== '2026-12-17',
                    today_week_start: '2026-12-17',
                    viewer_timezone: parsed.searchParams.get('tz'),
                    lesson_option: parsed.searchParams.get('lesson_option'),
                    duration_minutes: parsed.searchParams.get('lesson_option') === 'regular_50' ? 50 : 25,
                }),
            };
        };

        initAvailabilityPreview();
        await new Promise((r) => setTimeout(r, 10));

        // Auto-detected Asia/Saigon -> normalized Asia/Ho_Chi_Minh and reloaded slots
        assert.strictEqual(pillLabel.textContent, 'Asia/Ho_Chi_Minh');
        assert.strictEqual(pillPrefix.textContent, 'Detected:');
        assert.strictEqual(dayPicker.dataset.currentTz, 'Asia/Ho_Chi_Minh');
        assert.ok(fetchUrls[0].includes('tz=Asia%2FHo_Chi_Minh'));

        // Switch option tab to 50 min
        reg50Tab.dispatchEvent({ type: 'click' });
        await new Promise((r) => setTimeout(r, 10));
        assert.strictEqual(reg50Tab.classList.contains('active'), true);
        assert.strictEqual(trialTab.classList.contains('active'), false);
        assert.strictEqual(dayPicker.dataset.selectedLessonOption, 'regular_50');
        assert.ok(fetchUrls[1].includes('lesson_option=regular_50'));

        // Open searchable timezone picker and choose Asia/Tokyo
        changeBtn.dispatchEvent({ type: 'click', stopPropagation() {} });
        assert.strictEqual(panel.hidden, false);
        searchInput.value = 'tokyo';
        searchInput.dispatchEvent({ type: 'input' });
        const tokyoBtn = listEl.children.find((el) => el.dataset.timezoneValue === 'Asia/Tokyo');
        assert.ok(tokyoBtn);
        tokyoBtn.dispatchEvent({ type: 'click', stopPropagation() {} });
        await new Promise((r) => setTimeout(r, 10));

        assert.strictEqual(pillLabel.textContent, 'Asia/Tokyo');
        assert.strictEqual(pillPrefix.textContent, 'Selected:');
        assert.strictEqual(dayPicker.dataset.currentTz, 'Asia/Tokyo');
        assert.ok(fetchUrls[2].includes('tz=Asia%2FTokyo'));
        assert.ok(replaceCalls[replaceCalls.length - 1].includes('tz=Asia%2FTokyo'));
    });

    test('loadPreviewWeek adopts server-clamped week_start in dataset and URL state', async () => {
        const { initAvailabilityPreview } = require('./main.js');
        const doc = new MockDocument();

        const nextBtn = doc.createElement('button');
        nextBtn.id = 'weekNextBtn';
        nextBtn.dataset.weekStart = '2026-12-10';

        const prevBtn = doc.createElement('button');
        prevBtn.id = 'weekPrevBtn';
        prevBtn.dataset.weekStart = '2026-12-10';

        const weekLabel = doc.createElement('span');
        weekLabel.id = 'weekRangeLabel';

        const dayPicker = doc.createElement('div');
        dayPicker.id = 'dayPicker';
        dayPicker.dataset.previewMode = 'true';
        dayPicker.dataset.weekAjaxUrl = '/book/week/';
        dayPicker.dataset.currentWeekStart = '2026-12-10';
        dayPicker.dataset.currentDuration = '25';
        dayPicker.dataset.selectedLessonOption = 'trial';
        dayPicker.dataset.currentTz = 'UTC';
        dayPicker.dataset.tzExplicit = 'true';

        doc.appendChild(prevBtn);
        doc.appendChild(nextBtn);
        doc.appendChild(weekLabel);
        doc.appendChild(dayPicker);

        const replaceCalls = [];
        global.document = doc;
        global.window = {
            location: { pathname: '/book/', search: '?week_start=2026-12-10', hash: '' },
            history: { replaceState: (_s, _t, u) => replaceCalls.push(u) },
        };
        global.fetch = async () => ({
            ok: true,
            json: async () => ({
                html: '<div class="slots"></div>',
                week_start: '2026-12-17',
                week_label: 'Dec 17 – Dec 23, 2026',
                prev_week_start: '2026-12-10',
                next_week_start: '2026-12-24',
                can_go_prev: false,
                is_future_week: false,
                today_week_start: '2026-12-17',
                viewer_timezone: 'UTC',
                lesson_option: 'trial',
                duration_minutes: 25,
            }),
        });

        initAvailabilityPreview();
        nextBtn.dispatchEvent({ type: 'click' });
        await new Promise((r) => setTimeout(r, 10));

        assert.strictEqual(dayPicker.dataset.currentWeekStart, '2026-12-17');
        assert.ok(replaceCalls.length >= 1);
        const parsed = new URL(replaceCalls[replaceCalls.length - 1], 'https://example.test');
        assert.strictEqual(parsed.searchParams.get('week_start'), '2026-12-17');
    });
});

describe('Homepage Next Available Times Strip (initHomeNextTimesStrip)', () => {
    let originalDocument;
    let originalIntl;

    beforeEach(() => {
        originalDocument = global.document;
        originalIntl = global.Intl;
    });

    afterEach(() => {
        global.document = originalDocument;
        global.Intl = originalIntl;
    });

    test('formats strip slot labels and timezone label in normalized browser timezone', () => {
        const { initHomeNextTimesStrip } = require('./main.js');
        assert.strictEqual(typeof initHomeNextTimesStrip, 'function');

        const doc = new MockDocument();
        const aliasScript = doc.createElement('script');
        aliasScript.id = 'timezone-aliases-data';
        aliasScript.textContent = JSON.stringify({ 'Asia/Saigon': 'Asia/Ho_Chi_Minh' });

        const strip = doc.createElement('section');
        strip.id = 'next-times';

        const tzLabel = doc.createElement('span');
        tzLabel.id = 'nextTimesTzLabel';
        tzLabel.textContent = 'UTC';

        const seeFullLink = doc.createElement('a');
        seeFullLink.id = 'nextTimesCalendarLink';
        seeFullLink.setAttribute('href', '/book/');

        const pill = doc.createElement('a');
        pill.className = 'next-time-pill';
        pill.dataset.startAt = '2026-12-20T14:00:00+00:00';
        pill.dataset.lessonOption = 'trial';
        pill.setAttribute(
            'href',
            '/accounts/signup/?next=%2Fdashboard%2Fstudent%2Fbooking%2F%3Flesson_option%3Dtrial%26week_start%3D2026-12-20%26start_at%3D2026-12-20T14%253A00%253A00%252B00%253A00'
        );

        const dayEl = doc.createElement('span');
        dayEl.className = 'next-time-pill-day';
        dayEl.textContent = 'Sun, Dec 20';

        const timeEl = doc.createElement('span');
        timeEl.className = 'next-time-pill-time';
        timeEl.textContent = '14:00';

        pill.appendChild(dayEl);
        pill.appendChild(timeEl);
        strip.appendChild(tzLabel);
        strip.appendChild(seeFullLink);
        strip.appendChild(pill);
        doc.appendChild(aliasScript);
        doc.appendChild(strip);

        global.document = doc;
        // Real Intl.DateTimeFormat works in Node 24; wrap resolvedOptions to return Asia/Saigon
        const RealDTF = originalIntl.DateTimeFormat;
        global.Intl = {
            ...originalIntl,
            DateTimeFormat: function (locale, opts) {
                if (!opts) {
                    return { resolvedOptions: () => ({ timeZone: 'Asia/Saigon' }) };
                }
                return new RealDTF(locale, opts);
            },
        };

        initHomeNextTimesStrip();

        assert.strictEqual(tzLabel.textContent, 'Asia/Ho_Chi_Minh');
        // 14:00 UTC in Asia/Ho_Chi_Minh (UTC+7) is 21:00
        assert.strictEqual(timeEl.textContent, '21:00');
        assert.ok(seeFullLink.getAttribute('href').includes('tz=Asia%2FHo_Chi_Minh'));
        const pillHref = pill.getAttribute('href');
        const signupParsed = new URL(pillHref, 'https://example.test');
        assert.strictEqual(signupParsed.pathname, '/accounts/signup/');
        const nextParsed = new URL(signupParsed.searchParams.get('next'), 'https://example.test');
        assert.strictEqual(nextParsed.pathname, '/dashboard/student/booking/');
        assert.strictEqual(nextParsed.searchParams.get('lesson_option'), 'trial');
        assert.ok(nextParsed.searchParams.get('week_start'));
        assert.strictEqual(nextParsed.searchParams.get('start_at'), '2026-12-20T14:00:00+00:00');
    });

    test('keeps server-rendered timezone and pill labels untouched when viewerTzFixed is true', () => {
        const { initHomeNextTimesStrip } = require('./main.js');
        const doc = new MockDocument();

        const strip = doc.createElement('section');
        strip.id = 'next-times';
        strip.dataset.viewerTzFixed = 'true';

        const tzLabel = doc.createElement('span');
        tzLabel.id = 'nextTimesTzLabel';
        tzLabel.textContent = 'Europe/London';

        const seeFullLink = doc.createElement('a');
        seeFullLink.id = 'nextTimesCalendarLink';
        seeFullLink.setAttribute('href', '/book/');

        const pill = doc.createElement('a');
        pill.className = 'next-time-pill';
        pill.dataset.startAt = '2026-12-20T14:00:00+00:00';
        pill.dataset.lessonOption = 'regular_25';
        pill.setAttribute('href', '/dashboard/student/booking/?week_start=2026-12-20');

        const dayEl = doc.createElement('span');
        dayEl.className = 'next-time-pill-day';
        dayEl.textContent = 'Sun, Dec 20';

        const timeEl = doc.createElement('span');
        timeEl.className = 'next-time-pill-time';
        timeEl.textContent = '14:00';

        pill.appendChild(dayEl);
        pill.appendChild(timeEl);
        strip.appendChild(tzLabel);
        strip.appendChild(seeFullLink);
        strip.appendChild(pill);
        doc.appendChild(strip);

        global.document = doc;
        const RealDTF = originalIntl.DateTimeFormat;
        global.Intl = {
            ...originalIntl,
            DateTimeFormat: function (locale, opts) {
                if (!opts) {
                    return { resolvedOptions: () => ({ timeZone: 'Asia/Tokyo' }) };
                }
                return new RealDTF(locale, opts);
            },
        };

        initHomeNextTimesStrip();

        assert.strictEqual(tzLabel.textContent, 'Europe/London');
        assert.strictEqual(timeEl.textContent, '14:00');
        assert.strictEqual(seeFullLink.getAttribute('href'), '/book/');
        assert.strictEqual(pill.getAttribute('href'), '/dashboard/student/booking/?week_start=2026-12-20');
    });
});

describe('Slot Continuity & Verification Polling (student_booking)', () => {
    let originalDocument;
    let originalWindow;
    let originalFetch;
    let originalBootstrap;

    beforeEach(() => {
        originalDocument = global.document;
        originalWindow = global.window;
        originalFetch = global.fetch;
        originalBootstrap = global.bootstrap;
    });

    afterEach(() => {
        global.document = originalDocument;
        global.window = originalWindow;
        global.fetch = originalFetch;
        global.bootstrap = originalBootstrap;
    });

    function buildStudentBookingDom({ isVerified, preselectedStartAt, slotStartAt = preselectedStartAt }) {
        const doc = new MockDocument();
        const modalEl = doc.createElement('div');
        modalEl.id = 'confirmBookingModal';
        const confirmBtn = doc.createElement('button');
        confirmBtn.id = 'confirmBookingBtn';
        const verificationAlert = doc.createElement('div');
        verificationAlert.id = 'modalVerificationAlert';
        const verificationAlertText = doc.createElement('div');
        verificationAlertText.id = 'modalVerificationAlertText';
        verificationAlertText.textContent = 'Email verification is required before you can book a lesson.';
        verificationAlert.appendChild(verificationAlertText);
        const insufficientAlert = doc.createElement('div');
        insufficientAlert.id = 'modalInsufficientBalanceAlert';
        insufficientAlert.classList.add('d-none');
        const insufficientText = doc.createElement('div');
        insufficientText.id = 'modalInsufficientBalanceText';
        const modalTopupLink = doc.createElement('a');
        modalTopupLink.id = 'modalTopupLink';
        const modalLessonType = doc.createElement('td');
        modalLessonType.id = 'modalLessonType';
        const modalLessonDate = doc.createElement('td');
        modalLessonDate.id = 'modalLessonDate';
        const modalLessonTime = doc.createElement('span');
        modalLessonTime.id = 'modalLessonTime';

        const card = doc.createElement('div');
        card.className = 'lesson-option-card selected';
        card.dataset.lessonOption = 'trial';
        card.dataset.lessonTypeDisplay = 'Trial Lesson';
        card.dataset.title = 'Trial Lesson';
        card.dataset.durationDisplay = '25 min';
        card.dataset.priceDisplay = 'Free';

        const dayPicker = doc.createElement('div');
        dayPicker.id = 'dayPicker';
        dayPicker.dataset.teacherName = 'Mary';
        dayPicker.dataset.teacherInitial = 'M';
        dayPicker.dataset.teacherAvatarColor = '#4F7A62';
        dayPicker.dataset.bookSlotUrl = '/dashboard/student/book-slot/';
        dayPicker.dataset.studentBookingUrl = '/dashboard/student/booking/';
        dayPicker.dataset.pendingRequestsUrl = '/dashboard/student/#pendingRequestsStrip';
        dayPicker.dataset.viewerTimezone = 'UTC';
        dayPicker.dataset.selectedLessonOption = 'trial';
        dayPicker.dataset.currentWeekStart = '2026-12-20';
        dayPicker.dataset.currentDuration = '25';
        dayPicker.dataset.preselectedStartAt = preselectedStartAt;
        dayPicker.dataset.isEmailVerified = isVerified ? 'true' : 'false';
        dayPicker.dataset.verificationStatusUrl = '/accounts/verification-status/';
        dayPicker.dataset.resendNext = preselectedStartAt
            ? `/dashboard/student/booking/?lesson_option=trial&week_start=2026-12-20&start_at=${encodeURIComponent(preselectedStartAt)}`
            : '/dashboard/student/booking/?lesson_option=trial&week_start=2026-12-20';

        const slotBtn = doc.createElement('button');
        slotBtn.className = 'slot-pill slot-open';
        slotBtn.dataset.weekday = 'Sun, Dec 20';
        slotBtn.dataset.startAt = slotStartAt;
        slotBtn.dataset.start = '14:00';
        slotBtn.dataset.end = '14:25';
        dayPicker.appendChild(slotBtn);

        const banner = doc.createElement('div');
        banner.id = 'studentVerificationBanner';
        banner.dataset.resendUrl = '/accounts/verify/resend/';
        banner.dataset.resendNext = dayPicker.dataset.resendNext;
        banner.dataset.verificationStatusUrl = '/accounts/verification-status/';
        const bannerTitle = doc.createElement('strong');
        bannerTitle.id = 'verificationBannerTitle';
        bannerTitle.textContent = 'One step left: verify your email';
        if (!preselectedStartAt) bannerTitle.classList.add('d-none');
        const bannerText = doc.createElement('span');
        bannerText.id = 'verificationBannerText';
        bannerText.textContent = preselectedStartAt
            ? 'Click the verification link we sent to your inbox.'
            : 'Please verify your email address to book lessons.';
        const bannerResendBtn = doc.createElement('button');
        bannerResendBtn.id = 'bannerResendBtn';
        bannerResendBtn.textContent = preselectedStartAt ? 'Resend link' : 'Resend verification email';
        const bannerFeedback = doc.createElement('span');
        bannerFeedback.id = 'bannerResendFeedback';
        banner.appendChild(bannerTitle);
        banner.appendChild(bannerText);
        banner.appendChild(bannerResendBtn);
        banner.appendChild(bannerFeedback);

        const successBanner = doc.createElement('div');
        successBanner.id = 'bookingSuccessBanner';
        successBanner.classList.add('d-none');
        const successBannerText = doc.createElement('span');
        successBannerText.id = 'bookingSuccessBannerText';
        const successBannerLink = doc.createElement('a');
        successBannerLink.id = 'bookingSuccessBannerLink';
        successBannerLink.setAttribute('href', '/dashboard/student/#pendingRequestsStrip');
        successBanner.appendChild(successBannerText);
        successBanner.appendChild(successBannerLink);

        const toastContainer = doc.createElement('div');
        toastContainer.id = 'notificationToastContainer';

        const byId = {
            confirmBookingModal: modalEl,
            confirmBookingBtn: confirmBtn,
            modalVerificationAlert: verificationAlert,
            modalVerificationAlertText: verificationAlertText,
            modalInsufficientBalanceAlert: insufficientAlert,
            modalInsufficientBalanceText: insufficientText,
            modalTopupLink,
            modalLessonType,
            modalLessonDate,
            modalLessonTime,
            dayPicker,
            studentVerificationBanner: banner,
            verificationBannerTitle: bannerTitle,
            verificationBannerText: bannerText,
            bannerResendBtn,
            bannerResendFeedback: bannerFeedback,
            bookingSuccessBanner: successBanner,
            bookingSuccessBannerText: successBannerText,
            bookingSuccessBannerLink: successBannerLink,
            notificationToastContainer: toastContainer,
        };

        doc.cookie = 'csrftoken=csrf-abc';
        doc.getElementById = (id) => byId[id] || null;
        doc.querySelector = (sel) => {
            if (sel === '.lesson-option-card.selected' || sel === '.lesson-option-card') return card;
            return MockDocument.prototype.querySelector.call(doc, sel);
        };
        doc.querySelectorAll = (sel) => {
            if (sel === '.slot-open') return [slotBtn];
            return MockDocument.prototype.querySelectorAll.call(doc, sel);
        };
        doc.appendChild(card);
        doc.appendChild(dayPicker);
        doc.appendChild(banner);
        doc.appendChild(successBanner);
        doc.appendChild(toastContainer);
        doc.appendChild(modalEl);

        return {
            doc,
            dayPicker,
            slotBtn,
            banner,
            bannerTitle,
            bannerText,
            bannerResendBtn,
            verificationAlert,
            verificationAlertText,
            confirmBtn,
            modalLessonDate,
            modalLessonTime,
            successBanner,
            successBannerText,
            successBannerLink,
            toastContainer,
        };
    }

    test('auto-opens #confirmBookingModal immediately when verified user arrives with preselected start_at', () => {
        const { initBookingModal } = require('./main.js');
        const startAt = '2026-12-20T14:00:00+00:00';
        const dom = buildStudentBookingDom({ isVerified: true, preselectedStartAt: startAt });

        let modalShown = 0;
        global.document = dom.doc;
        global.bootstrap = {
            Modal: class {
                show() { modalShown += 1; }
                hide() {}
            },
        };
        global.window = { sessionStorage: null, addEventListener() {} };

        initBookingModal();

        assert.strictEqual(modalShown, 1);
        assert.strictEqual(dom.confirmBtn.dataset.startAt, startAt);
        assert.strictEqual(dom.slotBtn.classList.contains('slot-preselected'), true);
        assert.strictEqual(dom.modalLessonTime.textContent, '14:00 - 14:25');
    });

    test('verification polling sends next on Resend link, unlocks banner when verified, and opens #confirmBookingModal', async () => {
        const { initBookingModal, initVerificationBanner } = require('./main.js');
        const startAt = '2026-12-20T14:00:00+00:00';
        const dom = buildStudentBookingDom({ isVerified: false, preselectedStartAt: startAt });

        let modalShown = 0;
        let intervalFn = null;
        let clearedId = null;
        let verifiedOnServer = false;
        const fetchCalls = [];

        global.document = dom.doc;
        global.bootstrap = {
            Modal: class {
                show() { modalShown += 1; }
                hide() {}
            },
        };
        global.window = {
            sessionStorage: null,
            addEventListener() {},
            setInterval: (fn) => {
                intervalFn = fn;
                return 777;
            },
            clearInterval: (id) => {
                clearedId = id;
            },
        };
        global.fetch = async (url, options = {}) => {
            fetchCalls.push({ url, options });
            if (url === '/accounts/verify/resend/') {
                return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
            }
            if (url === '/accounts/verification-status/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ is_email_verified: verifiedOnServer }),
                };
            }
            throw new Error(`Unexpected fetch: ${url}`);
        };

        initBookingModal();
        initVerificationBanner();

        // Modal stays closed while unverified
        assert.strictEqual(modalShown, 0);
        assert.strictEqual(typeof intervalFn, 'function');

        // Resend link posts next URL so resent email keeps slot continuity
        await dom.bannerResendBtn.dispatchEvent({ type: 'click' });
        const resendCall = fetchCalls.find((c) => c.url === '/accounts/verify/resend/');
        assert.ok(resendCall);
        assert.ok(String(resendCall.options.body || '').includes('next='));

        // First poll while still unverified -> stays locked
        await intervalFn();
        assert.strictEqual(modalShown, 0);
        assert.strictEqual(dom.banner.classList.contains('d-none'), false);

        // User verifies in another tab/device -> next poll unlocks & auto-opens modal
        verifiedOnServer = true;
        await intervalFn();
        assert.strictEqual(clearedId, 777);
        assert.strictEqual(dom.dayPicker.dataset.isEmailVerified, 'true');
        assert.strictEqual(dom.banner.classList.contains('d-none'), true);
        assert.strictEqual(modalShown, 1);
        assert.strictEqual(dom.confirmBtn.dataset.startAt, startAt);
    });

    test('submitBooking updates UI visibly and clears start_at, week_start, and lesson_option=trial before reload', async () => {
        const { initBookingModal } = require('./main.js');
        const startAt = '2026-12-20T14:00:00+00:00';
        const dom = buildStudentBookingDom({ isVerified: true, preselectedStartAt: startAt });
        dom.dayPicker.dataset.currentWeekStart = '2026-12-20';

        const replaceCalls = [];
        let reloaded = 0;

        global.document = dom.doc;
        global.bootstrap = {
            Modal: class {
                show() {}
                hide() {}
            },
        };
        global.window = {
            sessionStorage: null,
            addEventListener() {},
            location: {
                pathname: '/dashboard/student/booking/',
                search: `?lesson_option=trial&week_start=2026-12-20&start_at=${encodeURIComponent(startAt)}`,
                hash: '',
                reload: () => {
                    reloaded += 1;
                },
            },
            history: {
                replaceState: (_s, _t, u) => replaceCalls.push(u),
            },
        };
        global.fetch = async (url) => {
            if (url === '/dashboard/student/book-slot/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({
                        success: true,
                        message: 'Booking request sent — awaiting tutor confirmation.',
                        pending_requests_url: '/dashboard/student/#pendingRequestsStrip',
                    }),
                };
            }
            throw new Error(`Unexpected fetch: ${url}`);
        };

        initBookingModal();
        dom.confirmBtn.dispatchEvent({ type: 'click' });
        await new Promise((r) => setTimeout(r, 10));

        assert.strictEqual(reloaded, 1);
        assert.strictEqual(dom.slotBtn.disabled, true);
        assert.strictEqual(dom.slotBtn.classList.contains('slot-open'), false);
        assert.strictEqual(dom.successBanner.classList.contains('d-none'), false);
        assert.strictEqual(
            dom.successBannerText.textContent,
            'Booking request sent — awaiting tutor confirmation.'
        );
        assert.strictEqual(
            dom.successBannerLink.getAttribute('href'),
            '/dashboard/student/#pendingRequestsStrip'
        );
        assert.strictEqual(dom.toastContainer.children.length, 1);

        assert.strictEqual(replaceCalls.length, 1);
        const parsed = new URL(replaceCalls[0], 'https://example.test');
        assert.strictEqual(parsed.searchParams.get('week_start'), null);
        assert.strictEqual(parsed.searchParams.get('start_at'), null);
        assert.strictEqual(parsed.searchParams.get('lesson_option'), null);
    });

    test('unverified user clicking a slot from ?lesson_option=trial preserves slot through resend and auto-opens modal once verified', async () => {
        const { initBookingModal, initVerificationBanner } = require('./main.js');
        const startAt = '2026-12-20T14:00:00+00:00';
        const dom = buildStudentBookingDom({
            isVerified: false,
            preselectedStartAt: '',
            slotStartAt: startAt,
        });

        let modalShown = 0;
        let intervalFn = null;
        let verifiedOnServer = false;
        const replaceCalls = [];
        const fetchCalls = [];

        global.document = dom.doc;
        global.bootstrap = {
            Modal: class {
                show() { modalShown += 1; }
                hide() {}
            },
        };
        global.window = {
            sessionStorage: null,
            addEventListener() {},
            location: {
                pathname: '/dashboard/student/booking/',
                search: '?lesson_option=trial',
                hash: '',
            },
            history: {
                replaceState: (_s, _t, u) => replaceCalls.push(u),
            },
            setInterval: (fn) => {
                intervalFn = fn;
                return 888;
            },
            clearInterval() {},
        };
        global.fetch = async (url, options = {}) => {
            fetchCalls.push({ url, options });
            if (url === '/accounts/verify/resend/') {
                return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
            }
            if (url === '/accounts/verification-status/') {
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ is_email_verified: verifiedOnServer }),
                };
            }
            throw new Error(`Unexpected fetch: ${url}`);
        };

        initBookingModal();
        initVerificationBanner();

        assert.strictEqual(modalShown, 0);
        assert.strictEqual(typeof intervalFn, 'function');

        // Unverified student clicks an open slot on ?lesson_option=trial
        dom.doc.dispatchEvent({ type: 'click', target: dom.slotBtn });

        assert.strictEqual(modalShown, 1);
        assert.strictEqual(dom.confirmBtn.disabled, true);
        assert.strictEqual(dom.verificationAlert.classList.contains('d-none'), false);
        assert.ok(dom.verificationAlertText.textContent.includes('Sun, Dec 20 at 14:00 (UTC)'));

        assert.strictEqual(dom.dayPicker.dataset.preselectedStartAt, startAt);
        assert.strictEqual(dom.slotBtn.classList.contains('slot-preselected'), true);
        assert.strictEqual(dom.bannerTitle.classList.contains('d-none'), false);
        assert.strictEqual(dom.bannerTitle.textContent, 'One step left: verify your email');
        assert.strictEqual(dom.bannerResendBtn.textContent, 'Resend link');

        const urlAfterClick = new URL(replaceCalls[replaceCalls.length - 1], 'https://example.test');
        assert.strictEqual(urlAfterClick.searchParams.get('lesson_option'), 'trial');
        assert.strictEqual(urlAfterClick.searchParams.get('week_start'), '2026-12-20');
        assert.strictEqual(urlAfterClick.searchParams.get('start_at'), startAt);

        // Resend link carries updated next containing lesson_option, week_start, and start_at
        dom.bannerResendBtn.dispatchEvent({ type: 'click' });
        await new Promise((r) => setTimeout(r, 10));
        const resendCall = fetchCalls.find((c) => c.url === '/accounts/verify/resend/');
        assert.ok(resendCall);
        const bodyParams = new URLSearchParams(resendCall.options.body);
        const resentNext = new URL(bodyParams.get('next'), 'https://example.test');
        assert.strictEqual(resentNext.searchParams.get('lesson_option'), 'trial');
        assert.strictEqual(resentNext.searchParams.get('week_start'), '2026-12-20');
        assert.strictEqual(resentNext.searchParams.get('start_at'), startAt);

        // Cross-tab verification completes -> unlocks banner, enables Next, and re-opens modal
        verifiedOnServer = true;
        await intervalFn();
        assert.strictEqual(dom.dayPicker.dataset.isEmailVerified, 'true');
        assert.strictEqual(dom.banner.classList.contains('d-none'), true);
        assert.strictEqual(modalShown, 2);
        assert.strictEqual(dom.confirmBtn.disabled, false);
        assert.strictEqual(dom.verificationAlert.classList.contains('d-none'), true);
        assert.strictEqual(dom.confirmBtn.dataset.startAt, startAt);
    });
});

describe('Contact Channels Settings Editor', () => {
    let originalDocument;

    beforeEach(() => {
        originalDocument = global.document;
    });

    afterEach(() => {
        global.document = originalDocument;
    });

    function createChannelRow(doc, index, { id = '', platform = 'line', customLabel = '', value = '', sortOrder = index } = {}) {
        const row = doc.createElement('div');
        row.className = 'contact-channel-row';

        const idInput = doc.createElement('input');
        idInput.type = 'hidden';
        idInput.name = `channels-${index}-id`;
        idInput.className = 'contact-channel-id';
        idInput.value = id;

        const orderInput = doc.createElement('input');
        orderInput.type = 'hidden';
        orderInput.name = `channels-${index}-sort_order`;
        orderInput.className = 'contact-channel-order';
        orderInput.value = String(sortOrder);

        const deleteInput = doc.createElement('input');
        deleteInput.type = 'checkbox';
        deleteInput.name = `channels-${index}-DELETE`;
        deleteInput.className = 'contact-channel-delete';
        deleteInput.checked = false;

        const platformSelect = doc.createElement('select');
        platformSelect.name = `channels-${index}-platform`;
        platformSelect.className = 'contact-channel-platform';
        platformSelect.value = platform;

        const customWrap = doc.createElement('div');
        customWrap.className = platform === 'other' ? 'contact-channel-custom-wrap' : 'contact-channel-custom-wrap d-none';
        const customInput = doc.createElement('input');
        customInput.type = 'text';
        customInput.name = `channels-${index}-custom_label`;
        customInput.className = 'contact-channel-custom-label';
        customInput.value = customLabel;
        customWrap.appendChild(customInput);

        const valueInput = doc.createElement('input');
        valueInput.type = 'text';
        valueInput.name = `channels-${index}-value`;
        valueInput.className = 'contact-channel-value';
        valueInput.value = value;

        const upBtn = doc.createElement('button');
        upBtn.type = 'button';
        upBtn.className = 'contact-channel-move-up';

        const downBtn = doc.createElement('button');
        downBtn.type = 'button';
        downBtn.className = 'contact-channel-move-down';

        const removeBtn = doc.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'contact-channel-remove';

        const previewEl = doc.createElement('div');
        previewEl.className = 'contact-channel-preview';

        row.appendChild(idInput);
        row.appendChild(orderInput);
        row.appendChild(deleteInput);
        row.appendChild(platformSelect);
        row.appendChild(customWrap);
        row.appendChild(valueInput);
        row.appendChild(upBtn);
        row.appendChild(downBtn);
        row.appendChild(removeBtn);
        row.appendChild(previewEl);
        return row;
    }

    function buildEditorDom(initialRows = []) {
        const doc = new MockDocument();
        const form = doc.createElement('form');
        form.id = 'portfolioSettingsForm';

        const stickyBar = doc.createElement('div');
        stickyBar.id = 'portfolioStickySaveBar';
        stickyBar.className = 'd-none';

        const editor = doc.createElement('div');
        editor.id = 'contactChannelsEditor';
        editor.dataset.maxChannels = '6';

        const totalInput = doc.createElement('input');
        totalInput.id = 'id_channels-TOTAL_FORMS';
        totalInput.name = 'channels-TOTAL_FORMS';
        totalInput.value = String(initialRows.length);

        const tableWrap = doc.createElement('div');
        tableWrap.id = 'contactChannelsTable';

        const list = doc.createElement('div');
        list.id = 'contactChannelsList';
        initialRows.forEach((cfg, idx) => {
            list.appendChild(createChannelRow(doc, idx, cfg));
        });
        tableWrap.appendChild(list);

        const addBtn = doc.createElement('button');
        addBtn.id = 'addContactChannelBtn';
        addBtn.type = 'button';

        const countBadge = doc.createElement('span');
        countBadge.id = 'contactChannelsCount';

        const placeholdersScript = doc.createElement('script');
        placeholdersScript.id = 'contact-channel-placeholders-data';
        placeholdersScript.textContent = JSON.stringify({
            whatsapp: '+1 555-123-4567 or https://wa.me/...',
            line: 'LINE ID or https://line.me/ti/p/...',
            other: 'Handle/ID or https://...',
        });

        const emptyTemplate = doc.createElement('template');
        emptyTemplate.id = 'contactChannelEmptyTemplate';
        emptyTemplate.content = {
            cloneFromPrefix: (prefix) => createChannelRow(doc, prefix, { platform: 'whatsapp' }),
        };

        editor.appendChild(totalInput);
        editor.appendChild(countBadge);
        editor.appendChild(tableWrap);
        editor.appendChild(addBtn);
        form.appendChild(editor);
        form.appendChild(stickyBar);
        doc.appendChild(placeholdersScript);
        doc.appendChild(emptyTemplate);
        doc.appendChild(form);

        return { doc, form, stickyBar, editor, tableWrap, totalInput, list, addBtn, countBadge, emptyTemplate };
    }

    test('adds rows up to 6-channel cap, disables Add at 6, and re-enables when removed', () => {
        const { initContactChannelsEditor, initPortfolioSettingsDirtyBar } = require('./main.js');
        assert.strictEqual(typeof initContactChannelsEditor, 'function');

        const { doc, stickyBar, totalInput, list, addBtn, countBadge } = buildEditorDom([
            { id: '1', platform: 'whatsapp', value: '+15551234567', sortOrder: 0 },
            { id: '2', platform: 'line', value: 'mary_line', sortOrder: 1 },
            { id: '3', platform: 'wechat', value: 'MaryWX', sortOrder: 2 },
            { id: '4', platform: 'zalo', value: '0912345678', sortOrder: 3 },
            { id: '5', platform: 'telegram', value: 'mary_tg', sortOrder: 4 },
        ]);
        global.document = doc;

        initPortfolioSettingsDirtyBar();
        initContactChannelsEditor({
            createRowFromTemplate: (_template, idx) => createChannelRow(doc, idx, { platform: 'whatsapp' }),
        });

        assert.strictEqual(stickyBar.classList.contains('d-none'), true);
        assert.strictEqual(list.children[0].querySelector('.contact-channel-preview').textContent, 'Opens link: https://wa.me/15551234567');
        assert.ok(list.children[1].querySelector('.contact-channel-preview').textContent.includes('1-tap copy ID'));

        assert.strictEqual(addBtn.disabled, false);
        assert.strictEqual(countBadge.textContent, '5 / 6');

        // Add 6th row -> Add button becomes disabled & sticky save bar activates
        addBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(stickyBar.classList.contains('d-none'), false);
        assert.strictEqual(totalInput.value, '6');
        assert.strictEqual(countBadge.textContent, '6 / 6');
        assert.strictEqual(addBtn.disabled, true);

        // Extra click while at cap is ignored
        addBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(totalInput.value, '6');
        assert.strictEqual(list.children.length, 6);

        // Remove 1st row -> marks DELETE, hides row, updates count to 5 / 6, re-enables Add
        const firstRemoveBtn = list.children[0].querySelector('.contact-channel-remove');
        firstRemoveBtn.dispatchEvent({ type: 'click' });
        assert.strictEqual(list.children[0].querySelector('.contact-channel-delete').checked, true);
        assert.strictEqual(list.children[0].classList.contains('d-none'), true);
        assert.strictEqual(countBadge.textContent, '5 / 6');
        assert.strictEqual(addBtn.disabled, false);
    });

    test('reorders rows up/down, updates sort_order inputs, toggles Other custom label, and marks form dirty', () => {
        const { initContactChannelsEditor, initPortfolioSettingsDirtyBar } = require('./main.js');
        const { doc, stickyBar, list } = buildEditorDom([
            { id: '10', platform: 'line', value: 'line_1', sortOrder: 0 },
            { id: '11', platform: 'wechat', value: 'wx_2', sortOrder: 1 },
        ]);
        global.document = doc;

        initPortfolioSettingsDirtyBar();
        initContactChannelsEditor({
            createRowFromTemplate: (_template, idx) => createChannelRow(doc, idx, { platform: 'whatsapp' }),
        });

        assert.strictEqual(stickyBar.classList.contains('d-none'), true);
        const firstRow = list.children[0];
        const secondRow = list.children[1];
        assert.strictEqual(firstRow.querySelector('.contact-channel-move-up').disabled, true);
        assert.strictEqual(secondRow.querySelector('.contact-channel-move-down').disabled, true);

        // Move second row up -> updates order and activates sticky save bar
        secondRow.querySelector('.contact-channel-move-up').dispatchEvent({ type: 'click' });
        assert.strictEqual(stickyBar.classList.contains('d-none'), false);
        assert.strictEqual(list.children[0], secondRow);
        assert.strictEqual(list.children[1], firstRow);
        assert.strictEqual(secondRow.querySelector('.contact-channel-order').value, '0');
        assert.strictEqual(firstRow.querySelector('.contact-channel-order').value, '1');

        // Switching platform to 'other' reveals custom label wrap, updates placeholder, and live preview
        const platformSelect = secondRow.querySelector('.contact-channel-platform');
        platformSelect.value = 'other';
        platformSelect.dispatchEvent({ type: 'change' });
        assert.strictEqual(secondRow.querySelector('.contact-channel-custom-wrap').classList.contains('d-none'), false);
        assert.strictEqual(
            secondRow.querySelector('.contact-channel-value').getAttribute('placeholder'),
            'Handle/ID or https://...'
        );
        assert.ok(secondRow.querySelector('.contact-channel-preview').textContent.includes('custom label'));
    });
});

describe('Contact Copy Chips and Quick Contact Modal', () => {
    let originalDocument;
    let originalNavigatorDesc;

    beforeEach(() => {
        originalDocument = global.document;
        originalNavigatorDesc = Object.getOwnPropertyDescriptor(global, 'navigator');
    });

    afterEach(() => {
        global.document = originalDocument;
        if (originalNavigatorDesc) {
            Object.defineProperty(global, 'navigator', originalNavigatorDesc);
        }
    });

    test('1-tap copy chip copies handle and handles clipboard failure gracefully', async () => {
        const { initContactCopyChips } = require('./main.js');
        assert.strictEqual(typeof initContactCopyChips, 'function');

        const doc = new MockDocument();
        const chip = doc.createElement('button');
        chip.className = 'contact-copy-chip';
        chip.dataset.copyValue = 'MaryWX_88';
        chip.dataset.channelLabel = 'WeChat';
        chip.dataset.defaultLabel = 'WeChat: MaryWX_88';

        const chipText = doc.createElement('span');
        chipText.className = 'contact-copy-chip-text';
        chipText.textContent = 'WeChat: MaryWX_88';
        chip.appendChild(chipText);

        const statusEl = doc.createElement('div');
        statusEl.id = 'quickContactCopyStatus';
        statusEl.className = 'd-none';

        doc.appendChild(chip);
        doc.appendChild(statusEl);
        global.document = doc;

        let copiedArg = null;
        Object.defineProperty(global, 'navigator', {
            configurable: true,
            value: {
                clipboard: {
                    writeText: async (txt) => {
                        copiedArg = txt;
                    },
                },
            },
        });

        initContactCopyChips();
        await chip.dispatchEvent({ type: 'click', preventDefault() {} });
        await new Promise((r) => setTimeout(r, 10));

        assert.strictEqual(copiedArg, 'MaryWX_88');
        assert.strictEqual(chip.dataset.copyState, 'copied');
        assert.ok(chipText.textContent.includes('Copied'));

        // Simulate clipboard failure -> shows graceful fallback error state with handle visible
        Object.defineProperty(global, 'navigator', {
            configurable: true,
            value: {
                clipboard: {
                    writeText: async () => {
                        throw new Error('Clipboard denied');
                    },
                },
            },
        });
        await chip.dispatchEvent({ type: 'click', preventDefault() {} });
        await new Promise((r) => setTimeout(r, 10));

        assert.strictEqual(chip.dataset.copyState, 'error');
        assert.strictEqual(statusEl.classList.contains('d-none'), false);
        assert.ok(statusEl.textContent.includes('MaryWX_88'));

        // Scoped status target (.contact-copy-scope -> .contact-copy-status)
        const scopedContainer = doc.createElement('div');
        scopedContainer.className = 'contact-copy-scope';
        const scopedStatus = doc.createElement('div');
        scopedStatus.id = 'guestInquiriesCopyStatus';
        scopedStatus.className = 'contact-copy-status d-none';
        const scopedChip = doc.createElement('button');
        scopedChip.className = 'contact-copy-chip';
        scopedChip.dataset.copyValue = 'LineScoped99';
        scopedChip.dataset.defaultLabel = 'LineScoped99';
        scopedContainer.appendChild(scopedStatus);
        scopedContainer.appendChild(scopedChip);
        doc.appendChild(scopedContainer);

        initContactCopyChips();
        await scopedChip.dispatchEvent({ type: 'click', preventDefault() {} });
        await new Promise((r) => setTimeout(r, 10));
        assert.strictEqual(scopedStatus.classList.contains('d-none'), false);
        assert.ok(scopedStatus.textContent.includes('LineScoped99'));

        // Footer icon-only button shows toast text on copy success without replacing SVG markup
        const footerScope = doc.createElement('footer');
        footerScope.className = 'contact-copy-scope';
        const footerStatus = doc.createElement('div');
        footerStatus.id = 'footerCopyStatus';
        footerStatus.className = 'contact-copy-status d-none';
        const iconBtn = doc.createElement('button');
        iconBtn.className = 'footer-social-icon contact-copy-chip';
        iconBtn.dataset.copyValue = 'maryfeiz';
        iconBtn.dataset.channelLabel = 'LINE';
        iconBtn.dataset.iconOnly = 'true';
        footerScope.appendChild(iconBtn);
        footerScope.appendChild(footerStatus);
        doc.appendChild(footerScope);

        Object.defineProperty(global, 'navigator', {
            configurable: true,
            value: {
                clipboard: {
                    writeText: async (txt) => {
                        copiedArg = txt;
                    },
                },
            },
        });
        initContactCopyChips();
        await iconBtn.dispatchEvent({ type: 'click', preventDefault() {} });
        await new Promise((r) => setTimeout(r, 10));
        assert.strictEqual(copiedArg, 'maryfeiz');
        assert.strictEqual(iconBtn.dataset.copyState, 'copied');
        assert.strictEqual(footerStatus.classList.contains('d-none'), false);
        assert.ok(footerStatus.textContent.includes('Copied LINE: maryfeiz'));
    });

    test('Quick Contact Modal pre-tags Alternative payment banner/placeholder and resets topic on Contact', () => {
        const { initQuickContactModal } = require('./main.js');
        assert.strictEqual(typeof initQuickContactModal, 'function');

        const doc = new MockDocument();
        const modal = doc.createElement('div');
        modal.id = 'quickContactModal';

        const topicBanner = doc.createElement('div');
        topicBanner.id = 'quickContactTopicBanner';
        topicBanner.className = 'd-none';

        const form = doc.createElement('form');
        form.id = 'quickContactForm';
        const topicInput = doc.createElement('input');
        topicInput.type = 'hidden';
        topicInput.id = 'quickContactTopic';
        topicInput.name = 'topic';
        topicInput.value = 'general';

        const nameInput = doc.createElement('input');
        nameInput.id = 'quickContactName';
        nameInput.value = 'Alice';

        const messageInput = doc.createElement('textarea');
        messageInput.id = 'quickContactMessage';
        messageInput.dataset.generalPlaceholder = 'General goal placeholder';
        messageInput.dataset.altpayPlaceholder = 'Preferred payment placeholder';

        const errorBox = doc.createElement('div');
        errorBox.id = 'quickContactErrorAlert';
        errorBox.textContent = 'Previous error';

        const successBox = doc.createElement('div');
        successBox.id = 'quickContactSuccessBox';

        form.appendChild(topicInput);
        form.appendChild(nameInput);
        form.appendChild(messageInput);
        modal.appendChild(topicBanner);
        modal.appendChild(errorBox);
        modal.appendChild(successBox);
        modal.appendChild(form);

        const altTrigger = doc.createElement('a');
        altTrigger.className = 'quick-contact-trigger';
        altTrigger.dataset.quickContactTopic = 'alternative_payment';

        const genericTrigger = doc.createElement('a');
        genericTrigger.className = 'quick-contact-trigger';
        genericTrigger.dataset.quickContactTopic = 'general';

        doc.appendChild(altTrigger);
        doc.appendChild(genericTrigger);
        doc.appendChild(modal);

        doc.querySelectorAll = (selector) => {
            if (selector === '[data-quick-contact-topic]') {
                return [altTrigger, genericTrigger];
            }
            return MockDocument.prototype.querySelectorAll.call(doc, selector);
        };
        global.document = doc;

        initQuickContactModal();

        // Click "Prefer another payment method?" -> sets alternative_payment, shows banner, updates placeholder
        altTrigger.dispatchEvent({ type: 'click' });
        assert.strictEqual(topicInput.value, 'alternative_payment');
        assert.strictEqual(topicBanner.classList.contains('d-none'), false);
        assert.strictEqual(messageInput.getAttribute('placeholder'), 'Preferred payment placeholder');

        // Bootstrap show.bs.modal with relatedTarget genericTrigger -> resets back to general & hides banner
        modal.dispatchEvent({ type: 'show.bs.modal', relatedTarget: genericTrigger });
        assert.strictEqual(topicInput.value, 'general');
        assert.strictEqual(topicBanner.classList.contains('d-none'), true);
        assert.strictEqual(messageInput.getAttribute('placeholder'), 'General goal placeholder');
        assert.strictEqual(errorBox.classList.contains('d-none'), true);
        assert.strictEqual(successBox.classList.contains('d-none'), true);
        assert.strictEqual(form.classList.contains('d-none'), false);

        // Close modal -> resets to general
        modal.dispatchEvent({ type: 'hidden.bs.modal' });
        assert.strictEqual(topicInput.value, 'general');
        assert.strictEqual(topicBanner.classList.contains('d-none'), true);
    });

    test('Quick Contact Modal submits asynchronously and renders success or inline errors', async () => {
        const { initQuickContactModal } = require('./main.js');

        const doc = new MockDocument();
        const modal = doc.createElement('div');
        modal.id = 'quickContactModal';

        const form = doc.createElement('form');
        form.id = 'quickContactForm';
        form.action = '/contact/inquiry/';

        const csrfInput = doc.createElement('input');
        csrfInput.name = 'csrfmiddlewaretoken';
        csrfInput.value = 'csrf-test';

        const timingInput = doc.createElement('input');
        timingInput.id = 'quickContactTimingToken';
        timingInput.name = 'timing_token';
        timingInput.value = 'signed-token';

        const hpInput = doc.createElement('input');
        hpInput.id = 'quickContactWebsite';
        hpInput.name = 'website';
        hpInput.value = '';

        const nameInput = doc.createElement('input');
        nameInput.id = 'quickContactName';
        nameInput.name = 'name';
        nameInput.value = 'Alex';

        const contactInput = doc.createElement('input');
        contactInput.id = 'quickContactContact';
        contactInput.name = 'contact';
        contactInput.value = 'alex@example.com';

        const topicSelect = doc.createElement('select');
        topicSelect.id = 'quickContactTopic';
        topicSelect.name = 'topic';
        topicSelect.value = 'alternative_payment';

        const messageInput = doc.createElement('textarea');
        messageInput.id = 'quickContactMessage';
        messageInput.name = 'message';
        messageInput.value = 'Can I pay via Wise?';

        const submitBtn = doc.createElement('button');
        submitBtn.id = 'quickContactSubmitBtn';

        const errorAlert = doc.createElement('div');
        errorAlert.id = 'quickContactErrorAlert';
        errorAlert.className = 'd-none';

        const successBox = doc.createElement('div');
        successBox.id = 'quickContactSuccessBox';
        successBox.className = 'd-none';

        const successMsg = doc.createElement('p');
        successMsg.id = 'quickContactSuccessMsg';
        successBox.appendChild(successMsg);

        const sendAnotherBtn = doc.createElement('button');
        sendAnotherBtn.id = 'quickContactSendAnotherBtn';
        successBox.appendChild(sendAnotherBtn);

        form.appendChild(csrfInput);
        form.appendChild(timingInput);
        form.appendChild(hpInput);
        form.appendChild(nameInput);
        form.appendChild(contactInput);
        form.appendChild(topicSelect);
        form.appendChild(messageInput);
        form.appendChild(submitBtn);
        modal.appendChild(errorAlert);
        modal.appendChild(successBox);
        modal.appendChild(form);
        doc.appendChild(modal);

        const originalFetch = global.fetch;
        let nextResponse = {
            ok: false,
            status: 429,
            json: async () => ({ error: 'rate_limited', message: 'Too many inquiries.' }),
        };
        const fetchCalls = [];
        global.fetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            return nextResponse;
        };

        try {
            global.document = doc;
            initQuickContactModal();

            // 1. Error response shows inline error and keeps form inputs intact
            await form.dispatchEvent({ type: 'submit', preventDefault() {} });
            await new Promise((r) => setTimeout(r, 10));

            assert.strictEqual(fetchCalls.length, 1);
            assert.strictEqual(fetchCalls[0].url, '/contact/inquiry/');
            assert.strictEqual(errorAlert.classList.contains('d-none'), false);
            assert.strictEqual(errorAlert.textContent, 'Too many inquiries.');
            assert.strictEqual(successBox.classList.contains('d-none'), true);
            assert.strictEqual(nameInput.value, 'Alex');

            // 2. Success response hides form, shows confirmation, and clears fields
            nextResponse = {
                ok: true,
                status: 201,
                json: async () => ({ success: true, message: 'Message delivered!' }),
            };
            await form.dispatchEvent({ type: 'submit', preventDefault() {} });
            await new Promise((r) => setTimeout(r, 10));

            assert.strictEqual(errorAlert.classList.contains('d-none'), true);
            assert.strictEqual(form.classList.contains('d-none'), true);
            assert.strictEqual(successBox.classList.contains('d-none'), false);
            assert.strictEqual(successMsg.textContent, 'Message delivered!');
            assert.strictEqual(nameInput.value, '');
            assert.strictEqual(messageInput.value, '');
            assert.strictEqual(timingInput.value, 'signed-token');

            // 3. Clicking Send Another Message restores form
            sendAnotherBtn.dispatchEvent({ type: 'click' });
            assert.strictEqual(successBox.classList.contains('d-none'), true);
            assert.strictEqual(form.classList.contains('d-none'), false);
        } finally {
            global.fetch = originalFetch;
        }
    });
});

describe('First-Party Funnel Analytics (initFunnelAnalytics)', () => {
    test('dispatches landing_view via sendBeacon with CSRF token, utm_source, and external referrer domain', () => {
        const { initFunnelAnalytics } = require('./main.js');
        const doc = new MockDocument();
        doc.cookie = 'csrftoken=csrf-token-123';
        doc.referrer = 'https://l.instagram.com/p/abc?fbclid=xyz';

        const config = doc.createElement('div');
        config.id = 'funnelAnalyticsConfig';
        config.dataset.beaconUrl = '/analytics/event/';
        config.dataset.pageEvent = 'landing_view';
        config.dataset.funnelSkip = 'false';
        doc.appendChild(config);

        const homePill = doc.createElement('a');
        homePill.className = 'next-time-pill';
        homePill.dataset.lessonOption = 'trial';
        doc.appendChild(homePill);

        const beaconCalls = [];
        const originalDocument = global.document;
        const originalWindow = global.window;
        const originalFetch = global.fetch;

        global.document = doc;
        global.window = {
            location: {
                pathname: '/',
                hostname: 'englishwithmary.ir',
                search: '?utm_source=ig_bio&ignored=1',
            },
        };
        const mockNavigator = {
            sendBeacon: (url, body) => {
                beaconCalls.push({ url, body });
                return true;
            },
        };
        global.fetch = async () => {
            throw new Error('fetch should not run when sendBeacon succeeds');
        };

        try {
            initFunnelAnalytics({
                documentRef: doc,
                windowRef: global.window,
                navigatorRef: mockNavigator,
            });
            assert.strictEqual(beaconCalls.length, 1);
            assert.strictEqual(beaconCalls[0].url, '/analytics/event/');
            assert.ok(beaconCalls[0].body instanceof URLSearchParams);
            assert.strictEqual(beaconCalls[0].body.get('csrfmiddlewaretoken'), 'csrf-token-123');
            assert.strictEqual(beaconCalls[0].body.get('event_name'), 'landing_view');
            assert.strictEqual(beaconCalls[0].body.get('utm_source'), 'ig_bio');
            assert.strictEqual(beaconCalls[0].body.get('referrer_domain'), 'l.instagram.com');

            doc.dispatchEvent({ type: 'click', target: homePill });
            assert.strictEqual(beaconCalls.length, 2);
            assert.strictEqual(beaconCalls[1].body.get('event_name'), 'slot_clicked');
            assert.deepStrictEqual(JSON.parse(beaconCalls[1].body.get('metadata')), {
                source: 'home_strip',
                lesson_option: 'trial',
            });
        } finally {
            global.document = originalDocument;
            global.window = originalWindow;
            global.fetch = originalFetch;
        }
    });

    test('falls back to fetch keepalive JSON when sendBeacon fails or is unavailable on slot clicks', async () => {
        const { initFunnelAnalytics } = require('./main.js');
        const doc = new MockDocument();
        doc.cookie = 'csrftoken=csrf-slot-456';
        doc.referrer = 'https://englishwithmary.ir/';

        const config = doc.createElement('div');
        config.id = 'funnelAnalyticsConfig';
        config.dataset.beaconUrl = '/analytics/event/';
        config.dataset.pageEvent = 'availability_preview_view';
        config.dataset.funnelSkip = 'false';
        doc.appendChild(config);

        const dayPicker = doc.createElement('div');
        dayPicker.id = 'dayPicker';
        dayPicker.dataset.selectedLessonOption = 'regular_25';
        const slotLink = doc.createElement('a');
        slotLink.className = 'slot-pill slot-open preview-slot-link';
        dayPicker.appendChild(slotLink);
        doc.appendChild(dayPicker);

        const fetchCalls = [];
        const originalDocument = global.document;
        const originalWindow = global.window;
        const originalFetch = global.fetch;

        global.document = doc;
        global.window = {
            location: {
                pathname: '/book/',
                hostname: 'englishwithmary.ir',
                search: '?utm_source=student@example.com',
            },
        };
        const failingNavigator = {
            sendBeacon: () => false,
        };
        const mockFetch = async (url, opts) => {
            fetchCalls.push({ url, opts });
            return { ok: true, status: 201 };
        };

        try {
            initFunnelAnalytics({
                documentRef: doc,
                windowRef: global.window,
                navigatorRef: failingNavigator,
                fetchRef: mockFetch,
            });
            assert.strictEqual(fetchCalls.length, 1);
            assert.strictEqual(fetchCalls[0].url, '/analytics/event/');
            assert.strictEqual(fetchCalls[0].opts.method, 'POST');
            assert.strictEqual(fetchCalls[0].opts.keepalive, true);
            assert.strictEqual(fetchCalls[0].opts.credentials, 'same-origin');
            assert.strictEqual(fetchCalls[0].opts.headers['X-CSRFToken'], 'csrf-slot-456');
            assert.deepStrictEqual(JSON.parse(fetchCalls[0].opts.body), {
                event_name: 'availability_preview_view',
            });

            doc.dispatchEvent({ type: 'click', target: slotLink });
            assert.strictEqual(fetchCalls.length, 2);
            assert.deepStrictEqual(JSON.parse(fetchCalls[1].opts.body), {
                event_name: 'slot_clicked',
                metadata: {
                    lesson_option: 'regular_25',
                    source: 'availability_preview',
                },
            });
        } finally {
            global.document = originalDocument;
            global.window = originalWindow;
            global.fetch = originalFetch;
        }
    });

    test('skips beacons when funnelSkip is true (teacher session)', () => {
        const { initFunnelAnalytics } = require('./main.js');
        const doc = new MockDocument();
        doc.cookie = 'csrftoken=csrf-teacher-999';

        const config = doc.createElement('div');
        config.id = 'funnelAnalyticsConfig';
        config.dataset.beaconUrl = '/analytics/event/';
        config.dataset.pageEvent = 'landing_view';
        config.dataset.funnelSkip = 'true';
        doc.appendChild(config);

        const pill = doc.createElement('a');
        pill.className = 'next-time-pill';
        pill.dataset.lessonOption = 'trial';
        doc.appendChild(pill);

        const beaconCalls = [];
        const originalDocument = global.document;
        global.document = doc;
        const mockNavigator = {
            sendBeacon: (url, body) => {
                beaconCalls.push({ url, body });
                return true;
            },
        };

        try {
            initFunnelAnalytics({
                documentRef: doc,
                navigatorRef: mockNavigator,
            });
            doc.dispatchEvent({ type: 'click', target: pill });
            assert.strictEqual(beaconCalls.length, 0);
        } finally {
            global.document = originalDocument;
        }
    });
});


