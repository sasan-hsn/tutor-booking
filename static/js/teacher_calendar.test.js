const { test, describe } = require('node:test');
const assert = require('node:assert');

const TeacherCalendar = require('./teacher_calendar.js');

describe('TeacherCalendar Module', () => {
    test('buildCalendarConfig defaults to dayGridMonth on both desktop and mobile with UTC wall-clock settings', () => {
        const desktopCfg = TeacherCalendar.buildCalendarConfig({
            viewportWidth: 1280,
            nowIso: '2026-12-09T22:30:00',
            eventsUrl: '/dashboard/teacher/calendar/events/',
        });
        assert.strictEqual(desktopCfg.initialView, 'dayGridMonth');
        assert.strictEqual(desktopCfg.height, 'auto');
        assert.strictEqual(desktopCfg.dayMaxEvents, 3);
        assert.strictEqual(desktopCfg.fixedWeekCount, false);
        assert.strictEqual(desktopCfg.timeZone, 'UTC');
        assert.strictEqual(desktopCfg.now, '2026-12-09T22:30:00');
        assert.strictEqual(desktopCfg.allDaySlot, false);
        assert.strictEqual(desktopCfg.scrollTime, '08:00:00');
        assert.strictEqual(
            desktopCfg.headerToolbar.right,
            'dayGridMonth,timeGridWeek,timeGridDay,listWeek'
        );

        const mobileCfg = TeacherCalendar.buildCalendarConfig({
            viewportWidth: 390,
            nowIso: '2026-12-09T22:30:00',
            eventsUrl: '/dashboard/teacher/calendar/events/',
        });
        assert.strictEqual(mobileCfg.initialView, 'dayGridMonth');
        assert.strictEqual(mobileCfg.height, 'auto');
    });

    test('buildCalendarConfig keeps grid event times concise to prevent overlapping truncation', () => {
        const cfg = TeacherCalendar.buildCalendarConfig({
            viewportWidth: 1280,
            eventsUrl: '/dashboard/teacher/calendar/events/',
        });
        assert.strictEqual(cfg.slotEventOverlap, false);
        assert.strictEqual(cfg.displayEventEnd, false);
        assert.strictEqual(cfg.eventTimeFormat.hour12, false);
        assert.strictEqual(cfg.views.listWeek.displayEventEnd, true);
    });

    test('buildEventsUrl serializes start, end, checked statuses, and checked student User IDs', () => {
        const mockRoot = {
            querySelectorAll(selector) {
                if (selector === '.status-checkbox:checked') {
                    return [{ value: 'pending' }, { value: 'confirmed' }];
                }
                if (selector === '.student-checkbox:checked') {
                    return [{ value: '42' }, { value: '99' }];
                }
                return [];
            },
        };

        const url = TeacherCalendar.buildEventsUrl('/dashboard/teacher/calendar/events/', {
            startStr: '2026-12-07T00:00:00Z',
            endStr: '2026-12-14T00:00:00Z',
        }, mockRoot);

        const parsed = new URL(url, 'http://localhost');
        assert.strictEqual(parsed.pathname, '/dashboard/teacher/calendar/events/');
        assert.strictEqual(parsed.searchParams.get('start'), '2026-12-07T00:00:00Z');
        assert.strictEqual(parsed.searchParams.get('end'), '2026-12-14T00:00:00Z');
        assert.strictEqual(parsed.searchParams.get('statuses'), 'pending,confirmed');
        assert.strictEqual(parsed.searchParams.get('students'), '42,99');
        assert.strictEqual(parsed.searchParams.get('show_availability'), null);
    });

    test('buildEventsUrl serializes show_availability=0 when availability checkbox is unchecked', () => {
        const mockRoot = {
            querySelectorAll(selector) {
                if (selector === '.availability-checkbox') {
                    return [{ checked: false }];
                }
                return [];
            },
        };

        const url = TeacherCalendar.buildEventsUrl('/dashboard/teacher/calendar/events/', {
            startStr: '2026-12-07T00:00:00Z',
            endStr: '2026-12-14T00:00:00Z',
        }, mockRoot);

        const parsed = new URL(url, 'http://localhost');
        assert.strictEqual(parsed.searchParams.get('show_availability'), '0');
    });

    test('computeSmartScrollTime centers on 1h before earliest event or availability, defaulting to 08:00:00', () => {
        assert.strictEqual(TeacherCalendar.computeSmartScrollTime([]), '08:00:00');
        assert.strictEqual(
            TeacherCalendar.computeSmartScrollTime([
                { start: '2026-12-07T16:30:00', display: 'background' },
                { start: '2026-12-07T18:00:00' },
            ]),
            '15:30:00'
        );
        assert.strictEqual(
            TeacherCalendar.computeSmartScrollTime([
                { start: '2026-12-07T06:45:00' },
            ]),
            '05:30:00'
        );
        assert.strictEqual(
            TeacherCalendar.computeSmartScrollTime([
                { start: '2026-12-07T00:20:00' },
            ]),
            '00:00:00'
        );
    });

    test('openLessonDetailForEvent ignores background events and loads booking detail modal on click', async () => {
        let fetchedUrl = null;
        let modalShown = false;
        const modalBody = { innerHTML: '' };
        const modalEl = {
            dataset: { url: '/dashboard/teacher/lesson/0/' },
        };
        const mockBootstrap = {
            Modal: {
                getOrCreateInstance(el) {
                    assert.strictEqual(el, modalEl);
                    return {
                        show() {
                            modalShown = true;
                        },
                    };
                },
            },
        };
        const mockFetch = async (url) => {
            fetchedUrl = url;
            return {
                ok: true,
                text: async () => '<div class="lesson-detail">Lesson #77</div>',
            };
        };

        // Background event should be ignored
        const bgResult = await TeacherCalendar.openLessonDetailForEvent(
            { event: { display: 'background', extendedProps: { kind: 'availability' } } },
            { modalEl, modalBody, bootstrapLib: mockBootstrap, fetchFn: mockFetch }
        );
        assert.strictEqual(bgResult, false);
        assert.strictEqual(modalShown, false);
        assert.strictEqual(fetchedUrl, null);

        // Booking event should open modal and fetch detail HTML
        const bookingResult = await TeacherCalendar.openLessonDetailForEvent(
            { event: { display: 'auto', extendedProps: { bookingId: 77 } } },
            { modalEl, modalBody, bootstrapLib: mockBootstrap, fetchFn: mockFetch }
        );
        assert.strictEqual(bookingResult, true);
        assert.strictEqual(modalShown, true);
        assert.strictEqual(fetchedUrl, '/dashboard/teacher/lesson/77/');
        assert.strictEqual(modalBody.innerHTML, '<div class="lesson-detail">Lesson #77</div>');
    });

    test('initTeacherCalendar initializes FullCalendar, handles datesSet without errors, and refetches on filter change', async () => {
        const listeners = {};
        const optionsSet = [];
        let rendered = false;
        let refetched = false;

        const calendarEl = {
            dataset: {
                eventsUrl: '/dashboard/teacher/calendar/events/',
                nowIso: '2026-12-10T12:00:00',
            },
        };

        const prevDocument = global.document;
        const prevWindow = global.window;
        const prevFullCalendar = global.FullCalendar;

        try {
            global.window = { innerWidth: 1280, innerHeight: 900 };
            global.document = {
                getElementById(id) {
                    return id === 'teacherFullCalendar' ? calendarEl : null;
                },
                addEventListener(evt, fn) {
                    listeners[evt] = fn;
                },
                querySelectorAll() {
                    return [];
                },
            };
            global.FullCalendar = {
                Calendar: function (el, cfg) {
                    assert.strictEqual(el, calendarEl);
                    const callbacks = {};
                    return {
                        setOption(k, v) {
                            callbacks[k] = v;
                            optionsSet.push([k, v]);
                        },
                        changeView() {},
                        refetchEvents() {
                            refetched = true;
                        },
                        render() {
                            rendered = true;
                            if (callbacks.datesSet) {
                                callbacks.datesSet({ view: { type: 'timeGridWeek' } });
                                callbacks.datesSet({ view: { type: 'dayGridMonth' } });
                            }
                        },
                    };
                },
            };

            const cal = TeacherCalendar.initTeacherCalendar();
            assert.notStrictEqual(cal, null);
            assert.strictEqual(rendered, true);

            // Wait one tick for deferred setOption('height', 'auto')
            await new Promise((resolve) => setTimeout(resolve, 10));
            assert.ok(optionsSet.some(([k, v]) => k === 'height' && v === 'auto'));

            // Trigger status checkbox change
            listeners.change({
                target: {
                    matches(sel) {
                        return sel === '.status-checkbox';
                    },
                },
            });
            assert.strictEqual(refetched, true);

            // Trigger availability checkbox change
            refetched = false;
            listeners.change({
                target: {
                    matches(sel) {
                        return sel === '.availability-checkbox';
                    },
                },
            });
            assert.strictEqual(refetched, true);

            // Trigger availability:updated event from #scheduleModal
            refetched = false;
            assert.strictEqual(typeof listeners['availability:updated'], 'function');
            listeners['availability:updated']({ detail: { source: 'regular' } });
            assert.strictEqual(refetched, true);
        } finally {
            global.document = prevDocument;
            global.window = prevWindow;
            global.FullCalendar = prevFullCalendar;
        }
    });

    test('initTeacherCalendar renders mobile dayGridMonth Selected-Day Agenda, handles day taps, and opens modal', async () => {
        const optionsSet = [];
        const calendarListeners = {};
        const agendaListeners = {};
        let modalLoadedArgs = null;

        function makeDayCell(dateStr) {
            const set = new Set();
            return {
                dataset: { date: dateStr },
                classList: {
                    add: (...n) => n.forEach(c => set.add(c)),
                    remove: (...n) => n.forEach(c => set.delete(c)),
                    contains: (c) => set.has(c),
                    toggle: (c, force) => {
                        const add = force !== undefined ? Boolean(force) : !set.has(c);
                        if (add) set.add(c);
                        else set.delete(c);
                    },
                },
            };
        }

        const day10Cell = makeDayCell('2026-12-10');
        const day12Cell = makeDayCell('2026-12-12');

        const calendarEl = {
            dataset: {
                eventsUrl: '/dashboard/teacher/calendar/events/',
                nowIso: '2026-12-10T12:00:00',
            },
            addEventListener(evt, fn) {
                calendarListeners[evt] = fn;
            },
            querySelectorAll(sel) {
                if (sel === '.fc-daygrid-day[data-date]') {
                    return [day10Cell, day12Cell];
                }
                return [];
            },
        };

        function makeMockEl(tag) {
            const cls = new Set();
            const el = {
                tagName: tag.toUpperCase(),
                dataset: {},
                children: [],
                _className: '',
                get className() { return this._className; },
                set className(v) {
                    this._className = v || '';
                    cls.clear();
                    this._className.split(/\s+/).filter(Boolean).forEach(n => cls.add(n));
                },
                _textContent: '',
                get textContent() { return this._textContent; },
                set textContent(v) { this._textContent = v; },
                attributes: {},
                classList: {
                    add: (...names) => names.forEach(n => cls.add(n)),
                    remove: (...names) => names.forEach(n => cls.delete(n)),
                    contains: (n) => cls.has(n),
                    toggle: (n, force) => {
                        const add = force !== undefined ? Boolean(force) : !cls.has(n);
                        if (add) cls.add(n);
                        else cls.delete(n);
                    },
                },
                setAttribute(k, v) { this.attributes[k] = v; },
                appendChild(child) { this.children.push(child); return child; },
                querySelectorAll(sel) {
                    const out = [];
                    const walk = (node) => {
                        (node.children || []).forEach((ch) => {
                            if (sel.startsWith('.') && ch.classList.contains(sel.slice(1))) out.push(ch);
                            walk(ch);
                        });
                    };
                    walk(this);
                    return out;
                },
            };
            return el;
        }

        const agendaEl = makeMockEl('div');
        agendaEl.id = 'teacherMobileCalendarAgenda';
        agendaEl.classList.add('d-none');
        agendaEl.addEventListener = (evt, fn) => {
            agendaListeners[evt] = fn;
        };
        Object.defineProperty(agendaEl, 'innerHTML', {
            get() { return ''; },
            set(v) { if (!v) agendaEl.children = []; },
        });

        const modalEl = { id: 'lessonDetailModal', dataset: { url: '/dashboard/teacher/lesson/0/' } };
        const modalBody = { id: 'lessonDetailModalBody', innerHTML: '' };

        const prevDocument = global.document;
        const prevWindow = global.window;
        const prevFullCalendar = global.FullCalendar;
        const prevBootstrap = global.bootstrap;
        const prevFetch = global.fetch;

        try {
            global.window = {
                innerWidth: 400,
                innerHeight: 844,
                loadLessonDetailModal: (url, mEl, mBody, mInst) => {
                    modalLoadedArgs = { url, mEl, mBody, mInst };
                },
            };
            global.bootstrap = {
                Modal: {
                    getOrCreateInstance: (el) => ({ _el: el, show() {} }),
                },
            };
            global.fetch = async () => ({
                ok: true,
                json: async () => ([
                    {
                        id: 'avail-1',
                        start: '2026-12-10T09:00:00',
                        end: '2026-12-10T12:00:00',
                        display: 'background',
                        extendedProps: { kind: 'availability' },
                    },
                    {
                        id: 'booking-51',
                        title: 'Alice Student',
                        start: '2026-12-10T11:35:00',
                        end: '2026-12-10T12:25:00',
                        extendedProps: {
                            bookingId: 51,
                            status: 'confirmed',
                            statusLabel: 'Confirmed',
                            studentName: 'Alice Student',
                            lessonTypeLabel: 'Regular Lesson',
                            durationMinutes: 50,
                            isLive: true,
                        },
                    },
                    {
                        id: 'booking-52',
                        title: 'Bob Student',
                        start: '2026-12-12T15:00:00',
                        end: '2026-12-12T15:25:00',
                        extendedProps: {
                            bookingId: 52,
                            status: 'pending',
                            statusLabel: 'Pending',
                            studentName: 'Bob Student',
                            lessonTypeLabel: 'Trial Lesson',
                            durationMinutes: 25,
                            isLive: false,
                        },
                    },
                ]),
            });
            global.document = {
                createElement: makeMockEl,
                getElementById(id) {
                    if (id === 'teacherFullCalendar') return calendarEl;
                    if (id === 'teacherMobileCalendarAgenda') return agendaEl;
                    if (id === 'lessonDetailModal') return modalEl;
                    if (id === 'lessonDetailModalBody') return modalBody;
                    return null;
                },
                addEventListener() {},
                querySelectorAll() {
                    return [];
                },
            };
            global.FullCalendar = {
                Calendar: function (_el, cfg) {
                    const callbacks = {};
                    const instance = {
                        view: { type: 'dayGridMonth', currentStart: new Date('2026-12-01T00:00:00Z') },
                        setOption(k, v) {
                            callbacks[k] = v;
                            optionsSet.push([k, v]);
                        },
                        changeView(viewName) {
                            instance.view.type = viewName;
                            if (callbacks.datesSet) callbacks.datesSet({ view: instance.view });
                        },
                        scrollToTime() {},
                        refetchEvents() {},
                        render() {
                            if (callbacks.datesSet) {
                                callbacks.datesSet({ view: instance.view });
                            }
                            if (cfg.events) {
                                cfg.events(
                                    { startStr: '2026-11-30T00:00:00Z', endStr: '2027-01-04T00:00:00Z' },
                                    () => {},
                                    () => {}
                                );
                            }
                        },
                    };
                    return instance;
                },
            };

            const cal = TeacherCalendar.initTeacherCalendar();
            await new Promise((resolve) => setTimeout(resolve, 15));

            // Today (Dec 10) is auto-selected and highlighted; agenda is visible with booking #51
            assert.strictEqual(agendaEl.classList.contains('d-none'), false);
            assert.strictEqual(day10Cell.classList.contains('fc-day-selected'), true);
            assert.strictEqual(day12Cell.classList.contains('fc-day-selected'), false);
            const dec10Cards = agendaEl.querySelectorAll('.calendar-agenda-card');
            assert.strictEqual(dec10Cards.length, 1);
            assert.strictEqual(dec10Cards[0].dataset.bookingId, '51');
            assert.strictEqual(dec10Cards[0].dataset.isLive, 'true');

            // Tapping anywhere on Dec 12 cell selects Dec 12 and renders booking #52
            calendarListeners.click({
                target: {
                    closest(sel) {
                        if (sel === '.fc-daygrid-day') return day12Cell;
                        return null;
                    },
                },
            });
            assert.strictEqual(day12Cell.classList.contains('fc-day-selected'), true);
            assert.strictEqual(day10Cell.classList.contains('fc-day-selected'), false);
            const dec12Cards = agendaEl.querySelectorAll('.calendar-agenda-card');
            assert.strictEqual(dec12Cards.length, 1);
            assert.strictEqual(dec12Cards[0].dataset.bookingId, '52');

            // Tapping agenda card opens #lessonDetailModal via shared loadLessonDetailModal
            agendaListeners.click({
                target: {
                    closest(sel) {
                        if (sel === '.calendar-agenda-card') return dec12Cards[0];
                        return null;
                    },
                },
            });
            assert.strictEqual(modalLoadedArgs.url, '/dashboard/teacher/lesson/52/');
            assert.strictEqual(modalLoadedArgs.mEl, modalEl);
            assert.strictEqual(modalLoadedArgs.mBody, modalBody);

            // Switching to listWeek hides the mobile month agenda container
            cal.changeView('listWeek');
            assert.strictEqual(agendaEl.classList.contains('d-none'), true);

            // Switching to timeGridDay keeps agenda hidden and applies bounded scrollable height
            cal.changeView('timeGridDay');
            await new Promise((resolve) => setTimeout(resolve, 10));
            assert.strictEqual(agendaEl.classList.contains('d-none'), true);
            assert.strictEqual(
                optionsSet.some(([k, v]) => k === 'height' && typeof v === 'number' && v >= 460),
                true
            );
        } finally {
            global.document = prevDocument;
            global.window = prevWindow;
            global.FullCalendar = prevFullCalendar;
            global.bootstrap = prevBootstrap;
            global.fetch = prevFetch;
        }
    });

    test('initTeacherCalendar dismisses open .fc-more-popover when resizing from desktop to mobile', () => {
        const callbacks = {};
        let closeClicked = false;
        let fallbackRemoved = false;

        const popoverWithClose = {
            querySelector(sel) {
                if (sel === '.fc-popover-close') {
                    return {
                        click() {
                            closeClicked = true;
                        },
                    };
                }
                return null;
            },
            remove() {},
        };

        const popoverWithoutClose = {
            querySelector() {
                return null;
            },
            remove() {
                fallbackRemoved = true;
            },
        };

        const calendarEl = {
            dataset: {
                eventsUrl: '/dashboard/teacher/calendar/events/',
                nowIso: '2026-12-18T10:00:00',
            },
            querySelectorAll(sel) {
                if (sel === '.fc-more-popover') {
                    return [popoverWithClose, popoverWithoutClose];
                }
                return [];
            },
        };

        const prevDocument = global.document;
        const prevWindow = global.window;
        const prevFullCalendar = global.FullCalendar;

        try {
            global.window = { innerWidth: 1280, innerHeight: 900 };
            global.document = {
                getElementById(id) {
                    return id === 'teacherFullCalendar' ? calendarEl : null;
                },
                addEventListener() {},
                querySelectorAll() {
                    return [];
                },
            };
            global.FullCalendar = {
                Calendar: function () {
                    return {
                        view: { type: 'dayGridMonth', currentStart: new Date('2026-12-01T00:00:00Z') },
                        setOption(k, v) {
                            callbacks[k] = v;
                        },
                        changeView() {},
                        refetchEvents() {},
                        render() {},
                    };
                },
            };

            TeacherCalendar.initTeacherCalendar();

            // Desktop resize keeps popover intact
            callbacks.windowResize({ view: { type: 'dayGridMonth' } });
            assert.strictEqual(closeClicked, false);
            assert.strictEqual(fallbackRemoved, false);

            // Resize down to mobile (390px) dismisses open popovers
            global.window.innerWidth = 390;
            callbacks.windowResize({ view: { type: 'dayGridMonth' } });
            assert.strictEqual(closeClicked, true);
            assert.strictEqual(fallbackRemoved, true);
        } finally {
            global.document = prevDocument;
            global.window = prevWindow;
            global.FullCalendar = prevFullCalendar;
        }
    });
});
