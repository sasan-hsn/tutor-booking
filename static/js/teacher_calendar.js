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
        const availCheckboxes = doc
            ? Array.from(doc.querySelectorAll('.availability-checkbox'))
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
        if (availCheckboxes.length > 0 && !availCheckboxes.some(cb => cb.checked)) {
            params.set('show_availability', '0');
        }

        const sep = baseUrl.includes('?') ? '&' : '?';
        return `${baseUrl}${sep}${params.toString()}`;
    }

    function computeSmartScrollTime(events, defaultScrollTime = '08:00:00') {
        if (!Array.isArray(events) || events.length === 0) {
            return defaultScrollTime;
        }
        let minMinutes = null;
        events.forEach((evt) => {
            if (!evt || typeof evt.start !== 'string') return;
            const timePart = evt.start.split('T')[1];
            if (!timePart) return;
            const parts = timePart.split(':');
            const hh = Number(parts[0]);
            const mm = Number(parts[1] || 0);
            if (!Number.isFinite(hh) || !Number.isFinite(mm)) return;
            const totalMinutes = hh * 60 + mm;
            if (minMinutes === null || totalMinutes < minMinutes) {
                minMinutes = totalMinutes;
            }
        });
        if (minMinutes === null) {
            return defaultScrollTime;
        }
        const shifted = Math.max(0, minMinutes - 60);
        const snapped = Math.floor(shifted / 30) * 30;
        const hours = String(Math.floor(snapped / 60)).padStart(2, '0');
        const mins = String(snapped % 60).padStart(2, '0');
        return `${hours}:${mins}:00`;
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

    function getTimeGridHeight() {
        if (typeof window === 'undefined' || typeof window.innerHeight !== 'number') {
            return 600;
        }
        const isMobile = typeof window.innerWidth === 'number' && window.innerWidth < 768;
        if (isMobile) {
            return Math.max(460, Math.min(620, window.innerHeight - 240));
        }
        return Math.max(560, Math.min(760, window.innerHeight - 230));
    }

    function buildCalendarConfig(options = {}) {
        const width = typeof options.viewportWidth === 'number'
            ? options.viewportWidth
            : (typeof window !== 'undefined' ? window.innerWidth : 1024);
        const isMobile = width < 768;
        const timeGridHeight = getTimeGridHeight();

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
            height: isMobile ? 'auto' : timeGridHeight,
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
                    .then((data) => {
                        if (typeof options.onEventsLoaded === 'function') {
                            options.onEventsLoaded(data, fetchInfo);
                        }
                        successCallback(data);
                    })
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
        let calendar = null;
        let lastScrolledRangeKey = null;

        const config = buildCalendarConfig({
            eventsUrl,
            nowIso,
            filterRoot: document,
            onEventsLoaded(data, fetchInfo) {
                if (!calendar || !calendar.view || !calendar.view.type.startsWith('timeGrid')) {
                    return;
                }
                const rangeKey = `${calendar.view.type}|${fetchInfo.startStr || ''}|${fetchInfo.endStr || ''}`;
                if (rangeKey === lastScrolledRangeKey) {
                    return;
                }
                lastScrolledRangeKey = rangeKey;
                const smartScroll = computeSmartScrollTime(data);
                setTimeout(function () {
                    calendar.setOption('scrollTime', smartScroll);
                    if (typeof calendar.scrollToTime === 'function') {
                        calendar.scrollToTime(smartScroll);
                    }
                }, 0);
            },
            onEventClick(info) {
                const mobile = (typeof window !== 'undefined' ? window.innerWidth : 1024) < 768;
                if (mobile && info && info.view && info.view.type === 'dayGridMonth' && info.event && info.event.startStr) {
                    calendar.changeView('timeGridDay', info.event.startStr.slice(0, 10));
                    return;
                }
                openLessonDetailForEvent(info);
            },
        });

        calendar = new FullCalendar.Calendar(calendarEl, config);
        let currentHeight = config.height;

        calendar.setOption('datesSet', function (info) {
            const viewType = info && info.view ? info.view.type : '';
            const useAutoHeight = viewType === 'dayGridMonth' || viewType === 'listWeek';
            const targetHeight = useAutoHeight ? 'auto' : getTimeGridHeight();
            if (targetHeight !== currentHeight) {
                currentHeight = targetHeight;
                setTimeout(function () {
                    calendar.setOption('height', targetHeight);
                }, 0);
            }
        });
        calendar.setOption('dateClick', function (info) {
            const mobile = (typeof window !== 'undefined' ? window.innerWidth : 1024) < 768;
            if (mobile && info && info.view && info.view.type === 'dayGridMonth' && info.dateStr) {
                calendar.changeView('timeGridDay', info.dateStr);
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
            if (
                e.target.matches('.status-checkbox')
                || e.target.matches('.student-checkbox')
                || e.target.matches('.availability-checkbox')
            ) {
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
        computeSmartScrollTime,
        openLessonDetailForEvent,
        initTeacherCalendar,
    };
}));
