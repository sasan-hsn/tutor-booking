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
        this.innerHTML = '';
        this._textContent = '';
        this.eventListeners = {};
        this.onclick = null;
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

