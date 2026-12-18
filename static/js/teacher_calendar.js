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

    function pickInitialTeacherMonthDate(events, monthPrefix, todayDateStr) {
        if (todayDateStr && (!monthPrefix || todayDateStr.startsWith(monthPrefix))) {
            return todayDateStr;
        }
        const bookingEvents = (Array.isArray(events) ? events : [])
            .filter((evt) => evt && evt.display !== 'background' && evt.extendedProps && evt.extendedProps.bookingId && typeof evt.start === 'string')
            .sort((a, b) => a.start.localeCompare(b.start));
        const inMonth = bookingEvents.find((evt) => !monthPrefix || evt.start.slice(0, 7) === monthPrefix);
        if (inMonth) {
            return inMonth.start.slice(0, 10);
        }
        if (monthPrefix) {
            return `${monthPrefix}-01`;
        }
        return todayDateStr || null;
    }

    function formatAgendaDateLabel(dateStr) {
        if (!dateStr) return '';
        const parts = dateStr.split('-').map(Number);
        if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) {
            return dateStr;
        }
        const utcDate = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
        return utcDate.toLocaleDateString('en-US', {
            weekday: 'short',
            month: 'short',
            day: 'numeric',
            year: 'numeric',
            timeZone: 'UTC',
        });
    }

    function openLessonDetailById(bookingId, deps = {}) {
        if (!bookingId) return false;
        const doc = deps.document || (typeof document !== 'undefined' ? document : null);
        const modalEl = deps.modalEl || (doc ? doc.getElementById('lessonDetailModal') : null);
        const modalBody = deps.modalBody || (doc ? doc.getElementById('lessonDetailModalBody') : null);
        const bootstrapLib = deps.bootstrapLib || (typeof bootstrap !== 'undefined' ? bootstrap : null);
        const fetchFn = deps.fetchFn || (typeof fetch !== 'undefined' ? fetch : null);
        const win = deps.window || (typeof window !== 'undefined' ? window : null);

        if (!modalEl || !modalBody || !bootstrapLib) {
            return false;
        }

        const urlTemplate = modalEl.dataset.url || '';
        const detailUrl = urlTemplate.replace('/0/', `/${bookingId}/`);
        const modalInstance = bootstrapLib.Modal.getOrCreateInstance(modalEl);

        const sharedLoader = deps.loadLessonDetailModal || (win && win.loadLessonDetailModal);
        if (typeof sharedLoader === 'function') {
            sharedLoader(detailUrl, modalEl, modalBody, modalInstance);
            return true;
        }

        if (!fetchFn) return false;
        modalBody.innerHTML = '<p class="text-muted text-center py-3">Loading...</p>';
        modalInstance.show();

        fetchFn(detailUrl)
            .then((res) => res.text())
            .then((html) => {
                modalBody.innerHTML = html;
            })
            .catch(() => {
                modalBody.innerHTML = '<p class="text-danger text-center py-3">Something went wrong. Please try again.</p>';
            });
        return true;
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

        const config = {
            initialView: 'dayGridMonth',
            timeZone: 'UTC',
            now: options.nowIso || undefined,
            nowIndicator: true,
            allDaySlot: false,
            scrollTime: '08:00:00',
            firstDay: 1,
            dayMaxEvents: 3,
            fixedWeekCount: false,
            height: 'auto',
            expandRows: true,
            slotEventOverlap: false,
            displayEventEnd: false,
            eventTimeFormat: {
                hour: '2-digit',
                minute: '2-digit',
                hour12: false,
            },
            views: {
                dayGridMonth: {
                    dayMaxEvents: isMobile ? 4 : 3,
                },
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

        const agendaEl = document.getElementById('teacherMobileCalendarAgenda');
        const eventsUrl = calendarEl.dataset.eventsUrl;
        const nowIso = calendarEl.dataset.nowIso;
        const todayDateStr = (nowIso || '').slice(0, 10);
        let calendar = null;
        let lastScrolledRangeKey = null;
        let latestEvents = [];
        let selectedMobileDate = null;
        let lastAgendaMonthPrefix = null;

        function getCurrentMonthPrefix() {
            if (calendar && calendar.view && calendar.view.currentStart) {
                return calendar.view.currentStart.toISOString().slice(0, 7);
            }
            return todayDateStr ? todayDateStr.slice(0, 7) : '';
        }

        function dismissOpenMorePopovers() {
            if (typeof calendarEl.querySelectorAll !== 'function') return;
            const popovers = Array.from(calendarEl.querySelectorAll('.fc-more-popover'));
            popovers.forEach((popover) => {
                const closeBtn = typeof popover.querySelector === 'function'
                    ? popover.querySelector('.fc-popover-close')
                    : null;
                if (closeBtn && typeof closeBtn.click === 'function') {
                    closeBtn.click();
                } else if (typeof popover.remove === 'function') {
                    popover.remove();
                }
            });
        }

        function syncTeacherMobileAgenda() {
            const mobile = (typeof window !== 'undefined' ? window.innerWidth : 1024) < 768;
            if (mobile) {
                dismissOpenMorePopovers();
            }
            if (!agendaEl) return;
            const viewType = calendar && calendar.view ? calendar.view.type : '';
            const dayCells = typeof calendarEl.querySelectorAll === 'function'
                ? Array.from(calendarEl.querySelectorAll('.fc-daygrid-day[data-date]'))
                : [];

            if (!mobile || viewType !== 'dayGridMonth') {
                agendaEl.classList.add('d-none');
                dayCells.forEach((cell) => cell.classList.remove('fc-day-selected'));
                return;
            }

            agendaEl.classList.remove('d-none');
            const monthPrefix = getCurrentMonthPrefix();
            if (monthPrefix !== lastAgendaMonthPrefix) {
                lastAgendaMonthPrefix = monthPrefix;
                selectedMobileDate = null;
            }

            const hasSelectedCell = selectedMobileDate && (
                dayCells.length === 0 || dayCells.some((cell) => cell.dataset.date === selectedMobileDate)
            );
            if (!hasSelectedCell) {
                selectedMobileDate = pickInitialTeacherMonthDate(latestEvents, monthPrefix, todayDateStr);
            }

            dayCells.forEach((cell) => {
                cell.classList.toggle('fc-day-selected', Boolean(selectedMobileDate && cell.dataset.date === selectedMobileDate));
            });

            const dayEvents = latestEvents
                .filter((evt) => (
                    evt
                    && evt.display !== 'background'
                    && evt.extendedProps
                    && evt.extendedProps.bookingId
                    && typeof evt.start === 'string'
                    && evt.start.slice(0, 10) === selectedMobileDate
                ))
                .sort((a, b) => a.start.localeCompare(b.start));

            agendaEl.innerHTML = '';

            const header = document.createElement('div');
            header.className = 'calendar-agenda-header';

            const dateEl = document.createElement('span');
            dateEl.className = 'calendar-agenda-date';
            dateEl.textContent = formatAgendaDateLabel(selectedMobileDate);

            const countEl = document.createElement('span');
            countEl.className = 'calendar-agenda-count';
            if (dayEvents.length === 0) {
                countEl.textContent = 'No lessons';
            } else if (dayEvents.length === 1) {
                countEl.textContent = '1 lesson';
            } else {
                countEl.textContent = `${dayEvents.length} lessons`;
            }

            header.appendChild(dateEl);
            header.appendChild(countEl);
            agendaEl.appendChild(header);

            if (dayEvents.length === 0) {
                const emptyEl = document.createElement('div');
                emptyEl.className = 'calendar-agenda-empty';
                emptyEl.textContent = 'No lessons scheduled for this day.';
                agendaEl.appendChild(emptyEl);
                return;
            }

            const listEl = document.createElement('div');
            listEl.className = 'calendar-agenda-list';

            dayEvents.forEach((evt) => {
                const props = evt.extendedProps || {};
                const card = document.createElement('button');
                card.type = 'button';
                card.className = 'calendar-agenda-card';
                card.dataset.bookingId = String(props.bookingId);
                card.dataset.status = props.status || '';
                if (props.isLive) {
                    card.dataset.isLive = 'true';
                }

                const dot = document.createElement('span');
                dot.className = 'status-dot';
                dot.dataset.status = props.status || '';
                card.appendChild(dot);

                const body = document.createElement('div');
                body.className = 'calendar-agenda-card-body';

                const topRow = document.createElement('div');
                topRow.className = 'calendar-agenda-top';

                const timeEl = document.createElement('span');
                timeEl.className = 'calendar-agenda-time';
                const startHm = evt.start.slice(11, 16);
                timeEl.textContent = props.durationMinutes ? `${startHm} · ${props.durationMinutes}m` : startHm;
                topRow.appendChild(timeEl);

                if (props.isLive) {
                    const liveBadge = document.createElement('span');
                    liveBadge.className = 'calendar-live-badge';
                    const liveDot = document.createElement('span');
                    liveDot.className = 'badge-live-dot';
                    const liveText = document.createElement('span');
                    liveText.textContent = 'Live';
                    liveBadge.appendChild(liveDot);
                    liveBadge.appendChild(liveText);
                    topRow.appendChild(liveBadge);
                }

                const metaEl = document.createElement('div');
                metaEl.className = 'calendar-agenda-meta';
                const studentName = props.studentName || evt.title || '';
                const lessonType = props.lessonTypeLabel || 'Lesson';
                metaEl.textContent = studentName ? `${studentName} · ${lessonType}` : lessonType;

                body.appendChild(topRow);
                body.appendChild(metaEl);
                card.appendChild(body);

                const statusBadge = document.createElement('span');
                statusBadge.className = 'calendar-agenda-status';
                statusBadge.dataset.status = props.status || '';
                statusBadge.textContent = props.statusLabel || props.status || '';
                card.appendChild(statusBadge);

                const chevron = document.createElement('i');
                chevron.className = 'bi bi-chevron-right calendar-agenda-chevron';
                chevron.setAttribute('aria-hidden', 'true');
                card.appendChild(chevron);

                listEl.appendChild(card);
            });

            agendaEl.appendChild(listEl);
        }

        const config = buildCalendarConfig({
            eventsUrl,
            nowIso,
            filterRoot: document,
            onEventsLoaded(data, fetchInfo) {
                latestEvents = Array.isArray(data) ? data : [];
                if (calendar && calendar.view && calendar.view.type === 'dayGridMonth') {
                    setTimeout(syncTeacherMobileAgenda, 0);
                }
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
                if (mobile && info && info.view && info.view.type === 'dayGridMonth') {
                    if (info.jsEvent && typeof info.jsEvent.preventDefault === 'function') {
                        info.jsEvent.preventDefault();
                    }
                    if (info.event && info.event.startStr) {
                        selectedMobileDate = info.event.startStr.slice(0, 10);
                        syncTeacherMobileAgenda();
                    }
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
            syncTeacherMobileAgenda();
        });
        calendar.setOption('windowResize', function (arg) {
            const mobile = (typeof window !== 'undefined' ? window.innerWidth : 1024) < 768;
            const targetView = mobile ? 'listWeek' : 'timeGridWeek';
            if (arg && arg.view && arg.view.type !== targetView) {
                if (arg.view.type === 'timeGridWeek' || arg.view.type === 'listWeek') {
                    calendar.changeView(targetView);
                }
            }
            syncTeacherMobileAgenda();
        });
        calendar.render();

        if (typeof calendarEl.addEventListener === 'function') {
            calendarEl.addEventListener('click', (e) => {
                const mobile = (typeof window !== 'undefined' ? window.innerWidth : 1024) < 768;
                const viewType = calendar && calendar.view ? calendar.view.type : '';
                if (!mobile || viewType !== 'dayGridMonth') return;
                const dayCell = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('.fc-daygrid-day')
                    : null;
                if (!dayCell) return;
                const dateStr = (dayCell.dataset && dayCell.dataset.date)
                    || (typeof dayCell.getAttribute === 'function' ? dayCell.getAttribute('data-date') : null);
                if (!dateStr) return;
                if (e.target && typeof e.target.closest === 'function' && e.target.closest('a') && typeof e.preventDefault === 'function') {
                    e.preventDefault();
                }
                selectedMobileDate = dateStr;
                syncTeacherMobileAgenda();
            });
        }

        if (agendaEl) {
            agendaEl.addEventListener('click', (e) => {
                const card = e.target && typeof e.target.closest === 'function'
                    ? e.target.closest('.calendar-agenda-card')
                    : null;
                if (!card || !card.dataset.bookingId) return;
                openLessonDetailById(card.dataset.bookingId);
            });
        }

        document.addEventListener('change', (e) => {
            if (
                e.target.matches('.status-checkbox')
                || e.target.matches('.student-checkbox')
                || e.target.matches('.availability-checkbox')
            ) {
                calendar.refetchEvents();
            }
        });

        document.addEventListener('availability:updated', () => {
            if (calendar && typeof calendar.refetchEvents === 'function') {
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
        pickInitialTeacherMonthDate,
        openLessonDetailById,
        openLessonDetailForEvent,
        initTeacherCalendar,
    };
}));
