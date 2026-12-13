(function (root, factory) {
    if (typeof define === 'function' && define.amd) {
        define([], factory);
    } else if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        root.TeacherCalendar = factory();
    }
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    function buildEventsUrl(baseUrl, fetchInfo, rootEl) {
        const doc = rootEl || (typeof document !== 'undefined' ? document : null);
        const statuses = doc
            ? Array.from(doc.querySelectorAll('.status-checkbox:checked')).map(cb => cb.value)
            : [];
        const students = doc
            ? Array.from(doc.querySelectorAll('.student-checkbox:checked')).map(cb => cb.value)
            : [];

        const params = new URLSearchParams();
        if (fetchInfo && fetchInfo.startStr) {
            params.set('start', fetchInfo.startStr);
        }
        if (fetchInfo && fetchInfo.endStr) {
            params.set('end', fetchInfo.endStr);
        }
        params.set('statuses', statuses.join(','));
        if (students.length > 0) {
            params.set('students', students.join(','));
        }

        const sep = baseUrl.includes('?') ? '&' : '?';
        return `${baseUrl}${sep}${params.toString()}`;
    }

    async function openLessonDetailForEvent(clickInfo, deps = {}) {
        const event = clickInfo && clickInfo.event;
        if (!event || event.display === 'background') {
            return false;
        }
        const bookingId = event.extendedProps && event.extendedProps.bookingId;
        if (!bookingId) {
            return false;
        }

        const doc = deps.document || (typeof document !== 'undefined' ? document : null);
        const modalEl = deps.modalEl || (doc ? doc.getElementById('lessonDetailModal') : null);
        const modalBody = deps.modalBody || (doc ? doc.getElementById('lessonDetailModalBody') : null);
        const bootstrapLib = deps.bootstrapLib || (typeof bootstrap !== 'undefined' ? bootstrap : null);
        const fetchFn = deps.fetchFn || (typeof fetch !== 'undefined' ? fetch : null);

        if (!modalEl || !modalBody || !bootstrapLib || !fetchFn) {
            return false;
        }

        const urlTemplate = modalEl.dataset.url || '';
        const detailUrl = urlTemplate.replace('/0/', `/${bookingId}/`);

        modalBody.innerHTML = '<p class="text-muted text-center py-3">Loading...</p>';
        const modalInstance = bootstrapLib.Modal.getOrCreateInstance(modalEl);
        modalInstance.show();

        try {
            const res = await fetchFn(detailUrl);
            const html = await res.text();
            modalBody.innerHTML = html;
        } catch (e) {
            modalBody.innerHTML = '<p class="text-danger text-center py-3">Something went wrong. Please try again.</p>';
        }
        return true;
    }

    function getDesktopCalendarHeight() {
        return typeof window !== 'undefined' && typeof window.innerHeight === 'number'
            ? Math.max(460, Math.min(640, window.innerHeight - 240))
            : 600;
    }

    function buildCalendarConfig(options = {}) {
        const width = typeof options.viewportWidth === 'number'
            ? options.viewportWidth
            : (typeof window !== 'undefined' ? window.innerWidth : 1024);
        const isMobile = width < 768;
        const desktopHeight = getDesktopCalendarHeight();

        const config = {
            initialView: isMobile ? 'listWeek' : 'timeGridWeek',
            timeZone: 'UTC',
            now: options.nowIso || undefined,
            nowIndicator: true,
            allDaySlot: false,
            scrollTime: '08:00:00',
            firstDay: 1,
            dayMaxEvents: 3,
            fixedWeekCount: false,
            height: isMobile ? 'auto' : desktopHeight,
            expandRows: true,
            slotEventOverlap: false,
            displayEventEnd: false,
            eventTimeFormat: {
                hour: '2-digit',
                minute: '2-digit',
                hour12: false,
            },
            views: {
                listWeek: {
                    displayEventEnd: true,
                },
            },
            headerToolbar: {
                left: 'prev,next today',
                center: 'title',
                right: 'dayGridMonth,timeGridWeek,timeGridDay,listWeek',
            },
            buttonText: {
                today: 'Today',
                month: 'Month',
                week: 'Week',
                day: 'Day',
                list: 'List',
            },
        };

        if (options.eventsUrl) {
            const fetchFn = options.fetchFn || (typeof fetch !== 'undefined' ? fetch : null);
            const filterRoot = options.filterRoot || null;
            config.events = function (fetchInfo, successCallback, failureCallback) {
                if (!fetchFn) {
                    successCallback([]);
                    return;
                }
                const url = buildEventsUrl(options.eventsUrl, fetchInfo, filterRoot);
                fetchFn(url, { headers: { Accept: 'application/json' } })
                    .then((res) => {
                        if (!res.ok) throw new Error('Failed to load calendar events');
                        return res.json();
                    })
                    .then((data) => successCallback(data))
                    .catch((err) => {
                        if (typeof failureCallback === 'function') {
                            failureCallback(err);
                        }
                    });
            };
        }

        if (typeof options.onEventClick === 'function') {
            config.eventClick = options.onEventClick;
        } else {
            config.eventClick = function (info) {
                openLessonDetailForEvent(info);
            };
        }

        return config;
    }

    function initTeacherCalendar() {
        if (typeof document === 'undefined' || typeof FullCalendar === 'undefined') {
            return null;
        }
        const calendarEl = document.getElementById('teacherFullCalendar');
        if (!calendarEl) {
            return null;
        }

        const eventsUrl = calendarEl.dataset.eventsUrl;
        const nowIso = calendarEl.dataset.nowIso;

        const config = buildCalendarConfig({
            eventsUrl,
            nowIso,
            filterRoot: document,
        });

        const calendar = new FullCalendar.Calendar(calendarEl, config);
        let currentHeight = config.height;

        calendar.setOption('datesSet', function (info) {
            const mobile = (typeof window !== 'undefined' ? window.innerWidth : 1024) < 768;
            const viewType = info && info.view ? info.view.type : '';
            const useAutoHeight = mobile || viewType === 'dayGridMonth' || viewType === 'listWeek';
            const targetHeight = useAutoHeight ? 'auto' : getDesktopCalendarHeight();
            if (targetHeight !== currentHeight) {
                currentHeight = targetHeight;
                setTimeout(function () {
                    calendar.setOption('height', targetHeight);
                }, 0);
            }
        });
        calendar.setOption('windowResize', function (arg) {
            const mobile = (typeof window !== 'undefined' ? window.innerWidth : 1024) < 768;
            const targetView = mobile ? 'listWeek' : 'timeGridWeek';
            if (arg && arg.view && arg.view.type !== targetView) {
                if (arg.view.type === 'timeGridWeek' || arg.view.type === 'listWeek') {
                    calendar.changeView(targetView);
                }
            }
        });
        calendar.render();

        document.addEventListener('change', (e) => {
            if (e.target.matches('.status-checkbox') || e.target.matches('.student-checkbox')) {
                calendar.refetchEvents();
            }
        });

        return calendar;
    }

    if (typeof document !== 'undefined') {
        document.addEventListener('DOMContentLoaded', initTeacherCalendar);
    }

    return {
        buildCalendarConfig,
        buildEventsUrl,
        openLessonDetailForEvent,
        initTeacherCalendar,
    };
}));
