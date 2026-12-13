const { test, describe } = require('node:test');
const assert = require('node:assert');

const TeacherCalendar = require('./teacher_calendar.js');

describe('TeacherCalendar Module', () => {
    test('buildCalendarConfig uses timeGridWeek on desktop and listWeek on mobile with UTC wall-clock settings', () => {
        const desktopCfg = TeacherCalendar.buildCalendarConfig({
            viewportWidth: 1280,
            nowIso: '2026-12-09T22:30:00',
            eventsUrl: '/dashboard/teacher/calendar/events/',
        });
        assert.strictEqual(desktopCfg.initialView, 'timeGridWeek');
        assert.strictEqual(desktopCfg.height, 600);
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
        assert.strictEqual(mobileCfg.initialView, 'listWeek');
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
        } finally {
            global.document = prevDocument;
            global.window = prevWindow;
            global.FullCalendar = prevFullCalendar;
        }
    });

    test('initTeacherCalendar switches mobile dayGridMonth day tap to timeGridDay and bounds timeGrid height', async () => {
        const optionsSet = [];
        const viewChanges = [];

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
            global.window = { innerWidth: 390, innerHeight: 844 };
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
                Calendar: function (_el, _cfg) {
                    const callbacks = {};
                    return {
                        view: { type: 'timeGridDay' },
                        setOption(k, v) {
                            callbacks[k] = v;
                            optionsSet.push([k, v]);
                        },
                        changeView(viewName, dateStr) {
                            viewChanges.push([viewName, dateStr]);
                        },
                        scrollToTime() {},
                        refetchEvents() {},
                        render() {
                            if (callbacks.datesSet) {
                                callbacks.datesSet({ view: { type: 'timeGridDay' } });
                            }
                            if (callbacks.dateClick) {
                                callbacks.dateClick({
                                    dateStr: '2026-12-14',
                                    view: { type: 'dayGridMonth' },
                                });
                            }
                        },
                    };
                },
            };

            TeacherCalendar.initTeacherCalendar();
            await new Promise((resolve) => setTimeout(resolve, 10));

            // Even on mobile, timeGridDay uses a bounded scrollable height (not 'auto')
            assert.strictEqual(
                optionsSet.some(([k, v]) => k === 'height' && typeof v === 'number' && v >= 460),
                true
            );
            assert.deepStrictEqual(viewChanges, [['timeGridDay', '2026-12-14']]);
        } finally {
            global.document = prevDocument;
            global.window = prevWindow;
            global.FullCalendar = prevFullCalendar;
        }
    });
});
