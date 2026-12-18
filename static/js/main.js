

/* --------------------------------------------------------------------------
   1. CSRF & Network Utilities
   -------------------------------------------------------------------------- */
function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}

function csrfFetch(url, options = {}) {
    const csrftoken = getCookie('csrftoken');
    options.headers = {
        ...options.headers,
        'X-CSRFToken': csrftoken,
    };
    return fetch(url, options);
}

/* --------------------------------------------------------------------------
   2. Auth & Timezone Utilities
   -------------------------------------------------------------------------- */
function _loadTimezoneAliases() {
    if (!document || typeof document.getElementById !== 'function') return {};
    const dataEl = document.getElementById('timezone-aliases-data');
    if (!dataEl || !dataEl.textContent) return {};
    try {
        const parsed = JSON.parse(dataEl.textContent);
        return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (e) {
        return {};
    }
}

function normalizeBrowserTimezone(rawZone, availableValues = [], aliasMap = null) {
    const validList = Array.from(availableValues || []).filter(Boolean);
    const validSet = new Set(validList);
    const aliases = aliasMap && typeof aliasMap === 'object' ? aliasMap : _loadTimezoneAliases();
    const aliasLower = Object.fromEntries(
        Object.entries(aliases).map(([k, v]) => [k.toLowerCase(), v])
    );
    const cleaned = typeof rawZone === 'string' ? rawZone.trim() : '';
    if (cleaned) {
        const mapped = aliases[cleaned] || aliasLower[cleaned.toLowerCase()] || cleaned;
        if (validList.length === 0) {
            try {
                new Intl.DateTimeFormat('en-US', { timeZone: mapped });
                return mapped;
            } catch (_) {
                return 'UTC';
            }
        }
        if (validSet.has(mapped)) {
            return mapped;
        }
        const matchedCase = validList.find(v => v.toLowerCase() === mapped.toLowerCase());
        if (matchedCase) {
            return matchedCase;
        }
    }
    if (validList.length === 0) {
        return 'UTC';
    }
    if (validSet.has('UTC')) {
        return 'UTC';
    }
    return validList[0] || '';
}

function detectBrowserTimezone(availableValues = [], aliasMap = null) {
    let detectedRaw = '';
    try {
        detectedRaw = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
    } catch (e) {
        detectedRaw = '';
    }
    return normalizeBrowserTimezone(detectedRaw, availableValues, aliasMap);
}

function _detectInitialSignupTimezone(tzSelect, availableValues) {
    const canonical = detectBrowserTimezone(availableValues);
    if (canonical) {
        tzSelect.value = canonical;
    }
}

function initSearchableTimezonePicker({
    fieldWrap,
    availableValues = [],
    initialValue = 'UTC',
    prefixText = 'Detected:',
    hideElement = null,
    onSelect = null,
}) {
    if (!fieldWrap) return null;

    const pillRow = fieldWrap.querySelector('.tz-pill-row');
    const pillPrefix = fieldWrap.querySelector('.tz-pill-prefix');
    const pillLabel = fieldWrap.querySelector('.tz-pill-label');
    const changeBtn = fieldWrap.querySelector('.tz-pill-change-btn');
    const panel = fieldWrap.querySelector('.tz-picker-panel');
    const searchInput = fieldWrap.querySelector('.tz-picker-search');
    const listEl = fieldWrap.querySelector('.tz-picker-list');

    let currentValue = initialValue || 'UTC';

    const setDisplay = (value, nextPrefix) => {
        if (value) currentValue = value;
        if (pillLabel) pillLabel.textContent = currentValue;
        if (pillPrefix && nextPrefix) pillPrefix.textContent = nextPrefix;
    };

    if (pillRow && pillLabel) {
        pillRow.hidden = false;
        if (hideElement) {
            hideElement.hidden = true;
        }
        setDisplay(currentValue, prefixText);
    }

    if (!panel || !searchInput || !listEl || !changeBtn) {
        return { setDisplay };
    }

    let isOpen = false;

    const closePanel = ({ returnFocus = false } = {}) => {
        isOpen = false;
        panel.hidden = true;
        changeBtn.setAttribute('aria-expanded', 'false');
        if (returnFocus && typeof changeBtn.focus === 'function') {
            changeBtn.focus();
        }
    };

    const selectTimezone = (tzValue) => {
        if (!tzValue) return;
        setDisplay(tzValue, 'Selected:');
        if (typeof onSelect === 'function') {
            onSelect(tzValue);
        }
        closePanel({ returnFocus: true });
    };

    const renderList = (query = '') => {
        const tokens = String(query || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
        listEl.innerHTML = '';

        const matches = availableValues.filter((tz) => {
            if (tokens.length === 0) return true;
            const norm = tz.toLowerCase();
            const spaced = norm.replace(/_/g, ' ');
            return tokens.every((token) => norm.includes(token) || spaced.includes(token));
        });

        if (matches.length === 0) {
            const empty = document.createElement('div');
            empty.className = 'tz-picker-empty';
            empty.textContent = 'No matching timezones found.';
            listEl.appendChild(empty);
            return;
        }

        matches.forEach((tz) => {
            const itemBtn = document.createElement('button');
            itemBtn.type = 'button';
            itemBtn.className = 'tz-picker-option';
            if (tz === currentValue) {
                itemBtn.classList.add('is-selected');
            }
            itemBtn.setAttribute('role', 'option');
            itemBtn.setAttribute('aria-selected', tz === currentValue ? 'true' : 'false');
            itemBtn.dataset.timezoneValue = tz;
            itemBtn.textContent = tz;
            itemBtn.addEventListener('click', (e) => {
                if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
                selectTimezone(tz);
            });
            listEl.appendChild(itemBtn);
        });
    };

    const openPanel = () => {
        isOpen = true;
        panel.hidden = false;
        changeBtn.setAttribute('aria-expanded', 'true');
        searchInput.value = '';
        renderList('');
        if (typeof searchInput.focus === 'function') {
            searchInput.focus();
        }
    };

    changeBtn.addEventListener('click', (e) => {
        if (e && typeof e.stopPropagation === 'function') e.stopPropagation();
        if (isOpen) {
            closePanel();
        } else {
            openPanel();
        }
    });

    searchInput.addEventListener('input', () => {
        renderList(searchInput.value);
    });

    searchInput.addEventListener('keydown', (e) => {
        if (!e) return;
        if (e.key === 'Escape') {
            if (typeof e.preventDefault === 'function') e.preventDefault();
            closePanel({ returnFocus: true });
        } else if (e.key === 'Enter') {
            if (typeof e.preventDefault === 'function') e.preventDefault();
            const firstOption = listEl.querySelector('.tz-picker-option');
            if (firstOption && firstOption.dataset.timezoneValue) {
                selectTimezone(firstOption.dataset.timezoneValue);
            }
        }
    });

    if (typeof document.addEventListener === 'function') {
        document.addEventListener('click', (e) => {
            if (!isOpen || !e || !e.target) return;
            if (typeof fieldWrap.contains === 'function' && !fieldWrap.contains(e.target)) {
                closePanel();
            }
        });
    }

    return { setDisplay };
}

function initSignupTimezonePicker(fieldWrap, tzSelect, availableValues, hasPreselected) {
    const nativeWrap = fieldWrap.querySelector('.tz-native-wrap');
    return initSearchableTimezonePicker({
        fieldWrap,
        availableValues,
        initialValue: tzSelect.value || 'UTC',
        prefixText: hasPreselected ? 'Selected:' : 'Detected:',
        hideElement: nativeWrap,
        onSelect: (tzValue) => {
            tzSelect.value = tzValue;
            if (typeof tzSelect.dispatchEvent === 'function') {
                if (typeof Event === 'function') {
                    tzSelect.dispatchEvent(new Event('change', { bubbles: true }));
                } else {
                    tzSelect.dispatchEvent({ type: 'change' });
                }
            }
        },
    });
}

function initSignupTimezoneDetection() {
    const tzSelect = document.querySelector('#signupForm select[name="timezone"]');
    if (!tzSelect || tzSelect.dataset.tzInitialized === 'true') return;
    tzSelect.dataset.tzInitialized = 'true';

    const options = [...(tzSelect.options || [])];
    const availableValues = options.map(opt => opt.value).filter(Boolean);
    const hasPreselected = options.some(
        opt => (opt.defaultSelected || (typeof opt.hasAttribute === 'function' && opt.hasAttribute('selected'))) && opt.value
    );

    if (!hasPreselected) {
        _detectInitialSignupTimezone(tzSelect, availableValues);
    }

    const fieldWrap = typeof tzSelect.closest === 'function'
        ? tzSelect.closest('.tz-timezone-field')
        : null;
    if (fieldWrap) {
        initSignupTimezonePicker(fieldWrap, tzSelect, availableValues, hasPreselected);
    }
}

const EYE_ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" fill="currentColor" viewBox="0 0 16 16" aria-hidden="true"><path d="M16 8s-3-5.5-8-5.5S0 8 0 8s3 5.5 8 5.5S16 8 16 8M1.173 8a13 13 0 0 1 1.66-2.043C4.12 4.668 5.88 3.5 8 3.5s3.879 1.168 5.168 2.457A13 13 0 0 1 14.828 8q-.086.13-.195.288c-.335.48-.83 1.12-1.465 1.755C11.879 11.332 10.119 12.5 8 12.5s-3.879-1.168-5.168-2.457A13 13 0 0 1 1.172 8z"/><path d="M8 5.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5M4.5 8a3.5 3.5 0 1 1 7 0 3.5 3.5 0 0 1-7 0"/></svg>';
const EYE_OFF_ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" fill="currentColor" viewBox="0 0 16 16" aria-hidden="true"><path d="M13.359 11.238C15.06 9.72 16 8 16 8s-3-5.5-8-5.5a7 7 0 0 0-2.79.588l.77.771A6 6 0 0 1 8 3.5c2.12 0 3.879 1.168 5.168 2.457A13 13 0 0 1 14.828 8q-.086.13-.195.288c-.335.48-.83 1.12-1.465 1.755q-.247.248-.517.486z"/><path d="M11.297 9.176a3.5 3.5 0 0 0-4.474-4.474l.823.823a2.5 2.5 0 0 1 2.829 2.829zm-2.943 1.299.822.822a3.5 3.5 0 0 1-4.474-4.474l.823.823a2.5 2.5 0 0 0 2.829 2.829"/><path d="M3.35 5.47q-.27.24-.518.487A13 13 0 0 0 1.172 8l.195.288c.335.48.83 1.12 1.465 1.755C4.121 11.332 5.881 12.5 8 12.5c.716 0 1.39-.133 2.02-.36l.77.772A7 7 0 0 1 8 13.5C3 13.5 0 8 0 8s.939-1.721 2.641-3.238l.708.709zm10.296 8.884-12-12 .708-.708 12 12z"/></svg>';

function initPasswordToggles() {
    const inputs = document.querySelectorAll('input[type="password"]');
    if (!inputs || inputs.length === 0) return;

    inputs.forEach((input) => {
        if (input.dataset && input.dataset.passwordToggleInit === 'true') return;
        const parent = input.parentNode;
        if (!parent) return;

        if (input.dataset) {
            input.dataset.passwordToggleInit = 'true';
        }

        const wrapper = document.createElement('div');
        wrapper.className = 'position-relative password-toggle-wrapper';
        parent.insertBefore(wrapper, input);
        wrapper.appendChild(input);
        input.classList.add('has-password-toggle');

        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'password-toggle-btn';
        btn.setAttribute('aria-label', 'Show password');
        btn.setAttribute('aria-pressed', 'false');
        btn.innerHTML = EYE_ICON_SVG;

        btn.addEventListener('click', () => {
            const isHidden = input.type === 'password';
            input.type = isHidden ? 'text' : 'password';
            btn.setAttribute('aria-pressed', isHidden ? 'true' : 'false');
            btn.setAttribute('aria-label', isHidden ? 'Hide password' : 'Show password');
            btn.innerHTML = isHidden ? EYE_OFF_ICON_SVG : EYE_ICON_SVG;
        });

        wrapper.appendChild(btn);
    });
}

function initYouTubeFacades() {
    const facadeButtons = document.querySelectorAll('.video-facade-btn[data-youtube-id]');
    if (!facadeButtons || facadeButtons.length === 0) return;

    facadeButtons.forEach((btn) => {
        if (btn.dataset && btn.dataset.facadeInit === 'true') return;
        if (btn.dataset) {
            btn.dataset.facadeInit = 'true';
        }

        btn.addEventListener('click', () => {
            const videoId = btn.dataset && btn.dataset.youtubeId;
            if (!videoId) return;

            const iframe = document.createElement('iframe');
            iframe.setAttribute('src', `https://www.youtube.com/embed/${videoId}?autoplay=1&rel=0`);
            iframe.setAttribute('title', btn.getAttribute('aria-label') || 'Intro video');
            iframe.setAttribute('referrerpolicy', 'strict-origin-when-cross-origin');
            iframe.setAttribute('allow', 'accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture');
            iframe.setAttribute('allowfullscreen', '');
            btn.replaceWith(iframe);
        });
    });
}

function initCancellationHashModal() {
    if (
        typeof window === 'undefined' ||
        !window.location ||
        window.location.hash !== '#cancellation-policy'
    ) {
        return false;
    }
    const modalEl = document.getElementById('cancellationPolicyModal');
    if (!modalEl || typeof bootstrap === 'undefined' || !bootstrap.Modal) {
        return false;
    }
    const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
    if (modal && typeof modal.show === 'function') {
        modal.show();
        return true;
    }
    return false;
}

/* --------------------------------------------------------------------------
   3. UI Components (Horizontal Scroll & Carousels)
   -------------------------------------------------------------------------- */
function initLessonCardsScroll() {
    const scrollEls = document.querySelectorAll('.lesson-cards-scroll');
    if (scrollEls.length === 0) return;

    scrollEls.forEach((scrollEl) => {
        const wrapper = scrollEl.closest('.lesson-cards-wrapper');
        if (!wrapper) return;

        const leftArrow = wrapper.querySelector('.scroll-arrow-left');
        const rightArrow = wrapper.querySelector('.scroll-arrow-right');
        const scrollAmount = 320;

        let sentinel = scrollEl.querySelector('.carousel-sentinel');
        let hasNext = Boolean(sentinel);
        let nextPage = sentinel && sentinel.dataset.nextPage ? parseInt(sentinel.dataset.nextPage, 10) : 2;
        const section = scrollEl.dataset.section || (sentinel && sentinel.dataset.section);
        const ajaxUrl = scrollEl.dataset.ajaxUrl || window.location.pathname;

        let isLoading = false;
        let pendingAutoScroll = false;
        let loadingCard = null;

        function updateArrows() {
            const noScrollNeeded = (scrollEl.scrollWidth <= scrollEl.clientWidth + 1) && !hasNext;
            const isAtStart = scrollEl.scrollLeft <= 1;
            const isAtEnd = scrollEl.scrollLeft + scrollEl.clientWidth >= scrollEl.scrollWidth - 1;
            const isLeftHidden = noScrollNeeded || isAtStart;
            const isRightHidden = noScrollNeeded || (isAtEnd && !hasNext);

            if (leftArrow) {
                leftArrow.disabled = isLeftHidden;
                leftArrow.classList.toggle('is-hidden', isLeftHidden);
            }
            if (rightArrow) {
                rightArrow.disabled = isRightHidden;
                rightArrow.classList.toggle('is-hidden', isRightHidden);
            }
            wrapper.classList.toggle('has-scroll-right', !isRightHidden);
            wrapper.classList.toggle('has-scroll-left', !isLeftHidden);
        }

        function checkPrefetch(offset = 0) {
            if (hasNext && (scrollEl.scrollLeft + scrollEl.clientWidth + offset >= scrollEl.scrollWidth - 250)) {
                loadNextPage();
            }
        }

        function showLoadingIndicator() {
            if (!loadingCard && sentinel) {
                loadingCard = document.createElement('div');
                loadingCard.className = 'lesson-card lesson-card--loading';
                loadingCard.innerHTML = `
                    <div class="d-flex align-items-center justify-content-center w-100 py-3">
                        <div class="spinner-border spinner-border-sm text-primary" role="status">
                            <span class="visually-hidden">Loading...</span>
                        </div>
                    </div>
                `;
                sentinel.insertAdjacentElement('beforebegin', loadingCard);
            }
        }

        function hideLoadingIndicator() {
            if (loadingCard) {
                loadingCard.remove();
                loadingCard = null;
            }
        }

        async function loadNextPage() {
            if (isLoading || !hasNext || !section) return;
            isLoading = true;
            showLoadingIndicator();

            const fetchUrl = `${ajaxUrl}?section=${encodeURIComponent(section)}&page=${nextPage}`;
            try {
                const response = await fetch(fetchUrl, {
                    headers: {
                        'X-Requested-With': 'XMLHttpRequest'
                    }
                });

                if (!response.ok) {
                    throw new Error(`Server returned ${response.status}`);
                }

                const hasNextHeader = response.headers.get('X-Has-Next');
                hasNext = hasNextHeader === 'true';

                const nextPageHeader = response.headers.get('X-Next-Page');
                if (nextPageHeader) {
                    nextPage = parseInt(nextPageHeader, 10);
                }

                const html = await response.text();

                hideLoadingIndicator();

                if (html.trim() && sentinel) {
                    sentinel.insertAdjacentHTML('beforebegin', html);
                    if (typeof updateLessonJoinWindows === 'function') {
                        updateLessonJoinWindows();
                    }
                }

                if (pendingAutoScroll) {
                    scrollEl.scrollBy({ left: scrollAmount, behavior: 'smooth' });
                    pendingAutoScroll = false;
                }

                if (!hasNext && sentinel) {
                    if (observer) {
                        observer.disconnect();
                    }
                    sentinel.remove();
                    sentinel = null;
                }

                updateArrows();
            } catch (err) {
                console.error('Failed to load next lesson cards page:', err);
                hideLoadingIndicator();
                pendingAutoScroll = false;
            } finally {
                isLoading = false;
                updateArrows();
            }
        }

        let observer = null;
        if (sentinel && 'IntersectionObserver' in window) {
            observer = new IntersectionObserver((entries) => {
                entries.forEach((entry) => {
                    if (entry.isIntersecting) {
                        loadNextPage();
                    }
                });
            }, {
                root: scrollEl,
                rootMargin: '0px 250px 0px 0px',
                threshold: 0
            });
            observer.observe(sentinel);
        }

        if (leftArrow) {
            leftArrow.addEventListener('click', () => {
                scrollEl.scrollBy({ left: -scrollAmount, behavior: 'smooth' });
            });
        }

        if (rightArrow) {
            rightArrow.addEventListener('click', () => {
                const isAtEnd = scrollEl.scrollLeft + scrollEl.clientWidth >= scrollEl.scrollWidth - 10;
                if (hasNext && isAtEnd) {
                    pendingAutoScroll = true;
                    loadNextPage();
                } else {
                    scrollEl.scrollBy({ left: scrollAmount, behavior: 'smooth' });
                    checkPrefetch(scrollAmount);
                }
            });
        }

        scrollEl.addEventListener('scroll', updateArrows);
        window.addEventListener('resize', updateArrows);
        scrollEl.addEventListener('wheel', (e) => {
            if (e.deltaY === 0) return;
            e.preventDefault();
            scrollEl.scrollBy({ left: e.deltaY, behavior: 'smooth' });
            checkPrefetch();
        });

        updateArrows();
        initTestimonialDots(scrollEl);
    });

    scrollToTargetLessonCard();
    if (typeof window !== 'undefined') {
        window.addEventListener('hashchange', scrollToTargetLessonCard);
    }
}

function initTestimonialDots(scrollEl) {
    if (!scrollEl || scrollEl.id !== 'testimonialCardsScroll') return;
    const dotsContainer = document.getElementById('testimonialDots');
    const cards = scrollEl.querySelectorAll('.testimonial-card');
    if (!dotsContainer || cards.length <= 1) return;

    dotsContainer.innerHTML = '';
    const dots = Array.from(cards).map((_, idx) => {
        const dot = document.createElement('span');
        dot.className = idx === 0 ? 'testimonial-dot is-active' : 'testimonial-dot';
        dotsContainer.appendChild(dot);
        return dot;
    });

    scrollEl.addEventListener('scroll', () => {
        const firstWidth = cards[0].offsetWidth || 1;
        const activeIdx = Math.min(
            dots.length - 1,
            Math.max(0, Math.round(scrollEl.scrollLeft / firstWidth))
        );
        dots.forEach((d, idx) => d.classList.toggle('is-active', idx === activeIdx));
    }, { passive: true });
}

function scrollToTargetLessonCard() {
    if (typeof window === 'undefined' || !window.location || !window.location.hash) return false;
    const hash = window.location.hash;
    if (hash && hash.startsWith('#booking-')) {
        const targetCard = (typeof document !== 'undefined') ? document.querySelector(hash) : null;
        if (targetCard) {
            if (typeof targetCard.scrollIntoView === 'function') {
                targetCard.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
            }
            return true;
        }
    }
    return false;
}

/* --------------------------------------------------------------------------
   4. Student Booking Flow
   -------------------------------------------------------------------------- */
function syncBookingUrlState(
    weekStart,
    lessonOption,
    {
        startAt = '',
        tzName = '',
        includeTz = false,
        clearStartAt = false,
        clearWeekStart = false,
        clearLessonOption = false,
    } = {},
) {
    if (
        typeof window === 'undefined'
        || !window.location
        || !window.history
        || typeof window.history.replaceState !== 'function'
    ) {
        return;
    }
    const params = new URLSearchParams(window.location.search || '');
    params.delete('week');
    if (clearStartAt) {
        params.delete('start_at');
    } else if (startAt) {
        params.set('start_at', startAt);
    }
    if (clearWeekStart) {
        params.delete('week_start');
    } else if (weekStart) {
        params.set('week_start', weekStart);
    }
    if (clearLessonOption) {
        params.delete('lesson_option');
    } else if (lessonOption) {
        params.set('lesson_option', lessonOption);
    }
    if (includeTz && tzName) {
        params.set('tz', tzName);
    }
    const queryString = params.toString();
    const nextUrl = `${window.location.pathname || ''}${queryString ? `?${queryString}` : ''}${window.location.hash || ''}`;
    window.history.replaceState(null, '', nextUrl);
}

function buildBookingNextUrl(dayPicker, weekStart, lessonOption, startAt = '') {
    const baseUrl = (dayPicker && dayPicker.dataset && dayPicker.dataset.studentBookingUrl)
        || '/dashboard/student/booking/';
    const params = new URLSearchParams();
    if (lessonOption) params.set('lesson_option', lessonOption);
    if (weekStart) params.set('week_start', weekStart);
    if (startAt) params.set('start_at', startAt);
    const qs = params.toString();
    return qs ? `${baseUrl}?${qs}` : baseUrl;
}

function syncBookingVerificationState(dayPicker, slotBtn, lessonOption) {
    if (!dayPicker || !dayPicker.dataset) return;
    const weekStart = dayPicker.dataset.currentWeekStart || '';
    const activeOption = lessonOption || dayPicker.dataset.selectedLessonOption || '';
    const startAt = slotBtn && slotBtn.dataset ? (slotBtn.dataset.startAt || '') : '';
    dayPicker.dataset.preselectedStartAt = startAt;

    const nextUrl = buildBookingNextUrl(dayPicker, weekStart, activeOption, startAt);
    dayPicker.dataset.resendNext = nextUrl;

    if (typeof dayPicker.querySelectorAll === 'function') {
        dayPicker.querySelectorAll('.slot-preselected').forEach((el) => {
            if (el !== slotBtn && el.classList) el.classList.remove('slot-preselected');
        });
    }
    if (slotBtn && slotBtn.classList) {
        slotBtn.classList.add('slot-preselected');
    }
    if (startAt) {
        syncBookingUrlState(weekStart, activeOption, { startAt });
    }

    const banner = typeof document !== 'undefined'
        ? document.getElementById('studentVerificationBanner')
        : null;
    if (!banner || !banner.dataset) return;
    banner.dataset.resendNext = nextUrl;
    if (!startAt || !slotBtn || !slotBtn.dataset) return;

    const bannerTitle = document.getElementById('verificationBannerTitle');
    if (bannerTitle) {
        bannerTitle.textContent = 'One step left: verify your email';
        if (bannerTitle.classList) bannerTitle.classList.remove('d-none');
    }
    const bannerText = document.getElementById('verificationBannerText');
    if (bannerText) {
        const tz = dayPicker.dataset.viewerTimezone || '';
        const slotSummary = `${slotBtn.dataset.weekday || ''} at ${slotBtn.dataset.start || ''}`.trim();
        bannerText.textContent = `Click the verification link we sent to your inbox to confirm your ${slotSummary}${tz ? ` (${tz})` : ''} slot automatically.`;
    }
    const bannerResendBtn = document.getElementById('bannerResendBtn');
    if (bannerResendBtn) {
        bannerResendBtn.textContent = 'Resend link';
        bannerResendBtn.className = 'btn btn-sm btn-warning fw-semibold text-dark';
    }
}

function syncMobileDayStrip(dayPickerEl) {
    const root = dayPickerEl || document.getElementById('dayPicker');
    if (!root) return;

    const pills = root.querySelectorAll('.mobile-day-pill');
    const cols = root.querySelectorAll('.day-column');
    const emptyState = root.querySelector('#mobileEmptyWeekState');
    if (!pills.length || !cols.length) return;

    function activateDay(dayIdx) {
        const targetIdx = String(dayIdx);
        pills.forEach((pill) => {
            const isActive = String(pill.dataset.dayIndex) === targetIdx;
            pill.classList.toggle('mobile-day-active', isActive);
            pill.setAttribute('aria-selected', isActive ? 'true' : 'false');
        });
        cols.forEach((col) => {
            const isActive = String(col.dataset.dayIndex) === targetIdx;
            col.classList.toggle('mobile-day-active', isActive);
        });
    }

    const preselectedCol = Array.from(cols).find(
        (col) => typeof col.querySelector === 'function' && Boolean(col.querySelector('.slot-preselected'))
    );
    const firstOpenPill = Array.from(pills).find((p) => p.dataset.hasSlots === 'true');
    const hasAnySlots = Boolean(firstOpenPill);
    const initialIdx = preselectedCol
        ? preselectedCol.dataset.dayIndex
        : (firstOpenPill ? firstOpenPill.dataset.dayIndex : (pills[0].dataset.dayIndex || '0'));
    activateDay(initialIdx);

    if (emptyState) {
        emptyState.classList.toggle('d-none', hasAnySlots);
    }

    pills.forEach((pill) => {
        if (pill.dataset.stripBound === 'true') return;
        pill.dataset.stripBound = 'true';
        pill.addEventListener('click', () => {
            activateDay(pill.dataset.dayIndex);
        });
    });

    const checkNextBtn = root.querySelector('#mobileCheckNextWeekBtn');
    if (checkNextBtn && checkNextBtn.dataset.stripBound !== 'true') {
        checkNextBtn.dataset.stripBound = 'true';
        checkNextBtn.addEventListener('click', () => {
            const nextBtn = document.getElementById('weekNextBtn');
            if (nextBtn) nextBtn.click();
        });
    }
}

function initWeekNav() {
    const dayPicker = document.getElementById('dayPicker');
    if (!dayPicker || dayPicker.dataset.previewMode === 'true') return;

    const prevBtn = document.getElementById('weekPrevBtn');
    const nextBtn = document.getElementById('weekNextBtn');
    const resetBtn = document.getElementById('weekResetBtn');
    const label = document.getElementById('weekRangeLabel');
    const weekAjaxUrl = dayPicker.dataset.weekAjaxUrl;

    syncMobileDayStrip(dayPicker);

    async function loadWeek(weekStart, duration) {
        if (!duration) {
            duration = dayPicker.dataset.currentDuration || 50;
        }
        const url = `${weekAjaxUrl}?week_start=${encodeURIComponent(weekStart)}&duration=${encodeURIComponent(duration)}`;
        try {
            dayPicker.style.opacity = '0.5';
            const response = await fetch(url);
            if (!response.ok) return;
            const data = await response.json();

            dayPicker.innerHTML = data.html;
            label.textContent = data.week_label;

            prevBtn.dataset.weekStart = data.prev_week_start;
            prevBtn.disabled = !data.can_go_prev;

            nextBtn.dataset.weekStart = data.next_week_start;
            dayPicker.dataset.currentWeekStart = data.week_start || weekStart;
            dayPicker.dataset.currentDuration = data.duration_minutes || duration;

            if (resetBtn) {
                resetBtn.classList.toggle('d-none', !data.is_future_week);
                if (data.today_week_start) {
                    resetBtn.dataset.weekStart = data.today_week_start;
                }
            }

            syncMobileDayStrip(dayPicker);
            syncBookingUrlState(
                dayPicker.dataset.currentWeekStart,
                dayPicker.dataset.selectedLessonOption || '',
                { clearStartAt: true },
            );
            if (dayPicker.dataset.isEmailVerified === 'false') {
                syncBookingVerificationState(dayPicker, null, dayPicker.dataset.selectedLessonOption || '');
            } else {
                dayPicker.dataset.preselectedStartAt = '';
            }
        } catch (err) {
            console.error('Error loading week slots:', err);
        } finally {
            dayPicker.style.opacity = '1';
        }
    }

    if (prevBtn) {
        prevBtn.addEventListener('click', () => {
            loadWeek(prevBtn.dataset.weekStart, dayPicker.dataset.currentDuration);
        });
    }
    if (nextBtn) {
        nextBtn.addEventListener('click', () => {
            loadWeek(nextBtn.dataset.weekStart, dayPicker.dataset.currentDuration);
        });
    }
    if (resetBtn) {
        resetBtn.addEventListener('click', () => {
            loadWeek(resetBtn.dataset.weekStart, dayPicker.dataset.currentDuration);
        });
    }

    // Lesson Option Cards Selection & Duration Reload
    const optionCards = document.querySelectorAll('.lesson-option-card');
    function selectOptionCard(card) {
        if (!card || card.classList.contains('selected')) return;

        optionCards.forEach(c => {
            c.classList.remove('selected');
            c.setAttribute('aria-checked', 'false');
        });

        card.classList.add('selected');
        card.setAttribute('aria-checked', 'true');

        const newDuration = parseInt(card.dataset.duration, 10);
        const newOption = card.dataset.lessonOption;
        dayPicker.dataset.selectedLessonOption = newOption;

        const currentLoadedDuration = parseInt(dayPicker.dataset.currentDuration, 10);
        const currentWeekStart = dayPicker.dataset.currentWeekStart || '';
        syncBookingPaymentSourceSelector(newOption, newDuration);
        syncBookingUrlState(currentWeekStart, newOption, { clearStartAt: true });
        if (dayPicker.dataset.isEmailVerified === 'false') {
            syncBookingVerificationState(dayPicker, null, newOption);
        } else {
            dayPicker.dataset.preselectedStartAt = '';
        }
        if (newDuration !== currentLoadedDuration) {
            loadWeek(currentWeekStart, newDuration);
        }
    }

    const sourceSelect = document.getElementById('bookingPaymentSourceSelector');
    if (sourceSelect) {
        sourceSelect.addEventListener('change', updateBookingSourceHorizonNote);
    }

    optionCards.forEach(card => {
        card.addEventListener('click', () => selectOptionCard(card));
        card.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                selectOptionCard(card);
            }
        });
    });
}

function getParsedBookingSourcesData() {
    const sourcesScript = document.getElementById('bookingPaymentSourcesData');
    if (!sourcesScript || !sourcesScript.textContent) return null;
    try {
        return JSON.parse(sourcesScript.textContent);
    } catch (_) {
        return null;
    }
}

function getSelectedBookingFundingInfo(lessonOption, durationMinutes) {
    const sourceSelect = document.getElementById('bookingPaymentSourceSelector');
    const hasSelectSource = Boolean(
        sourceSelect
        && !sourceSelect.classList.contains('d-none')
        && sourceSelect.value
    );
    if (hasSelectSource) {
        const selectedOpt = sourceSelect.options && sourceSelect.selectedIndex >= 0
            ? sourceSelect.options[sourceSelect.selectedIndex]
            : null;
        return {
            studentPackageId: sourceSelect.value,
            isPackage: sourceSelect.value !== 'wallet',
            hasDropdown: true,
            label: selectedOpt ? selectedOpt.textContent : '',
            horizonLabel: (selectedOpt && selectedOpt.dataset && selectedOpt.dataset.horizonLabel) || '',
        };
    }

    const isRegular = lessonOption === 'regular_25' || lessonOption === 'regular_50';
    if (!isRegular) return null;
    const sourcesData = getParsedBookingSourcesData();
    const durKey = String(durationMinutes || (lessonOption === 'regular_25' ? 25 : 50));
    const matching = sourcesData && sourcesData.packages_by_duration
        ? (sourcesData.packages_by_duration[durKey] || [])
        : [];
    if (matching.length === 1) {
        const pkg = matching[0];
        return {
            studentPackageId: String(pkg.id),
            isPackage: true,
            hasDropdown: false,
            label: `Package Credit · ${pkg.option_label}`,
            horizonLabel: pkg.horizon_label || '',
        };
    }
    return null;
}

function buildBookingTopupUrl(lessonOption, weekStart) {
    const dayPicker = document.getElementById('dayPicker');
    const baseTopupUrl = (dayPicker && dayPicker.dataset.topupUrl) || '/wallet/?topup=1';
    const nextPath = (dayPicker && dayPicker.dataset.studentBookingUrl) || '/dashboard/student/booking/';
    const [basePath, existingQuery = ''] = baseTopupUrl.split('?');
    const params = new URLSearchParams(existingQuery);
    params.set('next', nextPath);
    if (lessonOption) params.set('lesson_option', lessonOption);
    if (weekStart) params.set('week_start', weekStart);
    return `${basePath}?${params.toString()}`;
}

function getWalletCoverageForOption(sourcesData, lessonOption) {
    if (!sourcesData || sourcesData.payments_enabled === false) {
        return {
            sufficient: true,
            price: '0.00',
            balance: sourcesData ? (sourcesData.wallet_available_balance || '0.00') : '0.00',
        };
    }
    let sufficient = true;
    let price = '0.00';
    if (lessonOption === 'trial') {
        sufficient = Boolean(sourcesData.wallet_covers_trial);
        price = sourcesData.price_trial || '0.00';
    } else if (lessonOption === 'regular_25') {
        sufficient = Boolean(sourcesData.wallet_covers_25);
        price = sourcesData.price_25 || '0.00';
    } else {
        sufficient = Boolean(sourcesData.wallet_covers_50);
        price = sourcesData.price_50 || '0.00';
    }
    return {
        sufficient,
        price,
        balance: sourcesData.wallet_available_balance || '0.00',
    };
}

function updateModalFundingDisplay(basePriceDisplay, lessonOption, durationMinutes) {
    const confirmBtn = document.getElementById('confirmBookingBtn');
    const addFundsBtn = document.getElementById('modalAddFundsBtn');
    const priceEl = document.getElementById('modalLessonPrice');
    const fundingRow = document.getElementById('modalFundingSourceRow');
    const fundingCell = document.getElementById('modalFundingSource');
    const fundingHorizonCell = document.getElementById('modalFundingSourceHorizon');
    const insufficientAlert = document.getElementById('modalInsufficientBalanceAlert');
    const insufficientText = document.getElementById('modalInsufficientBalanceText');
    const modalTopupLink = document.getElementById('modalTopupLink');
    const dayPicker = document.getElementById('dayPicker');

    const activeOption = lessonOption || (confirmBtn && confirmBtn.dataset.lessonOption) || '';
    const activeDuration = durationMinutes
        || parseInt((confirmBtn && confirmBtn.dataset.lessonDurationMinutes) || '', 10)
        || (activeOption === 'regular_25' ? 25 : 50);
    const resolvedBasePrice = basePriceDisplay !== undefined
        ? basePriceDisplay
        : ((confirmBtn && confirmBtn.dataset.basePriceDisplay) || '');

    const fundingInfo = getSelectedBookingFundingInfo(activeOption, activeDuration);
    if (fundingInfo) {
        if (confirmBtn) confirmBtn.dataset.studentPackageId = fundingInfo.studentPackageId;
        if (fundingRow) fundingRow.classList.remove('d-none');
        if (fundingCell) {
            fundingCell.textContent = fundingInfo.hasDropdown ? '' : fundingInfo.label;
            fundingCell.classList.toggle('d-none', fundingInfo.hasDropdown);
        }
        if (fundingHorizonCell) {
            fundingHorizonCell.textContent = fundingInfo.horizonLabel || '';
            fundingHorizonCell.classList.toggle('d-none', !fundingInfo.horizonLabel);
        }
        if (priceEl) {
            priceEl.textContent = fundingInfo.isPackage ? '1 Package Credit' : resolvedBasePrice;
        }
    } else {
        if (confirmBtn) delete confirmBtn.dataset.studentPackageId;
        if (fundingRow) fundingRow.classList.add('d-none');
        if (fundingCell) {
            fundingCell.textContent = '';
            fundingCell.classList.add('d-none');
        }
        if (fundingHorizonCell) {
            fundingHorizonCell.textContent = '';
            fundingHorizonCell.classList.add('d-none');
        }
        if (priceEl && resolvedBasePrice !== '') {
            priceEl.textContent = resolvedBasePrice;
        }
    }

    const sourcesData = getParsedBookingSourcesData();
    if (!sourcesData) return;

    const isWalletSource = !fundingInfo || !fundingInfo.isPackage;
    const coverage = isWalletSource ? getWalletCoverageForOption(sourcesData, activeOption) : { sufficient: true };

    if (isWalletSource && !coverage.sufficient) {
        const weekStart = (dayPicker && dayPicker.dataset.currentWeekStart) || '';
        const topupUrl = buildBookingTopupUrl(activeOption, weekStart);
        if (insufficientText) {
            insufficientText.textContent = `You need $${coverage.price} to book this lesson (your available balance is $${coverage.balance}).`;
        }
        if (modalTopupLink) {
            modalTopupLink.setAttribute('href', topupUrl);
            modalTopupLink.classList.add('d-none');
        }
        if (insufficientAlert) {
            insufficientAlert.classList.remove('d-none');
        }
        if (confirmBtn) {
            confirmBtn.classList.add('d-none');
            confirmBtn.disabled = true;
        }
        if (addFundsBtn) {
            addFundsBtn.setAttribute('href', topupUrl);
            addFundsBtn.classList.remove('d-none');
        }
    } else {
        if (insufficientAlert) {
            insufficientAlert.classList.add('d-none');
        }
        if (confirmBtn) {
            confirmBtn.classList.remove('d-none');
            confirmBtn.disabled = false;
        }
        if (addFundsBtn) {
            addFundsBtn.classList.add('d-none');
        }
    }
}

function updateBookingSourceHorizonNote() {
    updateModalFundingDisplay();
}

function syncBookingPaymentSourceSelector(lessonOption, durationMinutes) {
    const sourceSelect = document.getElementById('bookingPaymentSourceSelector');
    const sourcesData = getParsedBookingSourcesData();
    if (!sourcesData || !sourceSelect) return;

    const isRegular = lessonOption === 'regular_25' || lessonOption === 'regular_50';
    const durKey = String(durationMinutes || (lessonOption === 'regular_25' ? 25 : 50));
    const matching = isRegular && sourcesData.packages_by_duration
        ? (sourcesData.packages_by_duration[durKey] || [])
        : [];
    const walletCovers = isRegular
        ? Boolean(durKey === '25' ? sourcesData.wallet_covers_25 : sourcesData.wallet_covers_50)
        : false;
    const hasMultipleSources = matching.length > 1 || (matching.length === 1 && walletCovers);

    sourceSelect.innerHTML = '';
    sourceSelect.selectedIndex = 0;
    if (!hasMultipleSources) {
        sourceSelect.classList.add('d-none');
        updateModalFundingDisplay(undefined, lessonOption, durationMinutes);
        return;
    }

    const preselectedPkgId = sourcesData.preselected_package_id
        ? String(sourcesData.preselected_package_id)
        : '';
    for (let i = 0; i < matching.length; i++) {
        const pkg = matching[i];
        const opt = document.createElement('option');
        opt.value = String(pkg.id);
        opt.textContent = pkg.option_label;
        opt.dataset.horizonLabel = pkg.horizon_label || '';
        if (preselectedPkgId && String(pkg.id) === preselectedPkgId) {
            opt.selected = true;
        }
        sourceSelect.appendChild(opt);
    }
    if (walletCovers) {
        const walletOpt = document.createElement('option');
        walletOpt.value = 'wallet';
        walletOpt.textContent = `Wallet Available Balance ($${sourcesData.wallet_available_balance || '0.00'})`;
        walletOpt.dataset.horizonLabel = '';
        sourceSelect.appendChild(walletOpt);
    }

    sourceSelect.classList.remove('d-none');
    updateModalFundingDisplay(undefined, lessonOption, durationMinutes);
}

let pendingTermsActionCallback = null;

function getTermsModalInstance(modalEl) {
    if (!modalEl || typeof bootstrap === 'undefined' || !bootstrap.Modal) return null;
    if (typeof bootstrap.Modal.getOrCreateInstance === 'function') {
        return bootstrap.Modal.getOrCreateInstance(modalEl);
    }
    return new bootstrap.Modal(modalEl);
}

function setTermsError(errorAlert, message) {
    if (!errorAlert) return;
    errorAlert.textContent = message || '';
    if (message) {
        errorAlert.classList.remove('d-none');
    } else {
        errorAlert.classList.add('d-none');
    }
}

function resetTermsAcceptanceModalState() {
    const checkbox = document.getElementById('acceptTermsCheckbox');
    const continueBtn = document.getElementById('acceptTermsContinueBtn');
    const errorAlert = document.getElementById('termsAcceptanceErrorAlert');
    if (checkbox) checkbox.checked = false;
    if (continueBtn) {
        continueBtn.disabled = true;
        continueBtn.textContent = 'Accept & Continue';
    }
    setTermsError(errorAlert, '');
}

function openTermsAcceptanceModal(onAcceptedCallback) {
    const modalEl = document.getElementById('termsAcceptanceModal');
    if (!modalEl) return false;

    pendingTermsActionCallback = typeof onAcceptedCallback === 'function' ? onAcceptedCallback : null;
    resetTermsAcceptanceModalState();

    const modal = getTermsModalInstance(modalEl);
    if (modal) modal.show();
    return true;
}

function initTermsAcceptanceModal() {
    const modalEl = document.getElementById('termsAcceptanceModal');
    const checkbox = document.getElementById('acceptTermsCheckbox');
    const continueBtn = document.getElementById('acceptTermsContinueBtn');
    const errorAlert = document.getElementById('termsAcceptanceErrorAlert');
    if (!modalEl || !checkbox || !continueBtn) return;

    if (modalEl.dataset.termsModalBound === 'true') return;
    modalEl.dataset.termsModalBound = 'true';

    function restoreContinueButton() {
        continueBtn.disabled = !checkbox.checked;
        continueBtn.textContent = 'Accept & Continue';
    }

    checkbox.addEventListener('change', () => {
        continueBtn.disabled = !checkbox.checked;
    });

    modalEl.addEventListener('hidden.bs.modal', () => {
        resetTermsAcceptanceModalState();
    });

    continueBtn.addEventListener('click', async () => {
        if (!checkbox.checked) return;
        const acceptUrl = modalEl.dataset.acceptUrl;
        if (!acceptUrl) return;

        setTermsError(errorAlert, '');
        continueBtn.disabled = true;
        continueBtn.textContent = 'Saving...';

        const termsVersion = modalEl.dataset.termsVersion || '';
        const bodyParams = termsVersion
            ? `accepted=true&version=${encodeURIComponent(termsVersion)}`
            : 'accepted=true';

        try {
            const response = await csrfFetch(acceptUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Accept': 'application/json',
                    'X-Requested-With': 'XMLHttpRequest',
                },
                body: bodyParams,
            });

            let data = null;
            try {
                data = await response.json();
            } catch (jsonErr) {}

            if (!response.ok || !data || !data.accepted) {
                const msg = (data && data.error)
                    ? data.error
                    : 'Could not record terms acceptance. Please try again.';
                setTermsError(errorAlert, msg);
                restoreContinueButton();
                return;
            }

            document.querySelectorAll('[data-terms-accepted]').forEach((el) => {
                el.dataset.termsAccepted = 'true';
            });

            const callbackToResume = pendingTermsActionCallback;
            pendingTermsActionCallback = null;

            const modal = getTermsModalInstance(modalEl);
            if (modal) modal.hide();
            resetTermsAcceptanceModalState();

            if (typeof callbackToResume === 'function') {
                await callbackToResume();
            }
        } catch (err) {
            setTermsError(errorAlert, 'Network error. Please try again.');
            restoreContinueButton();
        }
    });
}

function findSlotButtonByStartAt(dayPicker, targetStartAt) {
    if (!dayPicker || !targetStartAt || typeof dayPicker.querySelectorAll !== 'function') return null;
    const buttons = Array.from(dayPicker.querySelectorAll('.slot-open'));
    const exactMatch = buttons.find((btn) => btn.dataset && btn.dataset.startAt === targetStartAt);
    if (exactMatch) return exactMatch;
    const targetMs = Date.parse(targetStartAt);
    if (Number.isNaN(targetMs)) return null;
    return buttons.find((btn) => {
        if (!btn.dataset || !btn.dataset.startAt) return false;
        return Date.parse(btn.dataset.startAt) === targetMs;
    }) || null;
}

async function sendResendVerificationRequest({ btn, feedbackEl, resendUrl, resendNext = '', feedbackBaseClass = 'small' }) {
    if (!btn || !resendUrl) return;
    btn.disabled = true;
    const originalText = btn.textContent;
    btn.textContent = 'Sending...';
    if (feedbackEl) {
        feedbackEl.textContent = '';
        feedbackEl.className = feedbackBaseClass;
    }

    try {
        const fetchOptions = {
            method: 'POST',
            headers: { 'Accept': 'application/json' },
        };
        if (resendNext) {
            fetchOptions.headers['Content-Type'] = 'application/x-www-form-urlencoded';
            fetchOptions.body = `next=${encodeURIComponent(resendNext)}`;
        }
        const response = await csrfFetch(resendUrl, fetchOptions);
        let data = null;
        try {
            data = await response.json();
        } catch (e) {}

        if (response.ok) {
            if (feedbackEl) {
                feedbackEl.textContent = 'Verification email sent! Check your inbox.';
                feedbackEl.className = `${feedbackBaseClass} text-success fw-semibold`;
            }
        } else if (response.status === 429) {
            if (feedbackEl) {
                feedbackEl.textContent = (data && data.error) ? data.error : 'Please wait before requesting another email.';
                feedbackEl.className = `${feedbackBaseClass} text-danger`;
            }
        } else {
            if (feedbackEl) {
                feedbackEl.textContent = (data && data.error) ? data.error : 'Failed to send email. Please try again.';
                feedbackEl.className = `${feedbackBaseClass} text-danger`;
            }
        }
    } catch (err) {
        if (feedbackEl) {
            feedbackEl.textContent = 'Network error. Please try again.';
            feedbackEl.className = `${feedbackBaseClass} text-danger`;
        }
    } finally {
        btn.disabled = false;
        btn.textContent = originalText;
    }
}

function initBookingModal() {
    const dayPicker = document.getElementById('dayPicker');
    const modalEl = document.getElementById('confirmBookingModal');
    if (!dayPicker || !modalEl) return;

    const modal = new bootstrap.Modal(modalEl);
    const confirmBtn = document.getElementById('confirmBookingBtn');
    const verificationAlert = document.getElementById('modalVerificationAlert');
    const insufficientBalanceAlert = document.getElementById('modalInsufficientBalanceAlert');
    const insufficientBalanceText = document.getElementById('modalInsufficientBalanceText');
    const modalTopupLink = document.getElementById('modalTopupLink');
    const resendBtn = document.getElementById('modalResendVerificationBtn');
    const resendFeedback = document.getElementById('modalResendFeedback');
    const resendUrl = dayPicker.dataset.resendVerificationUrl;

    const teacherName = dayPicker.dataset.teacherName;
    const teacherInitial = dayPicker.dataset.teacherInitial;
    const teacherAvatarUrl = dayPicker.dataset.teacherAvatarUrl;
    const teacherAvatarColor = dayPicker.dataset.teacherAvatarColor;
    const bookSlotUrl = dayPicker.dataset.bookSlotUrl;
    const defaultTopupUrl = dayPicker.dataset.topupUrl || '/wallet/?topup=1';

    try {
        if (window.sessionStorage && typeof window.sessionStorage.removeItem === 'function') {
            window.sessionStorage.removeItem('tutor:returnToBooking');
        }
    } catch (_) {
        // Ignore storage errors
    }

    function persistBookingReturnContext() {
        try {
            if (!window.sessionStorage || typeof window.sessionStorage.setItem !== 'function') return;
            const activeOption =
                (confirmBtn && confirmBtn.dataset.lessonOption)
                || (dayPicker && dayPicker.dataset.selectedLessonOption)
                || '';
            const weekStart = (dayPicker && dayPicker.dataset.currentWeekStart) || '';
            const nextPath = (dayPicker && dayPicker.dataset.studentBookingUrl) || '/dashboard/student/booking/';
            const sourcesData = getParsedBookingSourcesData();
            const coverage = sourcesData
                ? getWalletCoverageForOption(sourcesData, activeOption)
                : { price: '' };
            window.sessionStorage.setItem(
                'tutor:returnToBooking',
                JSON.stringify({
                    next: nextPath,
                    lesson_option: activeOption,
                    week_start: weekStart,
                    required_amount: coverage.price || '',
                })
            );
        } catch (_) {
            // Ignore storage errors
        }
    }

    const addFundsBtnEl = document.getElementById('modalAddFundsBtn');
    if (addFundsBtnEl) {
        addFundsBtnEl.addEventListener('click', persistBookingReturnContext);
    }
    if (modalTopupLink) {
        modalTopupLink.addEventListener('click', persistBookingReturnContext);
    }

    document.addEventListener('tutor:wallet:updated', (event) => {
        const detail = event && event.detail ? event.detail : null;
        if (!detail || detail.available_balance === undefined) return;
        const scriptEl = document.getElementById('bookingPaymentSourcesData');
        if (!scriptEl || !scriptEl.textContent) return;
        let sourcesData = null;
        try {
            sourcesData = JSON.parse(scriptEl.textContent);
        } catch (_) {
            return;
        }
        const availNum = Number.parseFloat(detail.available_balance);
        if (Number.isNaN(availNum)) return;
        sourcesData.wallet_available_balance = availNum.toFixed(2);
        const priceTrial = Number.parseFloat(sourcesData.price_trial || '0');
        const price25 = Number.parseFloat(sourcesData.price_25 || '0');
        const price50 = Number.parseFloat(sourcesData.price_50 || '0');
        sourcesData.wallet_covers_trial = !Number.isNaN(priceTrial) && availNum >= priceTrial;
        sourcesData.wallet_covers_25 = !Number.isNaN(price25) && availNum >= price25;
        sourcesData.wallet_covers_50 = !Number.isNaN(price50) && availNum >= price50;
        scriptEl.textContent = JSON.stringify(sourcesData);
        updateModalFundingDisplay();
    });

    function resetVerificationAlert() {
        if (verificationAlert) {
            verificationAlert.classList.add('d-none');
        }
        const alertTextEl = document.getElementById('modalVerificationAlertText');
        if (alertTextEl) {
            alertTextEl.textContent = 'Email verification is required before you can book a lesson. Please check your inbox or resend the verification link.';
        }
        if (resendFeedback) {
            resendFeedback.textContent = '';
            resendFeedback.className = 'small ms-2';
        }
    }

    function resetInsufficientBalanceAlert() {
        if (insufficientBalanceAlert) {
            insufficientBalanceAlert.classList.add('d-none');
        }
        if (insufficientBalanceText) {
            insufficientBalanceText.textContent = 'Insufficient balance for booking hold. Please add funds to your wallet to complete this booking.';
        }
        if (modalTopupLink) {
            modalTopupLink.setAttribute('href', defaultTopupUrl);
            modalTopupLink.classList.remove('d-none');
        }
    }

    if (resendBtn && resendUrl) {
        resendBtn.addEventListener('click', () => {
            sendResendVerificationRequest({
                btn: resendBtn,
                feedbackEl: resendFeedback,
                resendUrl,
                resendNext: dayPicker.dataset.resendNext || '',
                feedbackBaseClass: 'small ms-2',
            });
        });
    }

    function openConfirmModalForSlot(slotBtn) {
        if (!slotBtn) return;
        resetVerificationAlert();

        const selectedCard = document.querySelector('.lesson-option-card.selected') ||
            document.querySelector('.lesson-option-card');
        const lessonOption = selectedCard ? selectedCard.dataset.lessonOption : (dayPicker.dataset.selectedLessonOption || 'trial');
        const lessonTypeDisplay = selectedCard ? selectedCard.dataset.lessonTypeDisplay : 'Lesson';
        const lessonTitle = selectedCard ? selectedCard.dataset.title : lessonTypeDisplay;
        const durationDisplay = selectedCard ? selectedCard.dataset.durationDisplay : '';
        const priceDisplay = selectedCard ? selectedCard.dataset.priceDisplay : '';

        const avatarEl = document.getElementById('modalTeacherAvatar');
        if (avatarEl) {
            if (teacherAvatarUrl) {
                avatarEl.outerHTML = `<img src="${teacherAvatarUrl}" alt="Avatar" class="rounded-circle" id="modalTeacherAvatar" style="width: 40px; height: 40px; object-fit: cover;">`;
            } else {
                avatarEl.outerHTML = `<div class="rounded-circle d-flex align-items-center justify-content-center text-white" id="modalTeacherAvatar" style="width: 40px; height: 40px; background-color: ${teacherAvatarColor}; font-weight: 600;">${teacherInitial}</div>`;
            }
        }

        const nameEl = document.getElementById('modalTeacherName');
        if (nameEl) nameEl.textContent = teacherName;

        const badgeEl = document.getElementById('modalLessonTypeBadge');
        if (badgeEl) badgeEl.textContent = lessonTypeDisplay;

        const typeEl = document.getElementById('modalLessonType');
        if (typeEl) typeEl.textContent = lessonTitle;

        const durationEl = document.getElementById('modalLessonDuration');
        if (durationEl) durationEl.textContent = durationDisplay;

        const priceEl = document.getElementById('modalLessonPrice');
        if (priceEl) priceEl.textContent = priceDisplay;

        const dateEl = document.getElementById('modalLessonDate');
        if (dateEl) dateEl.textContent = slotBtn.dataset.weekday;

        const timeEl = document.getElementById('modalLessonTime');
        if (timeEl) timeEl.textContent = `${slotBtn.dataset.start} - ${slotBtn.dataset.end}`;

        const durationNum = parseInt(dayPicker.dataset.currentDuration || '', 10)
            || (lessonOption === 'regular_25' ? 25 : 50);
        confirmBtn.dataset.basePriceDisplay = priceDisplay;
        confirmBtn.dataset.lessonDurationMinutes = String(durationNum);
        confirmBtn.dataset.startAt = slotBtn.dataset.startAt;
        confirmBtn.dataset.lessonOption = lessonOption;
        confirmBtn.disabled = false;
        confirmBtn.textContent = 'Next';
        confirmBtn.classList.remove('d-none');
        resetVerificationAlert();
        resetInsufficientBalanceAlert();
        syncBookingPaymentSourceSelector(lessonOption, durationNum);
        updateModalFundingDisplay(priceDisplay, lessonOption, durationNum);

        if (dayPicker.dataset.isEmailVerified === 'false') {
            syncBookingVerificationState(dayPicker, slotBtn, lessonOption);
            if (verificationAlert) {
                verificationAlert.classList.remove('d-none');
            }
            const alertTextEl = document.getElementById('modalVerificationAlertText');
            if (alertTextEl) {
                const tz = dayPicker.dataset.viewerTimezone || '';
                const slotSummary = `${slotBtn.dataset.weekday || ''} at ${slotBtn.dataset.start || ''}`.trim();
                alertTextEl.textContent = `Email verification is required before confirming your ${slotSummary}${tz ? ` (${tz})` : ''} slot. We saved this time—click the verification link in your inbox or resend it below.`;
            }
            confirmBtn.disabled = true;
        }

        modal.show();
    }

    document.addEventListener('click', (e) => {
        const slotBtn = e.target.closest('.slot-open');
        if (!slotBtn) return;
        openConfirmModalForSlot(slotBtn);
    });

    function applyPreselectedSlot(autoOpen) {
        const targetStartAt = dayPicker.dataset.preselectedStartAt || '';
        if (!targetStartAt) return;
        const preselectedBtn = findSlotButtonByStartAt(dayPicker, targetStartAt);
        if (!preselectedBtn) return;
        preselectedBtn.classList.add('slot-preselected');
        syncMobileDayStrip(dayPicker);
        if (autoOpen) {
            openConfirmModalForSlot(preselectedBtn);
        }
    }

    applyPreselectedSlot(dayPicker.dataset.isEmailVerified === 'true');

    if (typeof document.addEventListener === 'function') {
        document.addEventListener('tutor:email-verified', () => {
            dayPicker.dataset.isEmailVerified = 'true';
            resetVerificationAlert();
            updateModalFundingDisplay();
            applyPreselectedSlot(true);
        });
    }

    const modalSourceSelect = document.getElementById('bookingPaymentSourceSelector');
    if (modalSourceSelect && modalSourceSelect.dataset.fundingBound !== 'true') {
        modalSourceSelect.dataset.fundingBound = 'true';
        modalSourceSelect.addEventListener('change', () => {
            updateModalFundingDisplay();
        });
    }

    modalEl.addEventListener('hidden.bs.modal', () => {
        resetVerificationAlert();
        resetInsufficientBalanceAlert();
    });

    function resetConfirmBtn(disabled = false) {
        confirmBtn.disabled = disabled;
        confirmBtn.textContent = 'Next';
    }

    function promptTermsBeforeBooking() {
        modal.hide();
        return openTermsAcceptanceModal(submitBooking);
    }

    async function submitBooking() {
        const startAtVal = confirmBtn.dataset.startAt;
        const lessonOptionVal = confirmBtn.dataset.lessonOption;
        const studentPackageIdVal = confirmBtn.dataset.studentPackageId;
        if (!startAtVal || !lessonOptionVal) return;

        confirmBtn.disabled = true;
        confirmBtn.textContent = 'Booking...';

        let postBody = `start_at=${encodeURIComponent(startAtVal)}&lesson_option=${encodeURIComponent(lessonOptionVal)}`;
        if (studentPackageIdVal) {
            postBody += `&student_package_id=${encodeURIComponent(studentPackageIdVal)}`;
        }

        try {
            const response = await csrfFetch(bookSlotUrl, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Accept': 'application/json',
                    'X-Requested-With': 'XMLHttpRequest',
                },
                body: postBody,
            });

            let data = null;
            try {
                data = await response.json();
            } catch (jsonErr) {
                // Non-JSON response (e.g. HTML 500 error page)
            }

            if (!response.ok) {
                if (response.status === 403 && data && data.error === 'email_unverified') {
                    if (verificationAlert) {
                        verificationAlert.classList.remove('d-none');
                    }
                    resetConfirmBtn(true);
                    return;
                }

                if (response.status === 403 && data && data.error === 'terms_not_accepted') {
                    dayPicker.dataset.termsAccepted = 'false';
                    const termsModalEl = document.getElementById('termsAcceptanceModal');
                    const renderedVersion = termsModalEl ? termsModalEl.dataset.termsVersion : '';
                    if (
                        data.terms_version
                        && renderedVersion
                        && data.terms_version !== renderedVersion
                    ) {
                        window.location.reload();
                        return;
                    }
                    resetConfirmBtn(false);
                    if (promptTermsBeforeBooking()) {
                        return;
                    }
                }

                if (response.status === 402 && insufficientBalanceAlert) {
                    const topupUrl = (data && data.topup_url) ? data.topup_url : defaultTopupUrl;
                    const rawErrorMsg = (data && data.error)
                        ? String(data.error).trim()
                        : 'Insufficient balance for booking hold';
                    const formattedErrorMsg = /[.!?]$/.test(rawErrorMsg)
                        ? rawErrorMsg
                        : `${rawErrorMsg}.`;
                    if (insufficientBalanceText) {
                        insufficientBalanceText.textContent = `${formattedErrorMsg} Add funds to your wallet to book this lesson.`;
                    }
                    if (modalTopupLink) {
                        modalTopupLink.setAttribute('href', topupUrl);
                        modalTopupLink.classList.remove('d-none');
                    }
                    insufficientBalanceAlert.classList.remove('d-none');
                    resetConfirmBtn(false);
                    modal.show();
                    return;
                }

                const errorMsg = (data && data.error)
                    ? data.error
                    : (response.status >= 500
                        ? 'A server error occurred. Please refresh the page to verify your booking status.'
                        : 'Something went wrong. Please try again.');
                alert(errorMsg);
                resetConfirmBtn(false);
                return;
            }

            modal.hide();
            const successMsg = (data && data.message)
                ? data.message
                : 'Booking request sent — awaiting tutor confirmation.';
            const pendingUrl = (data && data.pending_requests_url)
                ? data.pending_requests_url
                : (dayPicker.dataset.pendingRequestsUrl || '/dashboard/student/#pendingRequestsStrip');

            const bookedBtn = findSlotButtonByStartAt(dayPicker, startAtVal);
            if (bookedBtn) {
                bookedBtn.disabled = true;
                if (bookedBtn.classList) {
                    bookedBtn.classList.remove('slot-open', 'slot-preselected');
                }
            }

            const successBanner = document.getElementById('bookingSuccessBanner');
            if (successBanner) {
                const bannerText = document.getElementById('bookingSuccessBannerText');
                if (bannerText) bannerText.textContent = successMsg;
                const bannerLink = document.getElementById('bookingSuccessBannerLink');
                if (bannerLink && typeof bannerLink.setAttribute === 'function') {
                    bannerLink.setAttribute('href', pendingUrl);
                }
                if (successBanner.classList) successBanner.classList.remove('d-none');
            }
            if (typeof showAppToast === 'function' && document.getElementById('notificationToastContainer')) {
                showAppToast(successMsg, 'success');
            }

            syncBookingUrlState(
                '',
                lessonOptionVal,
                {
                    clearStartAt: true,
                    clearWeekStart: true,
                    clearLessonOption: lessonOptionVal === 'trial',
                },
            );
            window.location.reload();
        } catch (err) {
            alert('Network error. Please check your connection and try again.');
            resetConfirmBtn(false);
        }
    }

    confirmBtn.addEventListener('click', async () => {
        if (!confirmBtn.dataset.startAt || !confirmBtn.dataset.lessonOption) return;

        if (
            dayPicker.dataset.termsRequired === 'true'
            && dayPicker.dataset.termsAccepted !== 'true'
            && promptTermsBeforeBooking()
        ) {
            return;
        }

        await submitBooking();
    });
}

/* --------------------------------------------------------------------------
   5. Lesson Detail Modals, Review Stars & Pending Strip Actions
   -------------------------------------------------------------------------- */
const REVIEW_RATING_LABELS = {
    1: '1/5 · Poor',
    2: '2/5 · Fair',
    3: '3/5 · Good',
    4: '4/5 · Very Good',
    5: '5/5 · Excellent!',
};

function initReviewStarPicker(pickerEl) {
    if (!pickerEl || (pickerEl.dataset && pickerEl.dataset.starPickerInit === 'true')) return;
    if (pickerEl.dataset) {
        pickerEl.dataset.starPickerInit = 'true';
    }

    const feedbackEl = pickerEl.querySelector('#reviewRatingFeedback');
    const radios = Array.from(pickerEl.querySelectorAll('input[type="radio"]'));
    const labels = Array.from(pickerEl.querySelectorAll('.review-star-label'));

    function getSelectedRating() {
        const checked = radios.find(r => r.checked);
        return checked ? parseInt(checked.value, 10) : 0;
    }

    function applyVisualState(hoverRating = 0) {
        const selectedRating = getSelectedRating();
        const activeRating = hoverRating || selectedRating;

        labels.forEach((label, idx) => {
            const ratingVal = parseInt(label.dataset && label.dataset.rating, 10) || (idx + 1);
            label.classList.toggle('is-hovered', hoverRating > 0 && ratingVal <= hoverRating);
            label.classList.toggle('is-filled', ratingVal <= selectedRating);
        });

        if (feedbackEl) {
            feedbackEl.textContent = activeRating ? (REVIEW_RATING_LABELS[activeRating] || `${activeRating}/5`) : 'Select a rating';
        }
    }

    labels.forEach((label, idx) => {
        const ratingVal = parseInt(label.dataset && label.dataset.rating, 10) || (idx + 1);
        label.addEventListener('mouseenter', () => applyVisualState(ratingVal));
        label.addEventListener('focus', () => applyVisualState(ratingVal));
    });

    pickerEl.addEventListener('mouseleave', () => applyVisualState(0));
    radios.forEach((radio) => {
        radio.addEventListener('change', () => applyVisualState(0));
    });

    applyVisualState(0);
}

function loadLessonDetailModal(url, modalEl, modalBodyEl, modalInstance) {
    if (!url || !modalEl || !modalBodyEl || !modalInstance) return;
    modalBodyEl.innerHTML = '<p class="text-muted text-center py-3">Loading...</p>';
    modalInstance.show();

    fetch(url)
        .then(res => res.text())
        .then(html => {
            modalBodyEl.innerHTML = html;
            initReviewStarPicker(modalBodyEl.querySelector('#reviewRatingPicker'));
        })
        .catch(() => {
            modalBodyEl.innerHTML = '<p class="text-danger text-center py-3">Something went wrong. Please try again.</p>';
        });
}

if (typeof window !== 'undefined') {
    window.loadLessonDetailModal = loadLessonDetailModal;
}

function initPendingRequestsStrip(doc = typeof document !== 'undefined' ? document : null) {
    const documentRef = doc || (typeof document !== 'undefined' ? document : null);
    if (!documentRef) return;

    const strip = documentRef.getElementById('pendingRequestsStrip');
    if (!strip || (strip.dataset && strip.dataset.pendingStripInit === 'true')) return;
    if (strip.dataset) {
        strip.dataset.pendingStripInit = 'true';
    }

    strip.addEventListener('click', async (e) => {
        const cancelTrigger = e.target.closest('.btn-cancel-pending-request');
        if (cancelTrigger) {
            const card = cancelTrigger.closest('.pending-request-card');
            const confirmPanel = card && card.querySelector('.pending-request-confirm');
            if (confirmPanel) {
                cancelTrigger.classList.add('d-none');
                confirmPanel.classList.remove('d-none');
            }
            return;
        }

        const abortBtn = e.target.closest('.btn-abort-pending-cancel');
        if (abortBtn) {
            const card = abortBtn.closest('.pending-request-card');
            const confirmPanel = card && card.querySelector('.pending-request-confirm');
            const origBtn = card && card.querySelector('.btn-cancel-pending-request');
            if (confirmPanel) confirmPanel.classList.add('d-none');
            if (origBtn) origBtn.classList.remove('d-none');
            return;
        }

        const confirmBtn = e.target.closest('.btn-confirm-pending-cancel');
        if (confirmBtn) {
            const card = confirmBtn.closest('.pending-request-card');
            const cancelUrl = confirmBtn.dataset && confirmBtn.dataset.cancelUrl;
            if (!cancelUrl) return;

            confirmBtn.disabled = true;
            try {
                const response = await csrfFetch(cancelUrl, { method: 'POST' });
                if (!response.ok) {
                    let errMsg = 'Could not cancel request. Please try again.';
                    try {
                        const errData = await response.json();
                        if (errData && errData.error) errMsg = errData.error;
                    } catch (_) {}
                    showAppToast(errMsg, 'danger', documentRef);
                    confirmBtn.disabled = false;
                    return;
                }

                if (card) card.remove();
                const remaining = strip.querySelectorAll('.pending-request-card').length;
                const countEl = documentRef.getElementById('pendingRequestsCount');
                if (countEl) countEl.textContent = String(remaining);
                if (remaining === 0) {
                    strip.classList.add('d-none');
                    const pendingOnlyEmpty = documentRef.getElementById('pendingOnlyEmptyState');
                    if (pendingOnlyEmpty) {
                        if (typeof window !== 'undefined' && window.location && typeof window.location.reload === 'function') {
                            window.location.reload();
                            return;
                        }
                        pendingOnlyEmpty.classList.add('d-none');
                    }
                }
                showAppToast('Lesson request cancelled and hold released.', 'success', documentRef);
            } catch (_) {
                showAppToast('Network error. Please try again.', 'danger', documentRef);
                confirmBtn.disabled = false;
            }
            return;
        }

        if (e.target.closest('.pending-request-actions, button, a')) return;
        const card = e.target.closest('.pending-request-card');
        if (!card) return;
        const modalEl = documentRef.getElementById('lessonDetailModal');
        if (!modalEl || typeof bootstrap === 'undefined' || !bootstrap.Modal) return;

        const modalBody = documentRef.getElementById('lessonDetailModalBody');
        const urlTemplate = modalEl.dataset && modalEl.dataset.url;
        if (!modalBody || !urlTemplate) return;

        const modalInstance = bootstrap.Modal.getOrCreateInstance(modalEl);
        const url = urlTemplate.replace('/0/', `/${card.dataset.bookingId}/`);
        loadLessonDetailModal(url, modalEl, modalBody, modalInstance);
    });
}

function initLessonDetailModalManager() {
    const modalEl = document.getElementById('lessonDetailModal');
    if (!modalEl) return;

    const modalBody = document.getElementById('lessonDetailModalBody');
    const urlTemplate = modalEl.dataset.url;
    const modalInstance = bootstrap.Modal.getOrCreateInstance(modalEl);
    let hasChanges = false;

    // Open detail from lesson card (Dashboard) or chat Next Lesson summary
    document.addEventListener('click', (e) => {
        if (e.target.closest('.btn-join-lesson, .btn-set-meeting-link')) return;
        const card = e.target.closest('.lesson-card, .chat-lesson-summary-btn');
        if (!card) return;

        const bookingId = card.dataset.bookingId;
        const url = urlTemplate.replace('/0/', `/${bookingId}/`);
        loadLessonDetailModal(url, modalEl, modalBody, modalInstance);
    });

    // Delegate Modal Actions (Cancel, Complete, Not Held, Request Cancellation, Open Dispute)
    modalBody.addEventListener('click', async (e) => {
        const confirmActionConfigs = [
            {
                trigger: '#cancelLessonBtn',
                panel: '#cancelLessonConfirm',
                abort: '#abortCancelLessonBtn',
                confirm: '#confirmCancelLessonBtn',
                urlAttr: 'cancelUrl',
            },
            {
                trigger: '#requestCancellationBtn',
                panel: '#requestCancellationConfirm',
                abort: '#abortRequestCancellationBtn',
                confirm: '#confirmRequestCancellationBtn',
                urlAttr: 'requestUrl',
            },
            {
                trigger: '#openDisputeBtn',
                panel: '#openDisputeConfirm',
                abort: '#abortOpenDisputeBtn',
                confirm: '#confirmOpenDisputeBtn',
                urlAttr: 'disputeUrl',
                getPostOptions: () => {
                    const reasonInput = document.getElementById('disputeReasonInput');
                    const errorEl = document.getElementById('openDisputeError');
                    const reason = reasonInput ? reasonInput.value.trim() : '';
                    if (!reason) {
                        if (errorEl) {
                            errorEl.textContent = 'Please provide a reason for opening this dispute.';
                            errorEl.classList.remove('d-none');
                        }
                        if (reasonInput) reasonInput.focus();
                        return null;
                    }
                    if (errorEl) {
                        errorEl.textContent = '';
                        errorEl.classList.add('d-none');
                    }
                    return {
                        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                        body: `reason=${encodeURIComponent(reason)}`,
                    };
                },
            },
            {
                trigger: '#completeLessonBtn',
                panel: '#completeLessonConfirm',
                abort: '#abortCompleteLessonBtn',
                confirm: '#confirmCompleteLessonBtn',
                urlAttr: 'completeUrl',
                getPostOptions: () => {
                    const noteInput = document.getElementById('completionNoteInput');
                    const note = noteInput ? noteInput.value : '';
                    return {
                        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                        body: `note=${encodeURIComponent(note)}`,
                    };
                },
            },
            {
                trigger: '#markNotHeldBtn',
                panel: '#markNotHeldConfirm',
                abort: '#abortMarkNotHeldBtn',
                confirm: '#confirmMarkNotHeldBtn',
                urlAttr: 'notHeldUrl',
                getPostOptions: (btn) => {
                    const faultParty = btn.dataset.faultParty;
                    return faultParty
                        ? {
                            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                            body: `fault_party=${encodeURIComponent(faultParty)}`,
                        }
                        : {};
                },
            },
        ];

        for (const cfg of confirmActionConfigs) {
            const triggerBtn = e.target.closest(cfg.trigger);
            if (triggerBtn) {
                const confirmPanel = modalBody.querySelector(cfg.panel) || document.querySelector(cfg.panel);
                if (confirmPanel) {
                    triggerBtn.classList.add('d-none');
                    confirmPanel.classList.remove('d-none');
                }
                return;
            }

            if (e.target.closest(cfg.abort)) {
                const confirmPanel = modalBody.querySelector(cfg.panel) || document.querySelector(cfg.panel);
                const origBtn = modalBody.querySelector(cfg.trigger) || document.querySelector(cfg.trigger);
                const disputeErrorEl = document.getElementById('openDisputeError');
                if (disputeErrorEl) {
                    disputeErrorEl.textContent = '';
                    disputeErrorEl.classList.add('d-none');
                }
                if (confirmPanel) confirmPanel.classList.add('d-none');
                if (origBtn) origBtn.classList.remove('d-none');
                return;
            }

            const confirmBtn = e.target.closest(cfg.confirm);
            if (confirmBtn) {
                const extraOptions = cfg.getPostOptions ? cfg.getPostOptions(confirmBtn) : {};
                if (extraOptions === null) return;
                await handleModalPostAction(confirmBtn, confirmBtn.dataset[cfg.urlAttr], extraOptions);
                return;
            }
        }

        // 5. Toggle Lesson Note edit mode
        const editNoteTrigger = e.target.closest('#editLessonNoteBtn, #addLessonNoteBtn');
        if (editNoteTrigger) {
            const editForm = document.getElementById('lessonNoteEditForm');
            const noteDisplayEl = document.getElementById('lessonNoteDisplay');
            const noteEmptyEl = document.getElementById('lessonNoteEmptyPrompt');
            const editBtn = document.getElementById('editLessonNoteBtn');
            const errorEl = document.getElementById('lessonNoteError');
            const noteInput = document.getElementById('lessonNoteInput');
            const noteTextEl = document.getElementById('lessonNoteText');

            if (editForm) {
                editForm.classList.remove('d-none');
                if (noteDisplayEl) noteDisplayEl.classList.add('d-none');
                if (noteEmptyEl) noteEmptyEl.classList.add('d-none');
                if (editBtn) editBtn.classList.add('d-none');
                if (errorEl) {
                    errorEl.classList.add('d-none');
                    errorEl.textContent = '';
                }
                if (noteInput) {
                    noteInput.value = noteTextEl ? noteTextEl.textContent.trim() : '';
                    noteInput.focus();
                }
            }
            return;
        }

        // 6. Cancel Lesson Note edit
        const cancelNoteBtn = e.target.closest('#cancelLessonNoteBtn');
        if (cancelNoteBtn) {
            const editForm = document.getElementById('lessonNoteEditForm');
            const noteDisplayEl = document.getElementById('lessonNoteDisplay');
            const noteEmptyEl = document.getElementById('lessonNoteEmptyPrompt');
            const editBtn = document.getElementById('editLessonNoteBtn');
            const errorEl = document.getElementById('lessonNoteError');
            const noteInput = document.getElementById('lessonNoteInput');
            const noteTextEl = document.getElementById('lessonNoteText');

            const currentNote = noteTextEl ? noteTextEl.textContent.trim() : '';
            if (noteInput) noteInput.value = currentNote;
            if (errorEl) {
                errorEl.classList.add('d-none');
                errorEl.textContent = '';
            }
            if (editForm) editForm.classList.add('d-none');

            if (currentNote) {
                if (noteDisplayEl) noteDisplayEl.classList.remove('d-none');
                if (editBtn) editBtn.classList.remove('d-none');
                if (noteEmptyEl) noteEmptyEl.classList.add('d-none');
            } else {
                if (noteDisplayEl) noteDisplayEl.classList.add('d-none');
                if (editBtn) editBtn.classList.add('d-none');
                if (noteEmptyEl) noteEmptyEl.classList.remove('d-none');
            }
            return;
        }

        // 7. Save Lesson Note
        const saveNoteBtn = e.target.closest('#saveLessonNoteBtn');
        if (saveNoteBtn) {
            const noteSection = document.getElementById('lessonNoteSection');
            if (!noteSection) return;
            const updateUrl = noteSection.dataset.updateUrl;
            const noteInput = document.getElementById('lessonNoteInput');
            const note = noteInput ? noteInput.value.trim() : '';
            const errorEl = document.getElementById('lessonNoteError');
            const cancelBtn = document.getElementById('cancelLessonNoteBtn');

            if (errorEl) {
                errorEl.classList.add('d-none');
                errorEl.textContent = '';
            }

            if (note.length > 2000) {
                if (errorEl) {
                    errorEl.textContent = 'Lesson note cannot exceed 2,000 characters.';
                    errorEl.classList.remove('d-none');
                }
                return;
            }

            saveNoteBtn.disabled = true;
            if (cancelBtn) cancelBtn.disabled = true;
            const originalSaveText = saveNoteBtn.textContent;
            saveNoteBtn.textContent = 'Saving...';

            try {
                const response = await csrfFetch(updateUrl, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                    body: `note=${encodeURIComponent(note)}`
                });
                let data = null;
                try {
                    data = await response.json();
                } catch (jsonErr) {}

                if (!response.ok) {
                    const errorMsg = (data && data.error) || 'Failed to update lesson note. Please try again.';
                    if (errorEl) {
                        errorEl.textContent = errorMsg;
                        errorEl.classList.remove('d-none');
                    } else {
                        showAppToast(errorMsg, 'danger');
                    }
                    saveNoteBtn.disabled = false;
                    if (cancelBtn) cancelBtn.disabled = false;
                    saveNoteBtn.textContent = originalSaveText;
                    return;
                }

                hasChanges = true;
                saveNoteBtn.disabled = false;
                if (cancelBtn) cancelBtn.disabled = false;
                saveNoteBtn.textContent = originalSaveText;

                const savedNote = (data && data.note !== undefined) ? data.note : note;
                const noteTextEl = document.getElementById('lessonNoteText');
                const noteDisplayEl = document.getElementById('lessonNoteDisplay');
                const noteEmptyEl = document.getElementById('lessonNoteEmptyPrompt');
                const editBtn = document.getElementById('editLessonNoteBtn');
                const editForm = document.getElementById('lessonNoteEditForm');
                const feedbackEl = document.getElementById('lessonNoteFeedback');

                if (noteTextEl) {
                    noteTextEl.textContent = savedNote;
                }
                if (noteInput) {
                    noteInput.value = savedNote;
                }

                if (editForm) editForm.classList.add('d-none');

                if (savedNote) {
                    if (noteDisplayEl) noteDisplayEl.classList.remove('d-none');
                    if (editBtn) editBtn.classList.remove('d-none');
                    if (noteEmptyEl) noteEmptyEl.classList.add('d-none');
                } else {
                    if (noteDisplayEl) noteDisplayEl.classList.add('d-none');
                    if (editBtn) editBtn.classList.add('d-none');
                    if (noteEmptyEl) noteEmptyEl.classList.remove('d-none');
                }

                if (feedbackEl) {
                    feedbackEl.classList.remove('d-none');
                    setTimeout(() => {
                        feedbackEl.classList.add('d-none');
                    }, 2500);
                }
            } catch (err) {
                if (errorEl) {
                    errorEl.textContent = 'Network error. Please try again.';
                    errorEl.classList.remove('d-none');
                } else {
                    showAppToast('Network error. Please try again.', 'danger');
                }
                saveNoteBtn.disabled = false;
                if (cancelBtn) cancelBtn.disabled = false;
                saveNoteBtn.textContent = originalSaveText;
            }
            return;
        }
    });

    async function handleModalPostAction(btn, url, extraOptions = {}) {
        btn.disabled = true;
        try {
            const response = await csrfFetch(url, { method: 'POST', ...extraOptions });
            if (!response.ok) {
                let errMsg = 'Something went wrong. Please try again.';
                try {
                    const errData = await response.json();
                    if (errData && errData.error) errMsg = errData.error;
                } catch (_) {}
                showAppToast(errMsg, 'danger');
                btn.disabled = false;
                return;
            }
            hasChanges = true;
            modalInstance.hide();
        } catch (err) {
            showAppToast('Network error. Please try again.', 'danger');
            btn.disabled = false;
        }
    }

    // Student Review Form Submit
    modalBody.addEventListener('submit', async (e) => {
        const form = e.target.closest('#reviewForm');
        if (!form) return;
        e.preventDefault();

        const submitBtn = form.querySelector('button[type="submit"]');
        submitBtn.disabled = true;
        submitBtn.textContent = 'Submitting...';

        try {
            const response = await csrfFetch(form.action, {
                method: 'POST',
                body: new FormData(form),
            });
            let data = null;
            try {
                data = await response.json();
            } catch (jsonErr) {}

            if (!response.ok) {
                showAppToast((data && data.error) || 'Something went wrong. Please try again.', 'danger');
                submitBtn.disabled = false;
                submitBtn.textContent = 'Submit Review';
                return;
            }

            modalInstance.hide();
            window.location.reload();
        } catch (err) {
            showAppToast('Network error. Please try again.', 'danger');
            submitBtn.disabled = false;
            submitBtn.textContent = 'Submit Review';
        }
    });

    // Auto-reload on dismissal if changes occurred
    modalEl.addEventListener('hidden.bs.modal', () => {
        if (hasChanges) window.location.reload();
    });
}

/* --------------------------------------------------------------------------
   6. Teacher Requests Modal & Badges
   -------------------------------------------------------------------------- */
const processedLessonRequestNotificationIds = new Set();

function resetProcessedNotificationIds() {
    processedLessonRequestNotificationIds.clear();
}

function getLessonRequestsBadge(doc = typeof document !== 'undefined' ? document : null) {
    if (!doc) return null;
    return doc.getElementById('lessonRequestsBadge') || doc.querySelector('#openLessonRequestsBtn .badge-count');
}

function getLessonRequestsBadgeCount(customBadgeEl) {
    const badge = customBadgeEl || getLessonRequestsBadge();
    if (!badge) return 0;
    const num = parseInt(badge.textContent, 10);
    return Math.max(0, isNaN(num) ? 0 : num);
}

function updateLessonRequestsBadge(count, customBadgeEl) {
    const badge = customBadgeEl || getLessonRequestsBadge();
    if (!badge) return 0;

    const num = parseInt(count, 10);
    const boundedCount = Math.max(0, isNaN(num) ? 0 : num);
    badge.textContent = String(boundedCount);

    if (boundedCount > 0) {
        badge.classList.remove('d-none');
    } else {
        badge.classList.add('d-none');
    }
    return boundedCount;
}

function handleLessonRequestNotification(payload, options = {}) {
    const notification = (payload && payload.detail) ? payload.detail : payload;
    if (!notification) return;

    const eventType = notification.event_type;
    const isIncrement = eventType === 'booking_requested' || eventType === 'cancellation_requested';
    const isDecrement = eventType === 'booking_expired';
    if (!isIncrement && !isDecrement) return;

    const processedIds = options.processedIds || processedLessonRequestNotificationIds;
    if (notification.id !== undefined && notification.id !== null) {
        if (processedIds.has(notification.id)) {
            return;
        }
        processedIds.add(notification.id);
    }

    const badge = options.badgeEl || getLessonRequestsBadge();
    const currentCount = getLessonRequestsBadgeCount(badge);

    if (isIncrement) {
        updateLessonRequestsBadge(currentCount + 1, badge);
    } else if (isDecrement) {
        updateLessonRequestsBadge(currentCount - 1, badge);
    }
}

function initLessonRequestsManager(doc = typeof document !== 'undefined' ? document : null) {
    const documentRef = doc || (typeof document !== 'undefined' ? document : null);
    if (!documentRef) return;

    const modalEl = documentRef.getElementById('lessonRequestsModal');
    const badge = getLessonRequestsBadge(documentRef);

    if (typeof documentRef.addEventListener === 'function' && !documentRef._lessonRequestsNotificationListenerAttached) {
        documentRef.addEventListener('tutor:notification', (event) => {
            handleLessonRequestNotification(event && event.detail ? event.detail : null, {
                badgeEl: getLessonRequestsBadge(documentRef),
            });
        });
        documentRef._lessonRequestsNotificationListenerAttached = true;
    }

    if (!modalEl) return;

    const modalBody = documentRef.getElementById('lessonRequestsModalBody') || modalEl.querySelector('#lessonRequestsModalBody');
    const url = modalEl.dataset.url;
    const respondUrlTemplate = modalEl.dataset.respondUrl;
    let hasChanges = false;

    modalEl.addEventListener('show.bs.modal', () => {
        if (modalBody) {
            modalBody.innerHTML = '<p class="text-muted text-center py-3">Loading...</p>';
        }
        fetch(url)
            .then(res => res.text())
            .then(html => {
                if (modalBody) {
                    modalBody.innerHTML = html;
                    const count = modalBody.querySelectorAll('.request-item').length;
                    const currentBadge = getLessonRequestsBadge(documentRef);
                    updateLessonRequestsBadge(count, currentBadge);
                }
            })
            .catch(() => {
                if (modalBody) {
                    modalBody.innerHTML = '<p class="text-danger text-center py-3">Something went wrong. Please try again.</p>';
                }
            });
    });

    if (modalBody) {
        modalBody.addEventListener('click', async (e) => {
            const abortDeclineBtn = e.target.closest('.btn-abort-decline');
            if (abortDeclineBtn) {
                const item = abortDeclineBtn.closest('.request-item');
                const confirmPanel = item && item.querySelector('.request-decline-confirm');
                const actionsRow = item && item.querySelector('.request-actions');
                if (confirmPanel) confirmPanel.classList.add('d-none');
                if (actionsRow) actionsRow.classList.remove('d-none');
                return;
            }

            const confirmDeclineBtn = e.target.closest('.btn-confirm-decline');
            const btn = confirmDeclineBtn || e.target.closest('.btn-accept, .btn-decline');
            if (!btn) return;

            const item = btn.closest('.request-item');
            const isDeclineTrigger = btn.classList.contains('btn-decline');
            if (isDeclineTrigger && item) {
                const confirmPanel = item.querySelector('.request-decline-confirm');
                if (confirmPanel) {
                    const actionsRow = item.querySelector('.request-actions');
                    if (actionsRow) actionsRow.classList.add('d-none');
                    confirmPanel.classList.remove('d-none');
                    return;
                }
            }

            const isDecline = isDeclineTrigger || btn.classList.contains('btn-confirm-decline');
            const bookingId = btn.dataset.bookingId || (item && item.dataset.bookingId);
            const action = isDecline ? 'decline' : 'accept';
            const reqUrl = respondUrlTemplate ? respondUrlTemplate.replace('/0/', `/${bookingId}/`) : '';

            btn.disabled = true;

            try {
                const response = await csrfFetch(reqUrl, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                    body: `action=${action}`,
                });

                if (!response.ok) {
                    showAppToast('Something went wrong. Please try again.', 'danger', documentRef);
                    btn.disabled = false;
                    return;
                }

                let responseData = null;
                try {
                    responseData = await response.json();
                } catch (_) {}

                item.remove();
                hasChanges = true;

                const currentBadge = getLessonRequestsBadge(documentRef);
                const currentCount = getLessonRequestsBadgeCount(currentBadge);
                updateLessonRequestsBadge(currentCount - 1, currentBadge);

                // Reconcile topbar notification bell & dropdown via decoupled event
                if (responseData && typeof documentRef.dispatchEvent === 'function') {
                    documentRef.dispatchEvent(new CustomEvent('tutor:notification:read', {
                        detail: {
                            type: 'notification_read',
                            notification_ids: responseData.marked_notification_ids || [],
                            unread_count: responseData.unread_notifications_count,
                        },
                    }));
                }

                const remainingItems = modalBody.querySelectorAll('.request-item');
                if (remainingItems.length === 0) {
                    modalBody.innerHTML = '<div class="empty-state"><p>No pending lesson requests.</p></div>';
                }
            } catch (err) {
                showAppToast('Network error. Please try again.', 'danger', documentRef);
                btn.disabled = false;
            }
        });
    }

    modalEl.addEventListener('hidden.bs.modal', () => {
        if (hasChanges && typeof window !== 'undefined' && window.location) window.location.reload();
    });
}

/* --------------------------------------------------------------------------
   7. Regular Schedule: Cal.com-Style Horizontal Glass Rows (PR-R2-06)
   -------------------------------------------------------------------------- */
const DAY_LABELS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const DAY_FULL_LABELS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

function buildTimeSlotValues() {
    const slots = [];
    for (let hour = 0; hour < 24; hour++) {
        for (const minute of [0, 30]) {
            slots.push(`${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`);
        }
    }
    return slots;
}

const TIME_SLOT_VALUES = buildTimeSlotValues();

function timeToMinutes(hhmm) {
    if (!hhmm || !hhmm.includes(':')) return 0;
    const [h, m] = hhmm.split(':').map(Number);
    return h * 60 + m;
}

function minutesToTime(totalMinutes) {
    const clamped = Math.max(0, Math.min(23 * 60 + 30, totalMinutes));
    const h = Math.floor(clamped / 60);
    const m = clamped % 60;
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}

function populateTimeSelect(selectEl, selectedValue, documentRef) {
    selectEl.innerHTML = '';
    TIME_SLOT_VALUES.forEach((val) => {
        const opt = documentRef.createElement('option');
        opt.value = val;
        opt.textContent = val;
        if (val === selectedValue) {
            opt.selected = true;
            if (typeof opt.setAttribute === 'function') opt.setAttribute('selected', 'selected');
        }
        selectEl.appendChild(opt);
    });
    selectEl.value = selectedValue || TIME_SLOT_VALUES[0];
}

function extractScheduleErrorMessage(data, fallback = 'Something went wrong. Please try again.') {
    if (!data || !data.error) return fallback;
    if (typeof data.error === 'string') return data.error;
    if (typeof data.error === 'object') {
        for (const val of Object.values(data.error)) {
            if (Array.isArray(val) && val.length > 0) return String(val[0]);
            if (typeof val === 'string' && val.trim()) return val;
        }
    }
    return fallback;
}

function findNextAvailableRange(ranges) {
    if (!ranges || ranges.length === 0) {
        return { start: '09:00', end: '17:00' };
    }
    const sorted = [...ranges]
        .map((r) => ({ start: timeToMinutes(r.start), end: timeToMinutes(r.end) }))
        .sort((a, b) => a.start - b.start);

    const maxEnd = 23 * 60 + 30;
    const lastEnd = sorted[sorted.length - 1].end;
    if (lastEnd + 30 <= maxEnd) {
        return {
            start: minutesToTime(lastEnd),
            end: minutesToTime(Math.min(lastEnd + 60, maxEnd)),
        };
    }

    for (let cursor = 0; cursor <= maxEnd - 30; cursor += 30) {
        const candidateEnd = Math.min(cursor + 60, maxEnd);
        const overlaps = sorted.some((r) => cursor < r.end && candidateEnd > r.start);
        if (!overlaps && candidateEnd > cursor) {
            return { start: minutesToTime(cursor), end: minutesToTime(candidateEnd) };
        }
    }
    return null;
}

function setScheduleAlert(el, msg) {
    if (!el) return;
    el.textContent = msg;
    el.classList.remove('d-none');
}

function clearScheduleAlert(el) {
    if (!el) return;
    el.textContent = '';
    el.classList.add('d-none');
}

function renderScheduleStatusText(container, text, className, documentRef) {
    container.innerHTML = '';
    const p = documentRef.createElement('p');
    p.className = className;
    p.textContent = text;
    container.appendChild(p);
}

function buildTimeRangeSelects(documentRef, {
    startValue,
    endValue,
    startClass,
    endClass,
    startLabel,
    endLabel,
}) {
    const startSel = documentRef.createElement('select');
    startSel.className = `form-select form-select-sm schedule-time-select ${startClass}`;
    startSel.setAttribute('aria-label', startLabel);
    populateTimeSelect(startSel, startValue, documentRef);

    const sep = documentRef.createElement('span');
    sep.className = 'schedule-range-sep';
    sep.setAttribute('aria-hidden', 'true');
    sep.textContent = '–';

    const endSel = documentRef.createElement('select');
    endSel.className = `form-select form-select-sm schedule-time-select ${endClass}`;
    endSel.setAttribute('aria-label', endLabel);
    populateTimeSelect(endSel, endValue, documentRef);

    return { startSel, sep, endSel };
}

function dispatchAvailabilityUpdated(documentRef, windowRef, detail = {}) {
    if (!documentRef || typeof documentRef.dispatchEvent !== 'function') return;
    const EventCtor = (windowRef && windowRef.CustomEvent) || (typeof CustomEvent !== 'undefined' ? CustomEvent : null);
    if (EventCtor) {
        documentRef.dispatchEvent(new EventCtor('availability:updated', { detail }));
    } else {
        documentRef.dispatchEvent({ type: 'availability:updated', detail });
    }
}

function parseIsoDateParts(isoStr) {
    if (!isoStr || typeof isoStr !== 'string') return null;
    const parts = isoStr.split('-').map(Number);
    if (parts.length !== 3 || parts.some((n) => !Number.isFinite(n))) return null;
    return { year: parts[0], month: parts[1], day: parts[2] };
}

function formatIsoDate(year, month, day) {
    return `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

function getMonthDaysCount(year, month) {
    return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

function getMondayBasedWeekday(year, month, day) {
    return (new Date(Date.UTC(year, month, day)).getUTCDay() + 6) % 7;
}

function shiftCalendarMonth(year, month, delta) {
    const totalMonths = year * 12 + (month - 1) + delta;
    return {
        year: Math.floor(totalMonths / 12),
        month: (totalMonths % 12) + 1,
    };
}

function formatCalendarMonthLabel(year, month) {
    return new Date(Date.UTC(year, month - 1, 1)).toLocaleDateString('en-US', {
        month: 'long',
        year: 'numeric',
        timeZone: 'UTC',
    });
}

function formatShortIsoDate(isoStr) {
    const parts = parseIsoDateParts(isoStr);
    if (!parts) return isoStr || '';
    return new Date(Date.UTC(parts.year, parts.month - 1, parts.day)).toLocaleDateString('en-US', {
        month: 'short',
        day: 'numeric',
        timeZone: 'UTC',
    });
}

function formatFullIsoDate(isoStr) {
    const parts = parseIsoDateParts(isoStr);
    if (!parts) return isoStr || '';
    return new Date(Date.UTC(parts.year, parts.month - 1, parts.day)).toLocaleDateString('en-US', {
        weekday: 'short',
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        timeZone: 'UTC',
    });
}

function countInclusiveDays(startIso, endIso) {
    const s = parseIsoDateParts(startIso);
    const e = parseIsoDateParts(endIso);
    if (!s || !e) return 0;
    const msPerDay = 24 * 60 * 60 * 1000;
    const utcS = Date.UTC(s.year, s.month - 1, s.day);
    const utcE = Date.UTC(e.year, e.month - 1, e.day);
    return Math.round((utcE - utcS) / msPerDay) + 1;
}

function initScheduleModal(
    documentRef = typeof document !== 'undefined' ? document : null,
    windowRef = typeof window !== 'undefined' ? window : null
) {
    if (!documentRef) return;
    const modalEl = documentRef.getElementById('scheduleModal');
    if (!modalEl) return;

    const url = modalEl.dataset.url;
    const addUrl = modalEl.dataset.addUrl;
    const deleteUrlTemplate = modalEl.dataset.deleteUrl;
    const rowsContainer = documentRef.getElementById('regularScheduleRows');
    const errorEl = documentRef.getElementById('regularScheduleError');
    if (!rowsContainer) return;

    let scheduleData = { '0': [], '1': [], '2': [], '3': [], '4': [], '5': [], '6': [] };
    let openCopyDay = null;
    let isBusy = false;

    const showError = (msg) => setScheduleAlert(errorEl, msg);
    const clearError = () => clearScheduleAlert(errorEl);

    function sortDayRanges(dayKey) {
        if (!scheduleData[dayKey]) scheduleData[dayKey] = [];
        scheduleData[dayKey].sort((a, b) => a.start.localeCompare(b.start));
    }

    async function fetchSchedule() {
        clearError();
        renderScheduleStatusText(rowsContainer, 'Loading...', 'text-muted text-center py-3 mb-0', documentRef);

        try {
            const res = await fetch(url);
            if (!res.ok) throw new Error('Load failed');
            const data = await res.json();
            scheduleData = { '0': [], '1': [], '2': [], '3': [], '4': [], '5': [], '6': [], ...data };
            for (let d = 0; d < 7; d++) sortDayRanges(String(d));
            renderRows();
        } catch (err) {
            renderScheduleStatusText(
                rowsContainer,
                'Could not load your regular schedule. Please try again.',
                'text-danger text-center py-3 mb-0',
                documentRef
            );
        }
    }

    function buildCopyPopover(sourceDay) {
        const popover = documentRef.createElement('div');
        popover.className = 'schedule-copy-popover';
        popover.setAttribute('role', 'dialog');
        popover.setAttribute('aria-label', `Copy ${DAY_FULL_LABELS[sourceDay]} hours`);

        const header = documentRef.createElement('div');
        header.className = 'schedule-copy-popover-header';
        const title = documentRef.createElement('span');
        title.className = 'small fw-semibold';
        title.textContent = `Copy ${DAY_LABELS[sourceDay]} hours to:`;
        const weekdaysBtn = documentRef.createElement('button');
        weekdaysBtn.type = 'button';
        weekdaysBtn.className = 'schedule-copy-weekdays-btn';
        weekdaysBtn.textContent = 'Weekdays';
        weekdaysBtn.setAttribute('aria-label', 'Select Monday through Friday');
        header.appendChild(title);
        header.appendChild(weekdaysBtn);
        popover.appendChild(header);

        const daysGrid = documentRef.createElement('div');
        daysGrid.className = 'schedule-copy-days-grid';
        const checkboxes = [];
        for (let targetDay = 0; targetDay < 7; targetDay++) {
            if (targetDay === sourceDay) continue;
            const optLabel = documentRef.createElement('label');
            optLabel.className = 'schedule-copy-day-option';
            const cb = documentRef.createElement('input');
            cb.type = 'checkbox';
            cb.className = 'schedule-copy-day-cb';
            cb.value = String(targetDay);
            cb.setAttribute('aria-label', `Copy to ${DAY_FULL_LABELS[targetDay]}`);
            const span = documentRef.createElement('span');
            span.textContent = DAY_FULL_LABELS[targetDay];
            optLabel.appendChild(cb);
            optLabel.appendChild(span);
            daysGrid.appendChild(optLabel);
            checkboxes.push(cb);
        }
        popover.appendChild(daysGrid);

        const copyErr = documentRef.createElement('div');
        copyErr.className = 'schedule-copy-error d-none';
        popover.appendChild(copyErr);

        const footer = documentRef.createElement('div');
        footer.className = 'd-flex justify-content-end gap-2';
        const cancelBtn = documentRef.createElement('button');
        cancelBtn.type = 'button';
        cancelBtn.className = 'btn-minimal btn-sm schedule-copy-cancel-btn';
        cancelBtn.textContent = 'Cancel';
        const applyBtn = documentRef.createElement('button');
        applyBtn.type = 'button';
        applyBtn.className = 'btn btn-primary btn-sm schedule-copy-apply-btn';
        applyBtn.textContent = 'Apply';
        footer.appendChild(cancelBtn);
        footer.appendChild(applyBtn);
        popover.appendChild(footer);

        weekdaysBtn.addEventListener('click', (e) => {
            if (typeof e.stopPropagation === 'function') e.stopPropagation();
            checkboxes.forEach((cb) => {
                const dayIdx = Number(cb.value);
                cb.checked = dayIdx >= 0 && dayIdx <= 4;
            });
            copyErr.classList.add('d-none');
        });

        cancelBtn.addEventListener('click', (e) => {
            if (typeof e.stopPropagation === 'function') e.stopPropagation();
            openCopyDay = null;
            renderRows();
        });

        applyBtn.addEventListener('click', async (e) => {
            if (typeof e.stopPropagation === 'function') e.stopPropagation();
            const targetDays = checkboxes.filter((cb) => cb.checked).map((cb) => cb.value);
            if (targetDays.length === 0) {
                copyErr.textContent = 'Select at least one day.';
                copyErr.classList.remove('d-none');
                return;
            }
            const sourceRanges = scheduleData[String(sourceDay)] || [];
            if (sourceRanges.length === 0) {
                openCopyDay = null;
                renderRows();
                return;
            }

            isBusy = true;
            applyBtn.disabled = true;
            clearError();
            try {
                for (const targetKey of targetDays) {
                    const existing = [...(scheduleData[targetKey] || [])];
                    for (const slot of existing) {
                        const delUrl = deleteUrlTemplate.replace('/0/', `/${slot.id}/`);
                        const delRes = await csrfFetch(delUrl, { method: 'POST' });
                        if (!delRes.ok) throw new Error('Failed to clear target day.');
                    }
                    const newSlots = [];
                    for (const srcSlot of sourceRanges) {
                        const addRes = await csrfFetch(addUrl, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                            body: `day_of_week=${targetKey}&start_time=${srcSlot.start}&end_time=${srcSlot.end}`,
                        });
                        const addData = await addRes.json().catch(() => ({}));
                        if (!addRes.ok) {
                            throw new Error(extractScheduleErrorMessage(addData, 'Failed to copy hours.'));
                        }
                        newSlots.push({ id: addData.id, start: addData.start, end: addData.end });
                    }
                    scheduleData[targetKey] = newSlots;
                    sortDayRanges(targetKey);
                }
                openCopyDay = null;
                renderRows();
                dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'regular_copy' });
                showAppToast(
                    `Copied ${DAY_FULL_LABELS[sourceDay]} hours to ${targetDays.length} day${targetDays.length === 1 ? '' : 's'}.`,
                    'success',
                    documentRef,
                    windowRef
                );
            } catch (err) {
                showError(err.message || 'Could not copy hours. Refreshing schedule.');
                await fetchSchedule();
            } finally {
                isBusy = false;
            }
        });

        return popover;
    }

    function renderRows() {
        rowsContainer.innerHTML = '';

        for (let day = 0; day < 7; day++) {
            const dayKey = String(day);
            const ranges = scheduleData[dayKey] || [];
            const isAvailable = ranges.length > 0;

            const row = documentRef.createElement('div');
            row.className = 'schedule-glass-row';
            if (!isAvailable) row.classList.add('is-day-off');
            if (openCopyDay === day) row.classList.add('has-popover-open');
            row.dataset.day = dayKey;

            // 1. Day Switch + Label
            const dayCol = documentRef.createElement('div');
            dayCol.className = 'schedule-row-day';
            const switchWrap = documentRef.createElement('div');
            switchWrap.className = 'form-check form-switch schedule-day-switch';
            const toggle = documentRef.createElement('input');
            toggle.type = 'checkbox';
            toggle.className = 'form-check-input schedule-day-toggle';
            toggle.id = `scheduleDayToggle-${day}`;
            toggle.setAttribute('role', 'switch');
            toggle.checked = isAvailable;
            toggle.dataset.day = dayKey;
            toggle.setAttribute('aria-label', `Toggle ${DAY_FULL_LABELS[day]} availability`);

            const label = documentRef.createElement('label');
            label.className = 'form-check-label schedule-day-name';
            label.setAttribute('for', toggle.id);
            label.textContent = DAY_LABELS[day];

            switchWrap.appendChild(toggle);
            switchWrap.appendChild(label);
            dayCol.appendChild(switchWrap);
            row.appendChild(dayCol);

            // 2. Time Ranges Column
            const rangesCol = documentRef.createElement('div');
            rangesCol.className = 'schedule-row-ranges';

            if (!isAvailable) {
                const offSpan = documentRef.createElement('span');
                offSpan.className = 'schedule-day-off-label';
                offSpan.textContent = 'Day Off';
                rangesCol.appendChild(offSpan);
            } else {
                ranges.forEach((range, idx) => {
                    const chip = documentRef.createElement('div');
                    chip.className = 'schedule-range-chip';
                    chip.dataset.id = String(range.id);
                    chip.dataset.day = dayKey;

                    const { startSel, sep, endSel } = buildTimeRangeSelects(documentRef, {
                        startValue: range.start,
                        endValue: range.end,
                        startClass: 'schedule-start-select',
                        endClass: 'schedule-end-select',
                        startLabel: `${DAY_FULL_LABELS[day]} slot ${idx + 1} start time`,
                        endLabel: `${DAY_FULL_LABELS[day]} slot ${idx + 1} end time`,
                    });

                    const removeBtn = documentRef.createElement('button');
                    removeBtn.type = 'button';
                    removeBtn.className = 'schedule-remove-range-btn';
                    removeBtn.dataset.id = String(range.id);
                    removeBtn.dataset.day = dayKey;
                    removeBtn.setAttribute('aria-label', `Remove ${DAY_FULL_LABELS[day]} ${range.start} to ${range.end}`);
                    removeBtn.innerHTML = '<i class="bi bi-x-lg" aria-hidden="true"></i>';

                    const handleTimeChange = async () => {
                        if (isBusy) return;
                        const newStart = startSel.value;
                        const newEnd = endSel.value;
                        if (newStart >= newEnd) {
                            showError(`${DAY_FULL_LABELS[day]}: end time must be after start time.`);
                            startSel.value = range.start;
                            endSel.value = range.end;
                            return;
                        }
                        clearError();
                        isBusy = true;
                        startSel.disabled = true;
                        endSel.disabled = true;
                        try {
                            const res = await csrfFetch(addUrl, {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                                body: `day_of_week=${dayKey}&start_time=${newStart}&end_time=${newEnd}&replace_id=${range.id}`,
                            });
                            const data = await res.json().catch(() => ({}));
                            if (!res.ok) {
                                showError(extractScheduleErrorMessage(data, 'Could not update hours.'));
                                startSel.value = range.start;
                                endSel.value = range.end;
                                return;
                            }
                            scheduleData[dayKey] = scheduleData[dayKey].map((r) =>
                                r.id === range.id ? { id: data.id, start: data.start, end: data.end } : r
                            );
                            sortDayRanges(dayKey);
                            renderRows();
                            dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'regular_edit' });
                        } catch (err) {
                            showError('Network error. Please try again.');
                            startSel.value = range.start;
                            endSel.value = range.end;
                        } finally {
                            isBusy = false;
                            startSel.disabled = false;
                            endSel.disabled = false;
                        }
                    };

                    startSel.addEventListener('change', handleTimeChange);
                    endSel.addEventListener('change', handleTimeChange);

                    removeBtn.addEventListener('click', async () => {
                        if (isBusy) return;
                        clearError();
                        isBusy = true;
                        removeBtn.disabled = true;
                        const delUrl = deleteUrlTemplate.replace('/0/', `/${range.id}/`);
                        try {
                            const res = await csrfFetch(delUrl, { method: 'POST' });
                            if (!res.ok) {
                                showError('Could not remove hours. Please try again.');
                                return;
                            }
                            scheduleData[dayKey] = scheduleData[dayKey].filter((r) => r.id !== range.id);
                            if (scheduleData[dayKey].length === 0 && openCopyDay === day) {
                                openCopyDay = null;
                            }
                            renderRows();
                            dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'regular_delete' });
                        } catch (err) {
                            showError('Network error. Please try again.');
                        } finally {
                            isBusy = false;
                            removeBtn.disabled = false;
                        }
                    });

                    chip.appendChild(startSel);
                    chip.appendChild(sep);
                    chip.appendChild(endSel);
                    chip.appendChild(removeBtn);
                    rangesCol.appendChild(chip);
                });
            }
            row.appendChild(rangesCol);

            // 3. Row Actions (+ Add hours, Copy to...)
            const actionsCol = documentRef.createElement('div');
            actionsCol.className = 'schedule-row-actions';

            if (isAvailable) {
                const addHoursBtn = documentRef.createElement('button');
                addHoursBtn.type = 'button';
                addHoursBtn.className = 'btn-minimal btn-sm schedule-add-hours-btn';
                addHoursBtn.dataset.day = dayKey;
                addHoursBtn.setAttribute('aria-label', `Add hours to ${DAY_FULL_LABELS[day]}`);
                addHoursBtn.innerHTML = '<i class="bi bi-plus-lg" aria-hidden="true"></i> Add hours';

                addHoursBtn.addEventListener('click', async () => {
                    if (isBusy) return;
                    const nextSlot = findNextAvailableRange(scheduleData[dayKey]);
                    if (!nextSlot) {
                        showError(`No open time gap left on ${DAY_FULL_LABELS[day]}. Adjust an existing range first.`);
                        return;
                    }
                    clearError();
                    isBusy = true;
                    addHoursBtn.disabled = true;
                    try {
                        const res = await csrfFetch(addUrl, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                            body: `day_of_week=${dayKey}&start_time=${nextSlot.start}&end_time=${nextSlot.end}`,
                        });
                        const data = await res.json().catch(() => ({}));
                        if (!res.ok) {
                            showError(extractScheduleErrorMessage(data, 'Could not add hours.'));
                            return;
                        }
                        scheduleData[dayKey].push({ id: data.id, start: data.start, end: data.end });
                        sortDayRanges(dayKey);
                        renderRows();
                        dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'regular_add' });
                    } catch (err) {
                        showError('Network error. Please try again.');
                    } finally {
                        isBusy = false;
                        addHoursBtn.disabled = false;
                    }
                });

                const copyBtn = documentRef.createElement('button');
                copyBtn.type = 'button';
                copyBtn.className = 'btn-minimal btn-sm schedule-copy-btn';
                copyBtn.dataset.day = dayKey;
                copyBtn.setAttribute('aria-expanded', openCopyDay === day ? 'true' : 'false');
                copyBtn.setAttribute('aria-label', `Copy ${DAY_FULL_LABELS[day]} hours to other days`);
                copyBtn.innerHTML = '<i class="bi bi-copy" aria-hidden="true"></i> Copy to...';

                copyBtn.addEventListener('click', (e) => {
                    if (typeof e.stopPropagation === 'function') e.stopPropagation();
                    openCopyDay = openCopyDay === day ? null : day;
                    renderRows();
                });

                actionsCol.appendChild(addHoursBtn);
                actionsCol.appendChild(copyBtn);
            }
            row.appendChild(actionsCol);

            // Toggle Day On / Day Off
            toggle.addEventListener('change', async () => {
                if (isBusy) return;
                clearError();
                isBusy = true;
                toggle.disabled = true;
                try {
                    if (toggle.checked) {
                        const res = await csrfFetch(addUrl, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                            body: `day_of_week=${dayKey}&start_time=09:00&end_time=17:00`,
                        });
                        const data = await res.json().catch(() => ({}));
                        if (!res.ok) {
                            toggle.checked = false;
                            showError(extractScheduleErrorMessage(data, 'Could not enable day.'));
                            return;
                        }
                        scheduleData[dayKey] = [{ id: data.id, start: data.start, end: data.end }];
                    } else {
                        const toDelete = [...(scheduleData[dayKey] || [])];
                        for (const slot of toDelete) {
                            const delUrl = deleteUrlTemplate.replace('/0/', `/${slot.id}/`);
                            const res = await csrfFetch(delUrl, { method: 'POST' });
                            if (!res.ok) {
                                showError('Could not mark day as Day Off. Please try again.');
                                await fetchSchedule();
                                return;
                            }
                        }
                        scheduleData[dayKey] = [];
                        if (openCopyDay === day) openCopyDay = null;
                    }
                    renderRows();
                    dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'regular_toggle' });
                } catch (err) {
                    showError('Network error. Please try again.');
                    toggle.checked = !toggle.checked;
                } finally {
                    isBusy = false;
                    toggle.disabled = false;
                }
            });

            if (openCopyDay === day && isAvailable) {
                row.appendChild(buildCopyPopover(day));
            }

            rowsContainer.appendChild(row);
        }
    }

    modalEl.addEventListener('show.bs.modal', () => {
        openCopyDay = null;
        fetchSchedule();
    });

    if (typeof documentRef.addEventListener === 'function') {
        documentRef.addEventListener('click', (e) => {
            if (openCopyDay === null) return;
            const target = e && e.target;
            if (target && typeof target.closest === 'function') {
                if (target.closest('.schedule-copy-popover') || target.closest('.schedule-copy-btn')) {
                    return;
                }
            }
            openCopyDay = null;
            renderRows();
        });
    }
}

/* --------------------------------------------------------------------------
   8. Weekly Overrides: Interactive Mini Calendar & Chronological Feed (PR-R2-06)
   -------------------------------------------------------------------------- */
function initOverrideScheduleModal(
    documentRef = typeof document !== 'undefined' ? document : null,
    windowRef = typeof window !== 'undefined' ? window : null
) {
    if (!documentRef) return;
    const modalEl = documentRef.getElementById('scheduleModal');
    if (!modalEl) return;

    const url = modalEl.dataset.overrideUrl;
    const addUrl = modalEl.dataset.overrideAddUrl;
    const deleteUrlTemplate = modalEl.dataset.overrideDeleteUrl;

    const upcomingList = documentRef.getElementById('upcomingOverridesList');
    const upcomingCount = documentRef.getElementById('upcomingOverridesCount');
    const errorEl = documentRef.getElementById('overrideFormError');
    const conflictPrompt = documentRef.getElementById('overrideConflictPrompt');
    const conflictMsg = documentRef.getElementById('overrideConflictMessage');
    const confirmReplaceBtn = documentRef.getElementById('overrideConfirmReplaceBtn');
    const cancelReplaceBtn = documentRef.getElementById('overrideCancelReplaceBtn');

    const prevMonthBtn = documentRef.getElementById('overrideCalPrevMonthBtn');
    const monthLabelEl = documentRef.getElementById('overrideCalMonthLabel');
    const nextMonthBtn = documentRef.getElementById('overrideCalNextMonthBtn');
    const calGridEl = documentRef.getElementById('overrideCalGrid');
    const selectionTextEl = documentRef.getElementById('overrideSelectionText');
    const clearSelectionBtn = documentRef.getElementById('overrideClearSelectionBtn');
    const existingHintEl = documentRef.getElementById('overrideExistingHint');
    const existingHintTextEl = documentRef.getElementById('overrideExistingHintText');
    const inspectRemoveBtn = documentRef.getElementById('overrideInspectRemoveBtn');

    const modeUnavailableRadio = documentRef.getElementById('overrideModeUnavailable');
    const modeCustomRadio = documentRef.getElementById('overrideModeCustom');
    const customSection = documentRef.getElementById('overrideCustomHoursSection');
    const addIntervalBtn = documentRef.getElementById('overrideAddIntervalBtn');
    const customIntervalsEl = documentRef.getElementById('overrideCustomIntervals');
    const saveBtn = documentRef.getElementById('overrideSaveBtn');
    const overrideTabBtn = documentRef.getElementById('override-tab');

    if (!upcomingList) return;

    let upcomingOverrides = [];
    let customIntervals = [{ start: '09:00', end: '17:00' }];
    let todayIso = null;
    let viewYear = null;
    let viewMonth = null;
    let selectedStartDate = null;
    let selectedEndDate = null;
    let isBusy = false;

    const showError = (msg) => setScheduleAlert(errorEl, msg);
    const clearError = () => clearScheduleAlert(errorEl);

    function showConflict(msg) {
        if (!conflictPrompt) return;
        if (conflictMsg) conflictMsg.textContent = msg;
        conflictPrompt.classList.remove('d-none');
    }

    function hideConflict() {
        if (!conflictPrompt) return;
        conflictPrompt.classList.add('d-none');
    }

    function isCustomMode() {
        return Boolean(modeCustomRadio && modeCustomRadio.checked);
    }

    function setAvailabilityMode(custom) {
        if (modeUnavailableRadio) modeUnavailableRadio.checked = !custom;
        if (modeCustomRadio) modeCustomRadio.checked = custom;
        syncAvailabilityModeUi();
    }

    function syncAvailabilityModeUi() {
        const custom = isCustomMode();
        if (customSection) {
            customSection.classList.toggle('d-none', !custom);
        }
        if (modeUnavailableRadio && modeUnavailableRadio.parentElement) {
            modeUnavailableRadio.parentElement.classList.toggle('is-selected', !custom);
        }
        if (modeCustomRadio && modeCustomRadio.parentElement) {
            modeCustomRadio.parentElement.classList.toggle('is-selected', custom);
        }
        if (custom) {
            if (customIntervals.length === 0) {
                customIntervals = [{ start: '09:00', end: '17:00' }];
            }
            renderCustomIntervals();
        }
    }

    function getOverridesByDateMap() {
        const map = new Map();
        upcomingOverrides.forEach((item) => {
            if (!map.has(item.date)) map.set(item.date, []);
            map.get(item.date).push(item);
        });
        return map;
    }

    function getEffectiveSelectionRange() {
        if (!selectedStartDate) return null;
        return {
            start: selectedStartDate,
            end: selectedEndDate || selectedStartDate,
            isRange: Boolean(selectedEndDate && selectedEndDate !== selectedStartDate),
        };
    }

    function syncSelectionSummaryAndHint() {
        const range = getEffectiveSelectionRange();
        if (selectionTextEl) {
            if (!range) {
                selectionTextEl.textContent = 'Click a date to select';
            } else if (!range.isRange) {
                selectionTextEl.textContent = `Selected: ${formatFullIsoDate(range.start)}`;
            } else {
                const daysCount = countInclusiveDays(range.start, range.end);
                selectionTextEl.textContent = `Selected: ${formatShortIsoDate(range.start)} – ${formatShortIsoDate(range.end)} (${daysCount} days)`;
            }
        }
        if (clearSelectionBtn) {
            clearSelectionBtn.classList.toggle('d-none', !range);
        }

        if (!existingHintEl || !existingHintTextEl) return;
        if (!range) {
            existingHintEl.classList.add('d-none');
            if (inspectRemoveBtn) inspectRemoveBtn.classList.add('d-none');
            return;
        }

        const matching = upcomingOverrides.filter(
            (item) => item.date >= range.start && item.date <= range.end
        );
        if (matching.length === 0) {
            existingHintEl.classList.add('d-none');
            if (inspectRemoveBtn) inspectRemoveBtn.classList.add('d-none');
            return;
        }

        if (!range.isRange) {
            const first = matching[0];
            if (!first.is_available) {
                existingHintTextEl.textContent = `${formatShortIsoDate(range.start)} is currently set to Unavailable all day.`;
            } else {
                const hoursText = matching.map((m) => `${m.start}–${m.end}`).join(', ');
                existingHintTextEl.textContent = `${formatShortIsoDate(range.start)} has custom hours: ${hoursText}. Save to replace.`;
            }
            if (inspectRemoveBtn) inspectRemoveBtn.classList.remove('d-none');
        } else {
            existingHintTextEl.textContent = 'One or more dates in this range already have an override.';
            if (inspectRemoveBtn) inspectRemoveBtn.classList.add('d-none');
        }
        existingHintEl.classList.remove('d-none');
    }

    function inspectSingleDateOverrides(isoDate) {
        const items = upcomingOverrides.filter((item) => item.date === isoDate);
        if (items.length === 0) return;
        if (!items[0].is_available) {
            setAvailabilityMode(false);
        } else {
            customIntervals = items
                .filter((m) => m.start && m.end)
                .map((m) => ({ start: m.start, end: m.end }));
            if (customIntervals.length === 0) {
                customIntervals = [{ start: '09:00', end: '17:00' }];
            }
            setAvailabilityMode(true);
        }
    }

    function handleDaySelection(isoDate) {
        clearError();
        hideConflict();

        if (!selectedStartDate || selectedEndDate !== null || isoDate === selectedStartDate) {
            selectedStartDate = isoDate;
            selectedEndDate = null;
            inspectSingleDateOverrides(isoDate);
        } else if (isoDate < selectedStartDate) {
            selectedEndDate = selectedStartDate;
            selectedStartDate = isoDate;
        } else {
            selectedEndDate = isoDate;
        }

        renderMiniCalendar();
        syncSelectionSummaryAndHint();
    }

    function renderMiniCalendar() {
        if (!calGridEl || !viewYear || !viewMonth) return;

        if (monthLabelEl) {
            monthLabelEl.textContent = formatCalendarMonthLabel(viewYear, viewMonth);
        }

        const todayParts = parseIsoDateParts(todayIso);
        if (prevMonthBtn && todayParts) {
            const atOrBeforeCurrent =
                viewYear < todayParts.year
                || (viewYear === todayParts.year && viewMonth <= todayParts.month);
            prevMonthBtn.disabled = atOrBeforeCurrent;
        }

        calGridEl.innerHTML = '';
        const overridesByDate = getOverridesByDateMap();
        const leadingBlanks = getMondayBasedWeekday(viewYear, viewMonth, 1);
        const daysInMonth = getMonthDaysCount(viewYear, viewMonth);
        const range = getEffectiveSelectionRange();

        for (let i = 0; i < leadingBlanks; i++) {
            const spacer = documentRef.createElement('span');
            spacer.className = 'override-cal-spacer';
            spacer.setAttribute('aria-hidden', 'true');
            calGridEl.appendChild(spacer);
        }

        for (let dayNum = 1; dayNum <= daysInMonth; dayNum++) {
            const isoDate = formatIsoDate(viewYear, viewMonth, dayNum);
            const isPast = Boolean(todayIso && isoDate < todayIso);
            const isToday = Boolean(todayIso && isoDate === todayIso);
            const dayOverrides = overridesByDate.get(isoDate) || [];
            const hasDayOff = dayOverrides.some((o) => !o.is_available);
            const hasCustom = dayOverrides.some((o) => o.is_available);

            const btn = documentRef.createElement('button');
            btn.type = 'button';
            btn.className = 'override-cal-day';
            btn.dataset.date = isoDate;
            if (isPast) {
                btn.disabled = true;
                btn.classList.add('is-past');
            }
            if (isToday) btn.classList.add('is-today');

            let isSelected = false;
            if (range) {
                if (!range.isRange && isoDate === range.start) {
                    btn.classList.add('is-selected-start');
                    isSelected = true;
                } else if (range.isRange) {
                    if (isoDate === range.start) {
                        btn.classList.add('is-selected-start');
                        isSelected = true;
                    } else if (isoDate === range.end) {
                        btn.classList.add('is-selected-end');
                        isSelected = true;
                    } else if (isoDate > range.start && isoDate < range.end) {
                        btn.classList.add('is-in-range');
                        isSelected = true;
                    }
                }
            }
            btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');

            let statusDesc = '';
            if (hasDayOff) statusDesc = ' · Unavailable all day';
            else if (hasCustom) statusDesc = ' · Custom hours';
            btn.setAttribute('aria-label', `${formatFullIsoDate(isoDate)}${statusDesc}`);

            const numSpan = documentRef.createElement('span');
            numSpan.className = 'override-cal-day-num';
            numSpan.textContent = String(dayNum);
            btn.appendChild(numSpan);

            if (hasDayOff || hasCustom) {
                const dots = documentRef.createElement('span');
                dots.className = 'override-cal-dots';
                dots.setAttribute('aria-hidden', 'true');
                if (hasDayOff) {
                    const dot = documentRef.createElement('span');
                    dot.className = 'override-cal-dot override-dot-off';
                    dots.appendChild(dot);
                }
                if (hasCustom) {
                    const dot = documentRef.createElement('span');
                    dot.className = 'override-cal-dot override-dot-custom';
                    dots.appendChild(dot);
                }
                btn.appendChild(dots);
            }

            if (!isPast) {
                btn.addEventListener('click', () => handleDaySelection(isoDate));
            }
            calGridEl.appendChild(btn);
        }
    }

    function renderCustomIntervals() {
        if (!customIntervalsEl) return;
        customIntervalsEl.innerHTML = '';

        customIntervals.forEach((interval, idx) => {
            const row = documentRef.createElement('div');
            row.className = 'override-interval-row';

            const { startSel, sep, endSel } = buildTimeRangeSelects(documentRef, {
                startValue: interval.start,
                endValue: interval.end,
                startClass: 'override-interval-start',
                endClass: 'override-interval-end',
                startLabel: `Override interval ${idx + 1} start time`,
                endLabel: `Override interval ${idx + 1} end time`,
            });

            startSel.addEventListener('change', () => {
                customIntervals[idx].start = startSel.value;
                clearError();
            });
            endSel.addEventListener('change', () => {
                customIntervals[idx].end = endSel.value;
                clearError();
            });

            row.appendChild(startSel);
            row.appendChild(sep);
            row.appendChild(endSel);

            if (customIntervals.length > 1) {
                const removeBtn = documentRef.createElement('button');
                removeBtn.type = 'button';
                removeBtn.className = 'schedule-remove-range-btn override-interval-remove-btn';
                removeBtn.setAttribute('aria-label', `Remove override interval ${idx + 1}`);
                removeBtn.innerHTML = '<i class="bi bi-x-lg" aria-hidden="true"></i>';
                removeBtn.addEventListener('click', () => {
                    customIntervals.splice(idx, 1);
                    renderCustomIntervals();
                });
                row.appendChild(removeBtn);
            }

            customIntervalsEl.appendChild(row);
        });
    }

    function renderUpcomingOverrides() {
        upcomingList.innerHTML = '';

        if (upcomingCount) {
            upcomingCount.textContent = String(upcomingOverrides.length);
            upcomingCount.classList.toggle('d-none', upcomingOverrides.length === 0);
        }

        if (upcomingOverrides.length === 0) {
            const empty = documentRef.createElement('p');
            empty.className = 'text-muted text-center py-3 small mb-0';
            empty.textContent = 'No upcoming overrides. Your regular weekly schedule applies to all upcoming dates.';
            upcomingList.appendChild(empty);
            return;
        }

        upcomingOverrides.forEach((item) => {
            const card = documentRef.createElement('div');
            card.className = 'override-list-item';
            card.dataset.id = String(item.id);
            card.dataset.date = item.date;

            const main = documentRef.createElement('button');
            main.type = 'button';
            main.className = 'override-list-item-main override-list-inspect-btn';
            main.setAttribute('aria-label', `Inspect override for ${item.date_label || item.date}`);

            const dateEl = documentRef.createElement('span');
            dateEl.className = 'override-item-date';
            dateEl.textContent = item.date_label || item.date;

            const badge = documentRef.createElement('span');
            if (!item.is_available) {
                badge.className = 'override-badge override-badge-off';
                badge.textContent = 'Unavailable all day';
            } else {
                badge.className = 'override-badge override-badge-custom';
                badge.textContent = `${item.start} – ${item.end}`;
            }

            main.appendChild(dateEl);
            main.appendChild(badge);
            main.addEventListener('click', () => {
                const parts = parseIsoDateParts(item.date);
                if (parts) {
                    viewYear = parts.year;
                    viewMonth = parts.month;
                }
                selectedStartDate = item.date;
                selectedEndDate = null;
                clearError();
                hideConflict();
                inspectSingleDateOverrides(item.date);
                renderMiniCalendar();
                syncSelectionSummaryAndHint();
            });

            const delBtn = documentRef.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'override-delete-btn';
            delBtn.dataset.id = String(item.id);
            delBtn.setAttribute('aria-label', `Delete override for ${item.date_label || item.date}`);
            delBtn.innerHTML = '<i class="bi bi-trash3" aria-hidden="true"></i>';

            delBtn.addEventListener('click', async () => {
                if (isBusy) return;
                clearError();
                hideConflict();
                isBusy = true;
                delBtn.disabled = true;
                const delUrl = deleteUrlTemplate.replace('/0/', `/${item.id}/`);
                try {
                    const res = await csrfFetch(delUrl, { method: 'POST' });
                    if (!res.ok) {
                        showError('Could not remove override. Please try again.');
                        return;
                    }
                    upcomingOverrides = upcomingOverrides.filter((o) => o.id !== item.id);
                    renderUpcomingOverrides();
                    renderMiniCalendar();
                    syncSelectionSummaryAndHint();
                    dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'override_delete' });
                    showAppToast('Override removed.', 'success', documentRef, windowRef);
                } catch (err) {
                    showError('Network error. Please try again.');
                } finally {
                    isBusy = false;
                    delBtn.disabled = false;
                }
            });

            card.appendChild(main);
            card.appendChild(delBtn);
            upcomingList.appendChild(card);
        });
    }

    async function loadOverrides() {
        clearError();
        hideConflict();
        renderScheduleStatusText(upcomingList, 'Loading...', 'text-muted text-center py-3 small mb-0', documentRef);

        try {
            const res = await fetch(url);
            if (!res.ok) throw new Error('Load failed');
            const data = await res.json();
            upcomingOverrides = Array.isArray(data.upcoming_overrides) ? data.upcoming_overrides : [];

            if (data.today) {
                todayIso = data.today;
                const parts = parseIsoDateParts(todayIso);
                if (parts && (!viewYear || !viewMonth)) {
                    viewYear = parts.year;
                    viewMonth = parts.month;
                }
            } else if (!viewYear || !viewMonth) {
                const now = new Date();
                viewYear = now.getFullYear();
                viewMonth = now.getMonth() + 1;
            }

            renderMiniCalendar();
            syncSelectionSummaryAndHint();
            renderUpcomingOverrides();
        } catch (err) {
            renderScheduleStatusText(
                upcomingList,
                'Could not load overrides. Please try again.',
                'text-danger text-center py-3 small mb-0',
                documentRef
            );
        }
    }

    async function submitOverride(replaceExisting = false) {
        if (isBusy) return;
        clearError();
        hideConflict();

        const range = getEffectiveSelectionRange();
        if (!range) {
            showError('Please select a date or date range on the calendar.');
            return;
        }

        const custom = isCustomMode();
        if (custom) {
            for (const iv of customIntervals) {
                if (iv.start >= iv.end) {
                    showError('Each custom hours interval must end after it starts.');
                    return;
                }
            }
            const sorted = [...customIntervals].sort((a, b) => a.start.localeCompare(b.start));
            for (let i = 1; i < sorted.length; i++) {
                if (sorted[i].start < sorted[i - 1].end) {
                    showError('Custom hours intervals cannot overlap.');
                    return;
                }
            }
        }

        isBusy = true;
        if (saveBtn) saveBtn.disabled = true;
        if (confirmReplaceBtn) confirmReplaceBtn.disabled = true;

        try {
            const params = new URLSearchParams();
            if (range.isRange) {
                params.set('start_date', range.start);
                params.set('end_date', range.end);
            } else {
                params.set('date', range.start);
            }
            params.set('is_available', custom ? 'true' : 'false');
            if (replaceExisting) {
                params.set('replace_existing', 'true');
            }
            if (custom) {
                if (customIntervals.length === 1) {
                    params.set('start_time', customIntervals[0].start);
                    params.set('end_time', customIntervals[0].end);
                } else {
                    params.set(
                        'intervals',
                        JSON.stringify(
                            customIntervals.map((iv) => ({ start_time: iv.start, end_time: iv.end }))
                        )
                    );
                }
            }

            const res = await csrfFetch(addUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                body: params.toString(),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) {
                const errMsg = extractScheduleErrorMessage(data, 'Could not save override.');
                if (!replaceExisting && data.code === 'override_conflict') {
                    showConflict(
                        custom
                            ? 'Selected date(s) already have an existing override. Replace it with these custom hours?'
                            : 'An override already exists for the selected date(s). Replace it and mark as Unavailable all day?'
                    );
                    return;
                }
                showError(errMsg);
                return;
            }

            customIntervals = [{ start: '09:00', end: '17:00' }];
            selectedStartDate = null;
            selectedEndDate = null;
            if (custom) renderCustomIntervals();
            await loadOverrides();
            dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'override_save' });
            showAppToast(
                custom ? 'Custom hours override saved.' : 'Unavailable override saved.',
                'success',
                documentRef,
                windowRef
            );
        } catch (err) {
            showError('Network error. Please try again.');
        } finally {
            isBusy = false;
            if (saveBtn) saveBtn.disabled = false;
            if (confirmReplaceBtn) confirmReplaceBtn.disabled = false;
        }
    }

    if (prevMonthBtn) {
        prevMonthBtn.addEventListener('click', () => {
            if (!viewYear || !viewMonth) return;
            const shifted = shiftCalendarMonth(viewYear, viewMonth, -1);
            viewYear = shifted.year;
            viewMonth = shifted.month;
            renderMiniCalendar();
        });
    }

    if (nextMonthBtn) {
        nextMonthBtn.addEventListener('click', () => {
            if (!viewYear || !viewMonth) return;
            const shifted = shiftCalendarMonth(viewYear, viewMonth, 1);
            viewYear = shifted.year;
            viewMonth = shifted.month;
            renderMiniCalendar();
        });
    }

    if (clearSelectionBtn) {
        clearSelectionBtn.addEventListener('click', () => {
            selectedStartDate = null;
            selectedEndDate = null;
            clearError();
            hideConflict();
            renderMiniCalendar();
            syncSelectionSummaryAndHint();
        });
    }

    if (inspectRemoveBtn) {
        inspectRemoveBtn.addEventListener('click', async () => {
            const range = getEffectiveSelectionRange();
            if (!range || range.isRange || isBusy) return;
            const items = upcomingOverrides.filter((o) => o.date === range.start);
            if (items.length === 0) return;

            isBusy = true;
            inspectRemoveBtn.disabled = true;
            clearError();
            hideConflict();
            try {
                for (const item of items) {
                    const delUrl = deleteUrlTemplate.replace('/0/', `/${item.id}/`);
                    const res = await csrfFetch(delUrl, { method: 'POST' });
                    if (!res.ok) throw new Error('Failed to remove override.');
                }
                upcomingOverrides = upcomingOverrides.filter((o) => o.date !== range.start);
                renderUpcomingOverrides();
                renderMiniCalendar();
                syncSelectionSummaryAndHint();
                dispatchAvailabilityUpdated(documentRef, windowRef, { source: 'override_delete' });
                showAppToast('Override removed.', 'success', documentRef, windowRef);
            } catch (err) {
                showError('Could not remove override. Please try again.');
            } finally {
                isBusy = false;
                inspectRemoveBtn.disabled = false;
            }
        });
    }

    if (modeUnavailableRadio) modeUnavailableRadio.addEventListener('change', () => { clearError(); hideConflict(); syncAvailabilityModeUi(); });
    if (modeCustomRadio) modeCustomRadio.addEventListener('change', () => { clearError(); hideConflict(); syncAvailabilityModeUi(); });

    if (addIntervalBtn) {
        addIntervalBtn.addEventListener('click', () => {
            clearError();
            const next = findNextAvailableRange(customIntervals);
            if (!next) {
                showError('No open gap left in the day. Adjust an existing interval first.');
                return;
            }
            customIntervals.push(next);
            renderCustomIntervals();
        });
    }

    if (saveBtn) saveBtn.addEventListener('click', () => submitOverride(false));
    if (confirmReplaceBtn) confirmReplaceBtn.addEventListener('click', () => submitOverride(true));
    if (cancelReplaceBtn) cancelReplaceBtn.addEventListener('click', () => hideConflict());

    modalEl.addEventListener('show.bs.modal', () => {
        selectedStartDate = null;
        selectedEndDate = null;
        viewYear = null;
        viewMonth = null;
        syncAvailabilityModeUi();
        loadOverrides();
    });
    if (overrideTabBtn) {
        overrideTabBtn.addEventListener('shown.bs.tab', () => {
            syncAvailabilityModeUi();
            loadOverrides();
        });
    }
}

/* --------------------------------------------------------------------------
   9. Teacher / Student Calendar (#30, #31)
   -------------------------------------------------------------------------- */
function initCalendarView() {
    const calendarPage = document.querySelector('.calendar-page');
    if (!calendarPage) return;

    const gridContainer = document.getElementById('calendar-grid-container');
    const monthLabel = document.getElementById('calendarMonthLabel') || document.querySelector('.week-range-label');
    const prevBtn = document.getElementById('calendarPrevBtn');
    const nextBtn = document.getElementById('calendarNextBtn');
    const todayBtn = document.getElementById('calendarTodayBtn');
    const mobileAgendaEl = document.getElementById('mobileCalendarAgenda');
    const MAX_VISIBLE_PER_DAY = 3;
    let selectedDate = null;

    function getDayCells() {
        const scope = gridContainer || calendarPage;
        return Array.from(scope.querySelectorAll('.calendar-day'));
    }

    function isCurrentMonthDay(day) {
        return day.dataset.currentMonth === 'true' || !day.classList.contains('calendar-day-muted');
    }

    function pickInitialSelectedDate() {
        const days = getDayCells();
        if (days.length === 0) return null;

        const todayCell = days.find(
            (day) => (day.dataset.isToday === 'true' || day.classList.contains('calendar-day-today'))
                && isCurrentMonthDay(day)
        );
        if (todayCell && todayCell.dataset.date) {
            return todayCell.dataset.date;
        }

        const firstLessonDay = days.find((day) => {
            if (!isCurrentMonthDay(day)) return false;
            return Array.from(day.querySelectorAll('.calendar-booking-row')).some(
                (row) => !row.classList.contains('filter-hidden')
            );
        });
        if (firstLessonDay && firstLessonDay.dataset.date) {
            return firstLessonDay.dataset.date;
        }

        const firstCurrentDay = days.find(isCurrentMonthDay);
        const fallback = firstCurrentDay || days[0];
        return fallback ? fallback.dataset.date || null : null;
    }

    function renderMobileAgenda(dateStr) {
        if (!mobileAgendaEl) return;

        const days = getDayCells();
        let targetDate = dateStr;
        let selectedDay = targetDate ? days.find((day) => day.dataset.date === targetDate) : null;
        if (!selectedDay) {
            targetDate = pickInitialSelectedDate();
            selectedDay = targetDate ? days.find((day) => day.dataset.date === targetDate) : null;
        }
        selectedDate = targetDate || null;

        days.forEach((day) => {
            const isSelected = Boolean(selectedDate && day.dataset.date === selectedDate);
            day.classList.toggle('calendar-day-selected', isSelected);
        });

        mobileAgendaEl.innerHTML = '';
        if (!selectedDay) return;

        const visibleRows = Array.from(selectedDay.querySelectorAll('.calendar-booking-row')).filter(
            (row) => !row.classList.contains('filter-hidden')
        );

        const header = document.createElement('div');
        header.className = 'calendar-agenda-header';

        const dateEl = document.createElement('span');
        dateEl.className = 'calendar-agenda-date';
        dateEl.textContent = selectedDay.dataset.dateLabel || selectedDay.dataset.date || '';

        const countEl = document.createElement('span');
        countEl.className = 'calendar-agenda-count';
        if (visibleRows.length === 0) {
            countEl.textContent = 'No lessons';
        } else if (visibleRows.length === 1) {
            countEl.textContent = '1 lesson';
        } else {
            countEl.textContent = `${visibleRows.length} lessons`;
        }

        header.appendChild(dateEl);
        header.appendChild(countEl);
        mobileAgendaEl.appendChild(header);

        if (visibleRows.length === 0) {
            const emptyEl = document.createElement('div');
            emptyEl.className = 'calendar-agenda-empty';
            emptyEl.textContent = 'No lessons scheduled for this day.';
            mobileAgendaEl.appendChild(emptyEl);
            return;
        }

        const listEl = document.createElement('div');
        listEl.className = 'calendar-agenda-list';

        visibleRows.forEach((row) => {
            const card = document.createElement('button');
            card.type = 'button';
            card.className = 'calendar-agenda-card';
            const status = row.dataset.status || '';
            const statusLabel = row.dataset.statusLabel || status;
            const timeLabel = row.dataset.timeLabel || '';
            const lessonType = row.dataset.lessonType || 'Lesson';
            const counterpartName = row.dataset.counterpartName || '';
            const isLive = row.dataset.isLive === 'true';

            card.dataset.bookingId = row.dataset.bookingId || '';
            card.dataset.status = status;
            if (isLive) {
                card.dataset.isLive = 'true';
            }

            const dot = document.createElement('span');
            dot.className = 'status-dot';
            dot.dataset.status = status;
            card.appendChild(dot);

            const body = document.createElement('div');
            body.className = 'calendar-agenda-card-body';

            const topRow = document.createElement('div');
            topRow.className = 'calendar-agenda-top';

            const timeEl = document.createElement('span');
            timeEl.className = 'calendar-agenda-time';
            timeEl.textContent = timeLabel;
            topRow.appendChild(timeEl);

            if (isLive) {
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
            metaEl.textContent = counterpartName ? `${lessonType} · ${counterpartName}` : lessonType;

            body.appendChild(topRow);
            body.appendChild(metaEl);
            card.appendChild(body);

            const statusBadge = document.createElement('span');
            statusBadge.className = 'calendar-agenda-status';
            statusBadge.dataset.status = status;
            statusBadge.textContent = statusLabel;
            card.appendChild(statusBadge);

            const chevron = document.createElement('i');
            chevron.className = 'bi bi-chevron-right calendar-agenda-chevron';
            chevron.setAttribute('aria-hidden', 'true');
            card.appendChild(chevron);

            listEl.appendChild(card);
        });

        mobileAgendaEl.appendChild(listEl);
    }

    function updateOverflow() {
        document.querySelectorAll('.calendar-day').forEach((day) => {
            const allRows = Array.from(day.querySelectorAll('.calendar-booking-row'));
            const visibleRows = allRows.filter((row) => !row.classList.contains('filter-hidden'));

            visibleRows.forEach((row, index) => {
                row.style.display = index >= MAX_VISIBLE_PER_DAY ? 'none' : '';
            });

            allRows.forEach((row) => {
                if (row.classList.contains('filter-hidden')) row.style.display = 'none';
            });

            const moreBtn = day.querySelector('.calendar-more-link');
            if (!moreBtn) return;

            const hiddenCount = visibleRows.length - MAX_VISIBLE_PER_DAY;
            if (hiddenCount > 0) {
                moreBtn.textContent = `+${hiddenCount} more`;
                moreBtn.style.display = 'block';
            } else {
                moreBtn.style.display = 'none';
            }
        });
    }

    function setupDropdown(buttonId, panelId) {
        const btn = document.getElementById(buttonId);
        const panel = document.getElementById(panelId);
        if (!btn || !panel) return;

        btn.addEventListener('click', (e) => {
            e.stopPropagation();
            panel.classList.toggle('open');
        });

        document.addEventListener('click', (e) => {
            if (!panel.contains(e.target) && !btn.contains(e.target)) {
                panel.classList.remove('open');
            }
        });
    }

    setupDropdown('status-filter-btn', 'status-filter-panel');
    setupDropdown('student-filter-btn', 'student-filter-panel');

    function applyFilters() {
        const checkedStatuses = Array.from(
            document.querySelectorAll('.status-checkbox:checked')
        ).map(cb => cb.value);

        const checkedStudents = Array.from(
            document.querySelectorAll('.student-checkbox:checked')
        ).map(cb => cb.value);

        document.querySelectorAll('.calendar-booking-row').forEach((row) => {
            const status = row.dataset.status;
            const studentId = row.dataset.studentId;
            const statusOk = checkedStatuses.includes(status);
            const studentOk = checkedStudents.length === 0 || checkedStudents.includes(studentId);

            row.classList.toggle('filter-hidden', !(statusOk && studentOk));
        });

        document.querySelectorAll('.calendar-mobile-dot').forEach((dot) => {
            const statusOk = checkedStatuses.includes(dot.dataset.status);
            dot.classList.toggle('filter-hidden', !statusOk);
        });

        updateOverflow();
        renderMobileAgenda(selectedDate);
    }

    document.addEventListener('change', (e) => {
        if (e.target.matches('.status-checkbox') || e.target.matches('.student-checkbox')) {
            applyFilters();
        }
    });

    const studentSearch = document.getElementById('student-filter-search');
    if (studentSearch) {
        studentSearch.addEventListener('input', () => {
            const query = studentSearch.value.trim().toLowerCase();
            document.querySelectorAll('.student-filter-option').forEach((option) => {
                const name = option.textContent.trim().toLowerCase();
                option.style.display = name.includes(query) ? '' : 'none';
            });
        });
    }

    // Month Navigation AJAX
    function loadMonth(navUrl, options = {}) {
        if (!navUrl || !gridContainer) return;
        fetch(navUrl)
            .then(res => res.text())
            .then(html => {
                gridContainer.innerHTML = html;
                const newGrid = gridContainer.querySelector('.calendar-grid');
                if (newGrid) {
                    if (monthLabel && newGrid.dataset.monthLabel) {
                        monthLabel.textContent = newGrid.dataset.monthLabel;
                    }
                    if (prevBtn && newGrid.dataset.prevUrl) {
                        prevBtn.dataset.url = newGrid.dataset.prevUrl;
                    }
                    if (nextBtn && newGrid.dataset.nextUrl) {
                        nextBtn.dataset.url = newGrid.dataset.nextUrl;
                    }
                    if (todayBtn && newGrid.dataset.isCurrentMonth) {
                        todayBtn.dataset.currentMonth = newGrid.dataset.isCurrentMonth;
                    }
                }
                selectedDate = options.selectDate || null;
                applyFilters();
            });
    }

    document.addEventListener('click', (e) => {
        const navBtn = e.target.closest('.week-nav-arrow');
        if (navBtn && navBtn.dataset.url) {
            loadMonth(navBtn.dataset.url);
            return;
        }
        const clickedTodayBtn = e.target.closest('#calendarTodayBtn');
        if (clickedTodayBtn && clickedTodayBtn.dataset.url) {
            const todayDate = clickedTodayBtn.dataset.todayDate || null;
            const currentTodayCell = todayDate
                ? getDayCells().find((day) => day.dataset.date === todayDate)
                : null;
            if (currentTodayCell && clickedTodayBtn.dataset.currentMonth === 'true') {
                renderMobileAgenda(todayDate);
            } else {
                loadMonth(clickedTodayBtn.dataset.url, { selectDate: todayDate });
            }
        }
    });

    // "+N more" Day Popup
    const dayMorePopup = document.getElementById('dayMorePopup');
    const dayMorePopupHeader = document.getElementById('dayMorePopupHeader');
    const dayMorePopupList = document.getElementById('dayMorePopupList');

    function openDayMorePopup(dayCell) {
        const visibleRows = Array.from(
            dayCell.querySelectorAll('.calendar-booking-row')
        ).filter(row => !row.classList.contains('filter-hidden'));

        dayMorePopupHeader.textContent = dayCell.querySelector('.calendar-day-number').textContent;
        dayMorePopupList.innerHTML = '';
        visibleRows.forEach(row => {
            const clone = row.cloneNode(true);
            clone.style.display = '';
            dayMorePopupList.appendChild(clone);
        });

        const rect = dayCell.getBoundingClientRect();
        dayMorePopup.style.top = `${rect.top}px`;
        dayMorePopup.style.left = `${rect.left}px`;
        dayMorePopup.style.width = `${rect.width}px`;
        dayMorePopup.style.minHeight = `${rect.height}px`;
        dayMorePopup.classList.add('open');
    }

    document.addEventListener('click', (e) => {
        const moreBtn = e.target.closest('.calendar-more-link');
        if (moreBtn) {
            e.stopPropagation();
            openDayMorePopup(moreBtn.closest('.calendar-day'));
            return;
        }
        if (dayMorePopup && !dayMorePopup.contains(e.target)) {
            dayMorePopup.classList.remove('open');
        }
    });

    // Mobile Day Selection
    document.addEventListener('click', (e) => {
        if (e.target.closest('.calendar-booking-row') || e.target.closest('.calendar-more-link')) {
            return;
        }
        const dayCell = e.target.closest('.calendar-day');
        if (dayCell && dayCell.dataset.date) {
            renderMobileAgenda(dayCell.dataset.date);
        }
    });

    // Calendar Booking / Agenda Card Click (Open modal)
    const modalEl = document.getElementById('lessonDetailModal');
    if (modalEl && typeof bootstrap !== 'undefined') {
        const modalBody = document.getElementById('lessonDetailModalBody');
        const urlTemplate = modalEl.dataset.url;
        const modalInstance = bootstrap.Modal.getOrCreateInstance(modalEl);

        document.addEventListener('click', (e) => {
            const row = e.target.closest('.calendar-booking-row, .calendar-agenda-card');
            if (!row) return;
            if (typeof row.closest === 'function' && row.closest('#teacherMobileCalendarAgenda')) {
                return;
            }

            const bookingId = row.dataset.bookingId;
            if (!bookingId) return;
            const detailUrl = urlTemplate.replace('/0/', `/${bookingId}/`);
            loadLessonDetailModal(detailUrl, modalEl, modalBody, modalInstance);
        });
    }

    applyFilters();
}

/* --------------------------------------------------------------------------
   10. Teacher Portfolio (Certificate AJAX Manager)
   -------------------------------------------------------------------------- */
function initCertificateManager() {
    const addForm = document.getElementById('certificateAddForm');
    const list = document.getElementById('certificatesList');
    if (!addForm || !list) return;

    const addUrl = addForm.dataset.addUrl;
    const deleteUrlTemplate = addForm.dataset.deleteUrl;

    addForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = document.getElementById('certificateAddBtn');
        btn.disabled = true;

        try {
            const response = await csrfFetch(addUrl, {
                method: 'POST',
                body: new FormData(addForm),
            });
            let data = null;
            try {
                data = await response.json();
            } catch (jsonErr) {}

            if (!response.ok) {
                alert(data && data.error ? (typeof data.error === 'object' ? JSON.stringify(data.error) : data.error) : 'Something went wrong.');
                btn.disabled = false;
                return;
            }

            const noMsg = document.getElementById('noCertificatesMsg');
            if (noMsg) noMsg.remove();

            const div = document.createElement('div');
            div.className = 'existing-range';
            div.dataset.id = data.id;
            const yearText = data.issue_date ? ` (${data.issue_date.slice(0, 4)})` : '';
            div.innerHTML = `<span>${data.title} — ${data.issued_by}${yearText}</span>
                <button type="button" class="remove-range-btn" data-id="${data.id}">⊗</button>`;
            list.appendChild(div);

            addForm.reset();
        } catch (err) {
            alert('Network error. Please try again.');
        } finally {
            btn.disabled = false;
        }
    });

    list.addEventListener('click', async (e) => {
        const btn = e.target.closest('.remove-range-btn');
        if (!btn) return;
        if (!confirm('Remove this certificate?')) return;

        const certId = btn.dataset.id;
        const url = deleteUrlTemplate.replace('/0/', `/${certId}/`);
        btn.disabled = true;

        try {
            const response = await csrfFetch(url, { method: 'POST' });
            if (!response.ok) {
                alert('Something went wrong. Please try again.');
                btn.disabled = false;
                return;
            }
            btn.closest('.existing-range').remove();
        } catch (err) {
            alert('Network error. Please try again.');
            btn.disabled = false;
        }
    });
}

function initPendingReviewsManager() {
    const modalEl = document.getElementById('pendingReviewsModal');
    if (!modalEl) return;

    const modalBody = document.getElementById('pendingReviewsModalBody');
    const url = modalEl.dataset.url;
    let hasChanges = false;

    modalEl.addEventListener('show.bs.modal', () => {
        modalBody.innerHTML = '<p class="text-muted text-center py-3">Loading...</p>';
        fetch(url)
            .then(res => res.text())
            .then(html => { modalBody.innerHTML = html; })
            .catch(() => {
                modalBody.innerHTML = '<p class="text-danger text-center py-3">Something went wrong. Please try again.</p>';
            });
    });

    modalBody.addEventListener('click', async (e) => {
        const btn = e.target.closest('.btn-accept, .btn-decline');
        if (!btn) return;

        const isReject = btn.classList.contains('btn-decline');
        if (isReject && !confirm('Are you sure you want to reject and delete this review?')) return;

        const reqUrl = isReject ? btn.dataset.rejectUrl : btn.dataset.approveUrl;
        const item = btn.closest('.request-item');
        btn.disabled = true;

        try {
            const response = await csrfFetch(reqUrl, { method: 'POST' });
            if (!response.ok) {
                alert('Something went wrong. Please try again.');
                btn.disabled = false;
                return;
            }

            item.remove();
            hasChanges = true;

            const badge = document.querySelector('button[data-bs-target="#pendingReviewsModal"] .badge-count');
            if (badge) {
                const newCount = parseInt(badge.textContent, 10) - 1;
                if (newCount > 0) {
                    badge.textContent = newCount;
                } else {
                    badge.remove();
                }
            }

            const remainingItems = modalBody.querySelectorAll('.request-item');
            if (remainingItems.length === 0) {
                modalBody.innerHTML = '<div class="empty-state"><p>No pending reviews.</p></div>';
            }
        } catch (err) {
            alert('Network error. Please try again.');
            btn.disabled = false;
        }
    });

    modalEl.addEventListener('hidden.bs.modal', () => {
        if (hasChanges) window.location.reload();
    });
}

function initVerificationBanner() {
    const banner = document.getElementById('studentVerificationBanner');
    if (!banner) return;

    const resendBtn = document.getElementById('bannerResendBtn');
    const feedbackEl = document.getElementById('bannerResendFeedback');
    const resendUrl = banner.dataset.resendUrl;
    const statusUrl = banner.dataset.verificationStatusUrl || '';

    if (resendBtn && resendUrl) {
        resendBtn.addEventListener('click', () => {
            sendResendVerificationRequest({
                btn: resendBtn,
                feedbackEl,
                resendUrl,
                resendNext: banner.dataset.resendNext || '',
                feedbackBaseClass: 'small',
            });
        });
    }

    if (!statusUrl) return;

    let pollTimer = null;
    let isChecking = false;
    let isVerified = false;
    const winRef = typeof window !== 'undefined' ? window : null;

    const stopPolling = () => {
        if (pollTimer !== null && winRef && typeof winRef.clearInterval === 'function') {
            winRef.clearInterval(pollTimer);
            pollTimer = null;
        }
    };

    const checkVerificationStatus = async () => {
        if (isVerified || isChecking || typeof fetch !== 'function') return;
        isChecking = true;
        try {
            const response = await fetch(statusUrl, {
                headers: { 'Accept': 'application/json' },
            });
            if (response.status === 401) {
                stopPolling();
                return;
            }
            if (!response.ok) return;
            const data = await response.json();
            if (data && data.is_email_verified === true) {
                isVerified = true;
                stopPolling();
                banner.classList.add('d-none');
                if (typeof showAppToast === 'function' && document.getElementById('notificationToastContainer')) {
                    showAppToast('Email verified! You can now confirm your booking.', 'success');
                }
                if (typeof document.dispatchEvent === 'function') {
                    const evt = typeof CustomEvent === 'function'
                        ? new CustomEvent('tutor:email-verified')
                        : { type: 'tutor:email-verified' };
                    document.dispatchEvent(evt);
                }
            }
        } catch (_) {
            // Keep polling quietly on transient network hiccups
        } finally {
            isChecking = false;
        }
    };

    if (winRef && typeof winRef.setInterval === 'function') {
        pollTimer = winRef.setInterval(checkVerificationStatus, 3000);
    }
    if (typeof document.addEventListener === 'function') {
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) checkVerificationStatus();
        });
    }
    if (winRef && typeof winRef.addEventListener === 'function') {
        winRef.addEventListener('focus', checkVerificationStatus);
    }
}

/* --------------------------------------------------------------------------
   11. Real-Time Lesson Join Window Watcher (#221, #223)
   -------------------------------------------------------------------------- */
const JOIN_WINDOW_PRE_START_MS = 10 * 60 * 1000;
const JOIN_WINDOW_POST_END_MS = 10 * 60 * 1000;

function placeCardStatusBadge(cardBody, badgesRow, existingBadge, newBadge) {
    if (existingBadge) {
        existingBadge.replaceWith(newBadge);
    } else if (badgesRow) {
        badgesRow.insertBefore(newBadge, badgesRow.firstChild || null);
    } else {
        const teacherName = cardBody.querySelector('.lesson-card-teacher');
        if (teacherName) {
            teacherName.insertAdjacentElement('afterend', newBadge);
        } else {
            cardBody.appendChild(newBadge);
        }
    }
}

function restoreFromLiveBadge(cardBody, isRegularLesson, lessonType) {
    const currentLiveBadge = cardBody.querySelector('.badge-live');
    if (!currentLiveBadge) return;
    if (isRegularLesson) {
        currentLiveBadge.remove();
        return;
    }
    const typeBadge = document.createElement('span');
    typeBadge.className = 'badge-lesson-type';
    typeBadge.textContent = lessonType;
    currentLiveBadge.replaceWith(typeBadge);
}

function updateLessonJoinWindows(currentTime = new Date()) {
    const cards = document.querySelectorAll('.lesson-card[data-start-at][data-end-at]');
    if (!cards || cards.length === 0) return;

    const nowMs = currentTime.getTime();

    cards.forEach((card) => {
        const startAtStr = card.dataset.startAt;
        const endAtStr = card.dataset.endAt;
        if (!startAtStr || !endAtStr) return;

        const startAt = new Date(startAtStr);
        const endAt = new Date(endAtStr);
        if (isNaN(startAt.getTime()) || isNaN(endAt.getTime())) return;

        const status = card.dataset.status;
        const cardBody = card.querySelector('.lesson-card-body');
        if (!cardBody) return;

        // Non-confirmed bookings do not participate in the join window
        if (status && status !== 'confirmed') {
            card.classList.remove('lesson-card-joinable');
            const existingBtn = cardBody.querySelector('.btn-join-lesson, .btn-set-meeting-link');
            if (existingBtn) existingBtn.remove();
            return;
        }

        const isTeacher = card.dataset.isTeacher === 'true';
        const meetingLink = (card.dataset.meetingLink || '').trim();
        const settingsUrl = card.dataset.settingsUrl || '/teacher/settings/booking/?next=/teacher/';
        const lessonType = card.dataset.lessonType || 'Regular Lesson';

        const windowStartsAtMs = startAt.getTime() - JOIN_WINDOW_PRE_START_MS;
        const windowEndsAtMs = endAt.getTime() + JOIN_WINDOW_POST_END_MS;

        const isJoinable = nowMs >= windowStartsAtMs && nowMs <= windowEndsAtMs;
        const isLive = nowMs >= startAt.getTime() && nowMs < endAt.getTime();
        const hasPassedGracePeriod = nowMs > windowEndsAtMs;
        const hasEnded = nowMs >= endAt.getTime();

        // 1. Join button & joinable styling
        let existingBtn = cardBody.querySelector('.btn-join-lesson, .btn-set-meeting-link');

        if (isJoinable) {
            card.classList.add('lesson-card-joinable');

            if (!existingBtn) {
                if (meetingLink) {
                    const joinBtn = document.createElement('a');
                    joinBtn.href = meetingLink;
                    joinBtn.target = '_blank';
                    joinBtn.rel = 'noopener noreferrer';
                    joinBtn.className = 'btn-accent btn-sm btn-join-lesson text-center text-decoration-none';
                    joinBtn.innerHTML = '<i class="bi bi-camera-video-fill me-1"></i>Join Lesson';
                    joinBtn.setAttribute('onclick', 'event.stopPropagation();');
                    joinBtn.addEventListener('click', (e) => {
                        e.stopPropagation();
                    });
                    cardBody.appendChild(joinBtn);
                } else if (isTeacher) {
                    const setLinkBtn = document.createElement('a');
                    setLinkBtn.href = settingsUrl;
                    setLinkBtn.className = 'btn-set-meeting-link btn-sm text-center text-decoration-none';
                    setLinkBtn.textContent = '⚠️ Set Meeting Link';
                    setLinkBtn.setAttribute('onclick', 'event.stopPropagation();');
                    setLinkBtn.addEventListener('click', (e) => {
                        e.stopPropagation();
                    });
                    cardBody.appendChild(setLinkBtn);
                }
            }
        } else {
            card.classList.remove('lesson-card-joinable');
            if (existingBtn) {
                existingBtn.remove();
            }
        }

        // 2. Badge & Card Status Transitions
        const isRegularLesson = lessonType === 'Regular Lesson' || lessonType === 'Regular';
        const badgesRow = cardBody.querySelector('.lesson-card-badges');
        let badge = cardBody.querySelector('.badge-live, .badge-needs-action, .badge-awaiting-resolution, .badge-lesson-type');

        if (isLive) {
            if (!cardBody.querySelector('.badge-live')) {
                const liveBadge = document.createElement('span');
                liveBadge.className = 'badge-live';
                liveBadge.innerHTML = '<span class="badge-live-dot"></span> Live Now';
                placeCardStatusBadge(cardBody, badgesRow, badge, liveBadge);
            }
        } else if (hasEnded) {
            // Once scheduled end_at arrives, Live Now transitions
            if (isTeacher) {
                card.classList.add('lesson-card-needs-action');
                if (!cardBody.querySelector('.badge-needs-action')) {
                    const needsActionBadge = document.createElement('span');
                    needsActionBadge.className = 'badge-needs-action';
                    needsActionBadge.textContent = 'Needs Action';
                    placeCardStatusBadge(cardBody, badgesRow, badge, needsActionBadge);
                }
            } else {
                restoreFromLiveBadge(cardBody, isRegularLesson, lessonType);
            }
        } else {
            // Before start_at: if badge was badge-live, restore non-regular lesson type without injecting Regular Lesson
            restoreFromLiveBadge(cardBody, isRegularLesson, lessonType);
        }
    });
}

function initLessonJoinWindowWatcher() {
    const hasLessonContainers = document.querySelector('.lesson-cards-scroll, .lesson-card');
    if (!hasLessonContainers) return null;

    if (typeof window !== 'undefined' && window._lessonJoinWatcherInterval) {
        clearInterval(window._lessonJoinWatcherInterval);
        window._lessonJoinWatcherInterval = null;
    }

    updateLessonJoinWindows();
    const intervalId = setInterval(() => {
        updateLessonJoinWindows();
    }, 30000);

    if (typeof window !== 'undefined') {
        window._lessonJoinWatcherInterval = intervalId;
    }
    return intervalId;
}

function initWalletBadgePopover() {
    if (typeof window === 'undefined' || !window.bootstrap || !window.bootstrap.Popover) return;
    const badge = document.getElementById('navbarWalletBadge');
    if (!badge) return;
    window.bootstrap.Popover.getOrCreateInstance(badge);
}

function showAppToast(
    message,
    level = 'danger',
    documentRef = typeof document !== 'undefined' ? document : null,
    windowRef = typeof window !== 'undefined' ? window : null
) {
    if (!documentRef || !message || !String(message).trim()) return null;
    const container = documentRef.getElementById('notificationToastContainer');
    if (!container) return null;

    const levelClassMap = {
        success: 'text-bg-success',
        danger: 'text-bg-danger',
        error: 'text-bg-danger',
        warning: 'text-bg-warning',
        info: 'text-bg-primary',
    };
    const bgClass = levelClassMap[level] || 'text-bg-danger';

    const toastEl = documentRef.createElement('div');
    toastEl.className = `toast align-items-center ${bgClass} border-0 shadow`;
    toastEl.setAttribute('role', 'status');
    toastEl.setAttribute('aria-live', 'polite');
    toastEl.setAttribute('aria-atomic', 'true');

    const flexRow = documentRef.createElement('div');
    flexRow.className = 'd-flex';

    const body = documentRef.createElement('div');
    body.className = 'toast-body';
    body.textContent = String(message);

    const closeBtn = documentRef.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'btn-close btn-close-white me-2 m-auto';
    closeBtn.setAttribute('data-bs-dismiss', 'toast');
    closeBtn.setAttribute('aria-label', 'Close');

    flexRow.appendChild(body);
    flexRow.appendChild(closeBtn);
    toastEl.appendChild(flexRow);
    container.appendChild(toastEl);

    if (windowRef && windowRef.bootstrap && typeof windowRef.bootstrap.Toast === 'function') {
        const toast = new windowRef.bootstrap.Toast(toastEl, { delay: 5000, autohide: true });
        toast.show();
        if (typeof toastEl.addEventListener === 'function') {
            toastEl.addEventListener('hidden.bs.toast', () => {
                if (typeof toastEl.remove === 'function') toastEl.remove();
            });
        }
    }
    return toastEl;
}

function initSettingsToasts(documentRef = typeof document !== 'undefined' ? document : null, windowRef = typeof window !== 'undefined' ? window : null) {
    if (!documentRef) return [];
    const source = documentRef.getElementById('settingsToastMessages');
    if (!source) return [];

    const items = source.querySelectorAll('[data-settings-toast]');
    const created = [];
    items.forEach((item) => {
        const message = (item.dataset && item.dataset.toastMessage) || item.textContent || '';
        const level = (item.dataset && item.dataset.toastLevel) || 'success';
        const toastEl = showAppToast(message, level, documentRef, windowRef);
        if (toastEl) created.push(toastEl);
    });
    return created;
}

function initTabUrlPersistence(options) {
    const {
        tabsContainer,
        tabMap,
        defaultKey,
        windowRef,
        skipRestore = false,
        onActivateTab,
    } = options || {};
    const resolvedWin = windowRef || (typeof window !== 'undefined' ? window : null);
    const locationRef = resolvedWin && resolvedWin.location ? resolvedWin.location : null;

    function activate(tabEl) {
        if (!tabEl) return;
        if (typeof onActivateTab === 'function') {
            onActivateTab(tabEl);
            return;
        }
        if (
            resolvedWin
            && resolvedWin.bootstrap
            && resolvedWin.bootstrap.Tab
            && typeof resolvedWin.bootstrap.Tab.getOrCreateInstance === 'function'
        ) {
            const instance = resolvedWin.bootstrap.Tab.getOrCreateInstance(tabEl);
            if (instance && typeof instance.show === 'function') {
                instance.show();
            }
        }
    }

    if (!skipRestore && locationRef && tabMap) {
        const params = new URLSearchParams(locationRef.search || '');
        const rawTab = (params.get('tab') || '').trim().toLowerCase();
        const rawHash = (locationRef.hash || '').replace(/^#/, '').trim().toLowerCase();
        const requestedKey = rawTab || rawHash;
        if (requestedKey && tabMap[requestedKey]) {
            activate(tabMap[requestedKey]);
        }
    }

    if (tabsContainer && typeof tabsContainer.addEventListener === 'function') {
        tabsContainer.addEventListener('shown.bs.tab', (e) => {
            const targetTab = e && e.target ? e.target : null;
            if (
                !targetTab
                || !resolvedWin
                || !resolvedWin.history
                || typeof resolvedWin.history.replaceState !== 'function'
                || !locationRef
            ) {
                return;
            }
            const tabKey = (targetTab.dataset && targetTab.dataset.tabKey) || '';
            if (!tabKey) return;
            const params = new URLSearchParams(locationRef.search || '');
            if (tabKey === defaultKey) {
                params.delete('tab');
            } else {
                params.set('tab', tabKey);
            }
            const queryString = params.toString();
            const nextUrl = `${locationRef.pathname || ''}${queryString ? `?${queryString}` : ''}`;
            resolvedWin.history.replaceState(null, '', nextUrl);
        });
    }
}

function updateTableScrollCueState(container) {
    if (!container || !container.classList) return;
    const clientWidth = Number(container.clientWidth || 0);
    const scrollWidth = Number(container.scrollWidth || 0);
    const scrollLeft = Number(container.scrollLeft || 0);

    if (clientWidth <= 0 || scrollWidth <= clientWidth + 1) {
        container.classList.remove('has-scroll-left', 'has-scroll-right');
        return;
    }

    container.classList.toggle('has-scroll-left', scrollLeft > 1);
    container.classList.toggle('has-scroll-right', scrollLeft + clientWidth < scrollWidth - 1);
}

function initTableScrollCues(
    documentRef = typeof document !== 'undefined' ? document : null,
    windowRef = typeof window !== 'undefined' ? window : null
) {
    if (!documentRef || typeof documentRef.querySelectorAll !== 'function') return [];

    function bindAndRefresh() {
        const containers = Array.from(documentRef.querySelectorAll('.table-responsive'));
        const tracked = [];
        containers.forEach((container) => {
            const hasRosterTable = typeof container.querySelector === 'function'
                && Boolean(container.querySelector('.student-roster-table'));
            const hasExplicitScrollCueClass = container.classList
                && container.classList.contains('teacher-table-scroll');
            if (!hasRosterTable && !hasExplicitScrollCueClass) return;

            if (container.dataset && container.dataset.scrollCueBound !== 'true') {
                container.dataset.scrollCueBound = 'true';
                if (typeof container.addEventListener === 'function') {
                    container.addEventListener('scroll', () => {
                        updateTableScrollCueState(container);
                    }, { passive: true });
                }
            }
            updateTableScrollCueState(container);
            tracked.push(container);
        });
        return tracked;
    }

    const tracked = bindAndRefresh();

    if (typeof documentRef.addEventListener === 'function') {
        documentRef.addEventListener('shown.bs.tab', bindAndRefresh);
        documentRef.addEventListener('tutor:tables-updated', bindAndRefresh);
    }
    if (windowRef && typeof windowRef.addEventListener === 'function') {
        windowRef.addEventListener('resize', bindAndRefresh);
    }
    return tracked;
}

function initAutoOpenModals(documentRef = typeof document !== 'undefined' ? document : null, windowRef = typeof window !== 'undefined' ? window : null) {
    if (!documentRef || !windowRef || !windowRef.bootstrap || !windowRef.bootstrap.Modal) return;
    const modals = documentRef.querySelectorAll('.modal[data-auto-open-modal="true"]');
    modals.forEach((modalEl) => {
        windowRef.bootstrap.Modal.getOrCreateInstance(modalEl).show();
    });
}

function initAvailabilityPreview() {
    const dayPicker = document.getElementById('dayPicker');
    if (!dayPicker || dayPicker.dataset.previewMode !== 'true') return;
    if (dayPicker.dataset.previewInit === 'true') return;
    dayPicker.dataset.previewInit = 'true';

    const prevBtn = document.getElementById('weekPrevBtn');
    const nextBtn = document.getElementById('weekNextBtn');
    const resetBtn = document.getElementById('weekResetBtn');
    const label = document.getElementById('weekRangeLabel');
    const weekAjaxUrl = dayPicker.dataset.weekAjaxUrl;
    const tzFieldWrap = document.querySelector('.preview-tz-field');
    const optionTabs = Array.from(document.querySelectorAll('.preview-option-tab'));

    syncMobileDayStrip(dayPicker);

    let availableZones = [];
    const choicesScript = document.getElementById('timezone-choices-data');
    if (choicesScript && choicesScript.textContent) {
        try {
            const parsed = JSON.parse(choicesScript.textContent);
            if (Array.isArray(parsed)) availableZones = parsed.filter(Boolean);
        } catch (_) {}
    }

    const loadPreviewWeek = async (weekStart, lessonOption, tzName, explicitTz) => {
        if (!weekAjaxUrl) return;
        const targetWeek = weekStart || dayPicker.dataset.currentWeekStart || '';
        const targetOption = lessonOption || dayPicker.dataset.selectedLessonOption || 'trial';
        const targetTz = tzName || dayPicker.dataset.currentTz || 'UTC';
        const query = new URLSearchParams({
            week_start: targetWeek,
            lesson_option: targetOption,
            tz: targetTz,
        });

        try {
            dayPicker.style.opacity = '0.5';
            const response = await fetch(`${weekAjaxUrl}?${query.toString()}`);
            if (!response.ok) return;
            const data = await response.json();

            dayPicker.innerHTML = data.html;
            if (label && data.week_label) label.textContent = data.week_label;
            if (prevBtn) {
                prevBtn.dataset.weekStart = data.prev_week_start;
                prevBtn.disabled = !data.can_go_prev;
            }
            if (nextBtn) {
                nextBtn.dataset.weekStart = data.next_week_start;
            }
            if (resetBtn) {
                resetBtn.classList.toggle('d-none', !data.is_future_week);
                if (data.today_week_start) {
                    resetBtn.dataset.weekStart = data.today_week_start;
                }
            }
            dayPicker.dataset.currentWeekStart = data.week_start || targetWeek;
            dayPicker.dataset.currentDuration = String(data.duration_minutes || dayPicker.dataset.currentDuration || 25);
            dayPicker.dataset.selectedLessonOption = data.lesson_option || targetOption;
            dayPicker.dataset.currentTz = data.viewer_timezone || targetTz;
            if (explicitTz) {
                dayPicker.dataset.tzExplicit = 'true';
            }

            syncMobileDayStrip(dayPicker);
            syncBookingUrlState(
                dayPicker.dataset.currentWeekStart,
                dayPicker.dataset.selectedLessonOption,
                {
                    tzName: dayPicker.dataset.currentTz,
                    includeTz: dayPicker.dataset.tzExplicit === 'true',
                },
            );
        } catch (err) {
            console.error('Error loading preview slots:', err);
        } finally {
            dayPicker.style.opacity = '1';
        }
    };

    let pickerApi = null;
    const isExplicit = dayPicker.dataset.tzExplicit === 'true';
    let initialTz = dayPicker.dataset.currentTz || 'UTC';
    let detectedChanged = false;
    if (!isExplicit && availableZones.length > 0) {
        const detectedTz = detectBrowserTimezone(availableZones);
        if (detectedTz) {
            detectedChanged = detectedTz !== initialTz;
            initialTz = detectedTz;
        }
    }

    if (tzFieldWrap) {
        pickerApi = initSearchableTimezonePicker({
            fieldWrap: tzFieldWrap,
            availableValues: availableZones,
            initialValue: initialTz,
            prefixText: isExplicit ? 'Selected:' : 'Detected:',
            onSelect: (selectedTz) => {
                loadPreviewWeek(
                    dayPicker.dataset.currentWeekStart,
                    dayPicker.dataset.selectedLessonOption,
                    selectedTz,
                    true
                );
            },
        });
    }

    if (!isExplicit && detectedChanged) {
        if (pickerApi) pickerApi.setDisplay(initialTz, 'Detected:');
        loadPreviewWeek(
            dayPicker.dataset.currentWeekStart,
            dayPicker.dataset.selectedLessonOption,
            initialTz,
            false
        );
    }

    optionTabs.forEach((tabBtn) => {
        tabBtn.addEventListener('click', () => {
            const newOption = tabBtn.dataset.lessonOption;
            if (!newOption || tabBtn.classList.contains('active')) return;
            optionTabs.forEach((t) => {
                const active = t === tabBtn;
                t.classList.toggle('active', active);
                t.setAttribute('aria-selected', active ? 'true' : 'false');
            });
            dayPicker.dataset.selectedLessonOption = newOption;
            loadPreviewWeek(
                dayPicker.dataset.currentWeekStart,
                newOption,
                dayPicker.dataset.currentTz,
                dayPicker.dataset.tzExplicit === 'true'
            );
        });
    });

    if (prevBtn) {
        prevBtn.addEventListener('click', () => {
            loadPreviewWeek(
                prevBtn.dataset.weekStart,
                dayPicker.dataset.selectedLessonOption,
                dayPicker.dataset.currentTz,
                dayPicker.dataset.tzExplicit === 'true'
            );
        });
    }
    if (nextBtn) {
        nextBtn.addEventListener('click', () => {
            loadPreviewWeek(
                nextBtn.dataset.weekStart,
                dayPicker.dataset.selectedLessonOption,
                dayPicker.dataset.currentTz,
                dayPicker.dataset.tzExplicit === 'true'
            );
        });
    }
    if (resetBtn) {
        resetBtn.addEventListener('click', () => {
            loadPreviewWeek(
                resetBtn.dataset.weekStart,
                dayPicker.dataset.selectedLessonOption,
                dayPicker.dataset.currentTz,
                dayPicker.dataset.tzExplicit === 'true'
            );
        });
    }
}

function initHomeNextTimesStrip() {
    const stripEl = document.getElementById('next-times');
    if (!stripEl) return;
    if (stripEl.dataset && stripEl.dataset.viewerTzFixed === 'true') return;

    const browserTz = detectBrowserTimezone([]);
    if (!browserTz) return;

    const tzLabel = document.getElementById('nextTimesTzLabel');
    if (tzLabel) {
        tzLabel.textContent = browserTz;
    }

    const calendarLink = document.getElementById('nextTimesCalendarLink');
    if (calendarLink && typeof calendarLink.getAttribute === 'function') {
        const baseHref = calendarLink.getAttribute('href') || '/book/';
        const [pathPart, queryPart = ''] = baseHref.split('?');
        const calParams = new URLSearchParams(queryPart);
        calParams.set('tz', browserTz);
        calendarLink.setAttribute('href', `${pathPart}?${calParams.toString()}`);
    }

    let dayFmt;
    let timeFmt;
    let isoDateFmt;
    try {
        dayFmt = new Intl.DateTimeFormat('en-US', {
            timeZone: browserTz,
            weekday: 'short',
            month: 'short',
            day: 'numeric',
        });
        timeFmt = new Intl.DateTimeFormat('en-GB', {
            timeZone: browserTz,
            hour: '2-digit',
            minute: '2-digit',
            hour12: false,
            hourCycle: 'h23',
        });
        isoDateFmt = new Intl.DateTimeFormat('en-CA', {
            timeZone: browserTz,
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
        });
    } catch (_) {
        return;
    }

    const formatIsoDate = (dateObj) => {
        if (typeof isoDateFmt.formatToParts === 'function') {
            const parts = isoDateFmt.formatToParts(dateObj);
            const year = (parts.find((p) => p.type === 'year') || {}).value;
            const month = (parts.find((p) => p.type === 'month') || {}).value;
            const day = (parts.find((p) => p.type === 'day') || {}).value;
            if (year && month && day) return `${year}-${month}-${day}`;
        }
        return isoDateFmt.format(dateObj);
    };

    const todayIso = formatIsoDate(new Date());
    const todayUtcMs = Date.parse(`${todayIso}T00:00:00Z`);

    const pills = Array.from(stripEl.querySelectorAll('.next-time-pill'));
    pills.forEach((pill) => {
        const rawStartAt = pill.dataset && pill.dataset.startAt;
        if (!rawStartAt) return;
        const parsedDate = new Date(rawStartAt);
        if (Number.isNaN(parsedDate.getTime())) return;

        const dayEl = pill.querySelector('.next-time-pill-day');
        const timeEl = pill.querySelector('.next-time-pill-time');
        if (dayEl) dayEl.textContent = dayFmt.format(parsedDate);
        if (timeEl) {
            const formattedTime = timeFmt.format(parsedDate);
            timeEl.textContent = formattedTime.startsWith('24:') ? `00:${formattedTime.slice(3)}` : formattedTime;
        }

        if (pill.tagName === 'A' && typeof pill.getAttribute === 'function') {
            const slotIsoDate = formatIsoDate(parsedDate);
            const slotUtcMs = Date.parse(`${slotIsoDate}T00:00:00Z`);
            const diffDays = Number.isNaN(todayUtcMs) || Number.isNaN(slotUtcMs)
                ? 0
                : Math.max(0, Math.floor((slotUtcMs - todayUtcMs) / 86400000));
            const weekIndex = Math.floor(diffDays / 7);
            const weekStartDate = new Date(todayUtcMs + weekIndex * 7 * 86400000);
            const weekStartIso = Number.isNaN(weekStartDate.getTime())
                ? slotIsoDate
                : weekStartDate.toISOString().slice(0, 10);

            const lessonOption = (pill.dataset && pill.dataset.lessonOption) || 'trial';
            const bookingBase = (pill.dataset && pill.dataset.bookingUrl) || '/dashboard/student/booking/';
            const signupBase = (pill.dataset && pill.dataset.signupUrl) || '/accounts/signup/';
            const isStudent = pill.dataset && pill.dataset.isStudent === 'true';

            const bookingParams = new URLSearchParams({
                lesson_option: lessonOption,
                week_start: weekStartIso,
                start_at: rawStartAt,
            });
            const bookingTarget = `${bookingBase}?${bookingParams.toString()}`;
            if (isStudent) {
                pill.setAttribute('href', bookingTarget);
            } else {
                const signupParams = new URLSearchParams({ next: bookingTarget });
                pill.setAttribute('href', `${signupBase}?${signupParams.toString()}`);
            }
        }
    });
}

function _loadContactChannelPlaceholders() {
    if (!document || typeof document.getElementById !== 'function') return {};
    const el = document.getElementById('contact-channel-placeholders-data');
    if (!el || !el.textContent) return {};
    try {
        const parsed = JSON.parse(el.textContent);
        return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (_) {
        return {};
    }
}

const _CONTACT_PLATFORM_NAMES = {
    whatsapp: 'WhatsApp',
    line: 'LINE',
    wechat: 'WeChat',
    zalo: 'Zalo',
    telegram: 'Telegram',
    instagram: 'Instagram',
    kakaotalk: 'KakaoTalk',
    other: 'Contact',
};

function _resolveContactChannelPreview(platform, rawValue, rawCustomLabel) {
    const value = (rawValue || '').trim();
    const customLabel = (rawCustomLabel || '').trim();
    const label = platform === 'other'
        ? (customLabel || 'Custom channel')
        : (_CONTACT_PLATFORM_NAMES[platform] || 'Contact');

    if (!value) {
        return platform === 'other' && !customLabel
            ? 'Add a custom label and link or ID.'
            : '';
    }
    if (value.startsWith('//')) {
        return 'Use a full https:// URL or a plain handle/ID.';
    }
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(value) || value.includes('://')) {
        if (/^https:\/\/[^\s<>'"]+$/i.test(value)) {
            return `Opens link: ${value}`;
        }
        return 'Only https:// URLs or plain handles/IDs are allowed.';
    }
    if (platform === 'whatsapp') {
        const waMatch = value.match(/^wa\.me\/(\d{6,20})\/?$/i);
        const digits = waMatch ? waMatch[1] : value.replace(/\D/g, '');
        if (digits.length >= 6 && digits.length <= 20) {
            return `Opens link: https://wa.me/${digits}`;
        }
        return 'Enter a phone number with country code or https://wa.me/ link.';
    }
    if (platform === 'telegram') {
        const tgMatch = value.match(/^(?:t\.me|telegram\.me)\/([A-Za-z0-9_.]{2,64})\/?$/i);
        const handle = tgMatch ? tgMatch[1] : value.replace(/^@+/, '');
        if (/^[A-Za-z0-9_.]{2,64}$/.test(handle)) {
            return `Opens link: https://t.me/${handle}`;
        }
        return 'Enter a valid Telegram @username or https://t.me/ link.';
    }
    if (platform === 'instagram') {
        const igMatch = value.match(/^(?:www\.)?instagram\.com\/([A-Za-z0-9_.]{1,64})\/?$/i);
        const handle = igMatch ? igMatch[1] : value.replace(/^@+/, '');
        if (/^[A-Za-z0-9_.]{1,64}$/.test(handle)) {
            return `Opens link: https://instagram.com/${handle}`;
        }
        return 'Enter a valid Instagram @username or https://instagram.com/ link.';
    }
    if (platform === 'other' && !customLabel) {
        return 'Enter a custom label so visitors know which app this is.';
    }
    return `1-tap copy ID for visitors (${label}: ${value})`;
}

function _markPortfolioSettingsDirty(anchorEl) {
    const bar = document && typeof document.getElementById === 'function'
        ? document.getElementById('portfolioStickySaveBar')
        : null;
    if (bar) {
        bar.classList.remove('d-none');
    }
    const form = anchorEl && typeof anchorEl.closest === 'function'
        ? anchorEl.closest('#portfolioSettingsForm')
        : (document && typeof document.getElementById === 'function'
            ? document.getElementById('portfolioSettingsForm')
            : null);
    if (form && typeof form.dispatchEvent === 'function') {
        const evt = typeof CustomEvent === 'function'
            ? new CustomEvent('portfolio:dirty')
            : { type: 'portfolio:dirty' };
        form.dispatchEvent(evt);
    }
}

function initPortfolioSettingsDirtyBar() {
    if (!document || typeof document.getElementById !== 'function') return;
    const form = document.getElementById('portfolioSettingsForm');
    const stickyBar = document.getElementById('portfolioStickySaveBar');
    if (!form || !stickyBar) return;

    if (form.dataset && form.dataset.dirtyBarBound === 'true') return;
    if (form.dataset) form.dataset.dirtyBarBound = 'true';

    const showBar = () => {
        stickyBar.classList.remove('d-none');
    };
    const hideBar = () => {
        stickyBar.classList.add('d-none');
    };

    form.addEventListener('input', showBar);
    form.addEventListener('change', showBar);
    form.addEventListener('portfolio:dirty', showBar);
    form.addEventListener('submit', hideBar);
}

function initContactChannelsEditor(options = {}) {
    if (!document || typeof document.getElementById !== 'function') return;
    const editor = document.getElementById('contactChannelsEditor');
    const list = document.getElementById('contactChannelsList');
    const addBtn = document.getElementById('addContactChannelBtn');
    const totalInput = document.getElementById('id_channels-TOTAL_FORMS');
    if (!editor || !list || !addBtn || !totalInput) return;

    const maxChannels = parseInt(editor.dataset.maxChannels || '6', 10) || 6;
    const countBadge = document.getElementById('contactChannelsCount');
    const emptyMsg = document.getElementById('noContactChannelsMsg');
    const tableWrap = document.getElementById('contactChannelsTable');
    const template = document.getElementById('contactChannelEmptyTemplate');
    const placeholders = options.placeholders || _loadContactChannelPlaceholders();

    const getVisibleRows = () => Array.from(list.children || []).filter((row) => {
        if (!row || !row.classList || !row.classList.contains('contact-channel-row')) return false;
        const delInput = row.querySelector('.contact-channel-delete');
        const isDeleted = row.classList.contains('is-deleted') || row.classList.contains('d-none') || Boolean(delInput && delInput.checked);
        return !isDeleted;
    });

    const syncRowState = () => {
        const visibleRows = getVisibleRows();
        visibleRows.forEach((row, index) => {
            const orderInput = row.querySelector('.contact-channel-order');
            if (orderInput) orderInput.value = String(index);
            const upBtn = row.querySelector('.contact-channel-move-up');
            const downBtn = row.querySelector('.contact-channel-move-down');
            if (upBtn) upBtn.disabled = index === 0;
            if (downBtn) downBtn.disabled = index === visibleRows.length - 1;
        });

        const count = visibleRows.length;
        if (countBadge) countBadge.textContent = `${count} / ${maxChannels}`;
        if (emptyMsg) emptyMsg.classList.toggle('d-none', count > 0);
        if (tableWrap) tableWrap.classList.toggle('d-none', count === 0);
        addBtn.disabled = count >= maxChannels;
    };

    const updateRowPreview = (row) => {
        const previewEl = row.querySelector('.contact-channel-preview');
        if (!previewEl) return;
        const platformSelect = row.querySelector('.contact-channel-platform');
        const customInput = row.querySelector('.contact-channel-custom-label');
        const valueInput = row.querySelector('.contact-channel-value');
        const platform = (platformSelect && platformSelect.value) || 'whatsapp';
        const previewText = _resolveContactChannelPreview(
            platform,
            valueInput ? valueInput.value : '',
            customInput ? customInput.value : ''
        );
        previewEl.textContent = previewText;
        previewEl.classList.toggle('d-none', !previewText);
    };

    const syncPlatformRow = (row) => {
        const platformSelect = row.querySelector('.contact-channel-platform');
        const customWrap = row.querySelector('.contact-channel-custom-wrap');
        const valueInput = row.querySelector('.contact-channel-value');
        if (!platformSelect) return;
        const platform = platformSelect.value || 'whatsapp';
        if (customWrap) {
            customWrap.classList.toggle('d-none', platform !== 'other');
        }
        if (valueInput && placeholders[platform]) {
            valueInput.setAttribute('placeholder', placeholders[platform]);
        }
        updateRowPreview(row);
    };

    const moveRow = (row, direction) => {
        const visibleRows = getVisibleRows();
        const idx = visibleRows.indexOf(row);
        if (idx === -1) return;
        const targetIdx = idx + direction;
        if (targetIdx < 0 || targetIdx >= visibleRows.length) return;
        const targetRow = visibleRows[targetIdx];
        if (direction < 0) {
            if (typeof row.remove === 'function') row.remove();
            list.insertBefore(row, targetRow);
        } else {
            const afterTarget = visibleRows[targetIdx + 1] || null;
            if (typeof row.remove === 'function') row.remove();
            if (afterTarget) {
                list.insertBefore(row, afterTarget);
            } else {
                list.appendChild(row);
            }
        }
        syncRowState();
        _markPortfolioSettingsDirty(editor);
    };

    const bindRow = (row) => {
        if (!row || (row.dataset && row.dataset.channelRowBound === 'true')) return;
        if (row.dataset) row.dataset.channelRowBound = 'true';

        const platformSelect = row.querySelector('.contact-channel-platform');
        const customInput = row.querySelector('.contact-channel-custom-label');
        const valueInput = row.querySelector('.contact-channel-value');
        const upBtn = row.querySelector('.contact-channel-move-up');
        const downBtn = row.querySelector('.contact-channel-move-down');
        const removeBtn = row.querySelector('.contact-channel-remove');

        syncPlatformRow(row);

        if (platformSelect) {
            platformSelect.addEventListener('change', () => {
                syncPlatformRow(row);
                _markPortfolioSettingsDirty(editor);
            });
        }
        if (customInput) {
            customInput.addEventListener('input', () => {
                updateRowPreview(row);
                _markPortfolioSettingsDirty(editor);
            });
        }
        if (valueInput) {
            valueInput.addEventListener('input', () => {
                updateRowPreview(row);
                _markPortfolioSettingsDirty(editor);
            });
        }
        if (upBtn) {
            upBtn.addEventListener('click', () => moveRow(row, -1));
        }
        if (downBtn) {
            downBtn.addEventListener('click', () => moveRow(row, 1));
        }
        if (removeBtn) {
            removeBtn.addEventListener('click', () => {
                const delInput = row.querySelector('.contact-channel-delete');
                if (delInput) delInput.checked = true;
                row.classList.add('d-none', 'is-deleted');
                syncRowState();
                _markPortfolioSettingsDirty(editor);
            });
        }
    };

    Array.from(list.children || []).forEach((row) => bindRow(row));
    syncRowState();

    if (addBtn.dataset && addBtn.dataset.channelAddBound === 'true') return;
    if (addBtn.dataset) addBtn.dataset.channelAddBound = 'true';

    addBtn.addEventListener('click', () => {
        if (getVisibleRows().length >= maxChannels) {
            syncRowState();
            return;
        }
        const nextIndex = parseInt(totalInput.value, 10) || 0;
        let newRow = null;
        if (typeof options.createRowFromTemplate === 'function') {
            newRow = options.createRowFromTemplate(template, nextIndex);
        } else if (template) {
            const wrapper = document.createElement('div');
            wrapper.innerHTML = template.innerHTML.replace(/__prefix__/g, String(nextIndex));
            newRow = wrapper.firstElementChild;
        }
        if (!newRow) return;
        totalInput.value = String(nextIndex + 1);
        list.appendChild(newRow);
        bindRow(newRow);
        syncRowState();
        _markPortfolioSettingsDirty(editor);
    });
}

function _findCopyStatusTarget(chip) {
    if (!document || typeof document.getElementById !== 'function') return null;
    if (typeof chip.closest === 'function') {
        const scope = chip.closest('.contact-copy-scope');
        if (scope && typeof scope.querySelector === 'function') {
            const scopedStatus = scope.querySelector('.contact-copy-status');
            if (scopedStatus) return scopedStatus;
        }
        const modal = chip.closest('#quickContactModal');
        if (modal) {
            return document.getElementById('quickContactCopyStatus');
        }
        const footer = chip.closest('footer');
        if (footer) {
            return document.getElementById('footerCopyStatus') || document.getElementById('quickContactCopyStatus');
        }
    }
    return (
        document.getElementById('quickContactCopyStatus') ||
        document.getElementById('footerCopyStatus') ||
        document.getElementById('guestInquiriesCopyStatus')
    );
}

function initContactCopyChips() {
    if (!document || typeof document.querySelectorAll !== 'function') return;
    const chips = document.querySelectorAll('.contact-copy-chip');
    if (!chips || chips.length === 0) return;

    const showTransientStatus = (statusEl, message, durationMs) => {
        if (!statusEl) return;
        const seq = String((parseInt((statusEl.dataset && statusEl.dataset.copySeq) || '0', 10) || 0) + 1);
        if (statusEl.dataset) statusEl.dataset.copySeq = seq;
        statusEl.textContent = message;
        statusEl.classList.remove('d-none');
        if (durationMs > 0 && typeof setTimeout === 'function') {
            setTimeout(() => {
                if (statusEl.dataset && statusEl.dataset.copySeq === seq) {
                    statusEl.textContent = '';
                    statusEl.classList.add('d-none');
                }
            }, durationMs);
        }
    };

    chips.forEach((chip) => {
        if (chip.dataset && chip.dataset.copyBound === 'true') return;
        if (chip.dataset) chip.dataset.copyBound = 'true';

        chip.addEventListener('click', async (event) => {
            if (event && typeof event.preventDefault === 'function') {
                event.preventDefault();
            }
            const copyValue = (chip.dataset && chip.dataset.copyValue) || '';
            const channelLabel = (chip.dataset && chip.dataset.channelLabel) || '';
            const defaultLabel = (chip.dataset && chip.dataset.defaultLabel) || '';
            const isIconOnly = Boolean(chip.dataset && chip.dataset.iconOnly === 'true');
            const isIdleHidden = Boolean(chip.dataset && chip.dataset.idleHidden === 'true');
            const textEl = typeof chip.querySelector === 'function'
                ? chip.querySelector('.contact-copy-chip-text')
                : null;
            const statusEl = _findCopyStatusTarget(chip);

            if (!copyValue) return;

            let copied = false;
            if (
                typeof navigator !== 'undefined' &&
                navigator &&
                navigator.clipboard &&
                typeof navigator.clipboard.writeText === 'function'
            ) {
                try {
                    await navigator.clipboard.writeText(copyValue);
                    copied = true;
                } catch (_) {
                    copied = false;
                }
            }

            if (copied) {
                if (chip.dataset) chip.dataset.copyState = 'copied';
                if (textEl) {
                    textEl.classList.remove('d-none');
                    textEl.textContent = 'Copied!';
                }
                if (statusEl) {
                    if (isIconOnly) {
                        const copyNote = channelLabel
                            ? `Copied ${channelLabel}: ${copyValue}`
                            : `Copied: ${copyValue}`;
                        showTransientStatus(statusEl, copyNote, 2500);
                    } else {
                        statusEl.classList.add('d-none');
                        statusEl.textContent = '';
                    }
                }
                if (typeof setTimeout === 'function') {
                    setTimeout(() => {
                        if (chip.dataset && chip.dataset.copyState === 'copied') {
                            delete chip.dataset.copyState;
                            if (textEl) {
                                if (isIdleHidden) {
                                    textEl.textContent = '';
                                    textEl.classList.add('d-none');
                                } else if (defaultLabel) {
                                    textEl.textContent = defaultLabel;
                                }
                            }
                        }
                    }, 2000);
                }
            } else {
                if (chip.dataset) chip.dataset.copyState = 'error';
                if (textEl) {
                    textEl.classList.remove('d-none');
                    textEl.textContent = 'Copy manually';
                }
                if (statusEl) {
                    showTransientStatus(
                        statusEl,
                        `Could not copy automatically. Copy manually: ${copyValue}`,
                        0
                    );
                }
            }
        });
    });
}

function initQuickContactModal() {
    if (!document || typeof document.getElementById !== 'function') return;
    const modalEl = document.getElementById('quickContactModal');
    if (!modalEl) return;

    const form = document.getElementById('quickContactForm');
    const topicInput = document.getElementById('quickContactTopic');
    const topicBanner = document.getElementById('quickContactTopicBanner');
    const messageInput = document.getElementById('quickContactMessage');
    const errorAlert = document.getElementById('quickContactErrorAlert');
    const successBox = document.getElementById('quickContactSuccessBox');
    const successMsg = document.getElementById('quickContactSuccessMsg');
    const sendAnotherBtn = document.getElementById('quickContactSendAnotherBtn');
    const submitBtn = document.getElementById('quickContactSubmitBtn');
    let pendingTopic = 'general';

    const applyTopic = (topic) => {
        const resolved = topic || 'general';
        if (topicInput) {
            topicInput.value = resolved;
        }
        if (topicBanner) {
            topicBanner.classList.toggle('d-none', resolved !== 'alternative_payment');
        }
        if (messageInput && messageInput.dataset) {
            const nextPlaceholder = resolved === 'alternative_payment'
                ? messageInput.dataset.altpayPlaceholder
                : messageInput.dataset.generalPlaceholder;
            if (nextPlaceholder) {
                messageInput.setAttribute('placeholder', nextPlaceholder);
            }
        }
    };

    const showError = (msg) => {
        if (!errorAlert) return;
        errorAlert.textContent = msg || 'Unable to submit your inquiry right now.';
        errorAlert.classList.remove('d-none');
    };

    const resetFeedback = () => {
        if (errorAlert) {
            errorAlert.textContent = '';
            errorAlert.classList.add('d-none');
        }
        if (successBox) {
            successBox.classList.add('d-none');
        }
        if (form) {
            form.classList.remove('d-none');
        }
    };

    if (typeof document.querySelectorAll === 'function') {
        const triggers = document.querySelectorAll('[data-quick-contact-topic]');
        triggers.forEach((trigger) => {
            if (trigger.dataset && trigger.dataset.qcTriggerBound === 'true') return;
            if (trigger.dataset) trigger.dataset.qcTriggerBound = 'true';
            trigger.addEventListener('click', () => {
                pendingTopic = (trigger.dataset && trigger.dataset.quickContactTopic) || 'general';
                applyTopic(pendingTopic);
                resetFeedback();

                if (
                    typeof trigger.closest === 'function' &&
                    typeof bootstrap !== 'undefined' &&
                    bootstrap.Offcanvas
                ) {
                    const offcanvasEl = trigger.closest('#landingNavOffcanvas');
                    if (offcanvasEl && typeof bootstrap.Offcanvas.getInstance === 'function') {
                        const inst = bootstrap.Offcanvas.getInstance(offcanvasEl);
                        if (inst && typeof inst.hide === 'function') inst.hide();
                    }
                }
            });
        });
    }

    if (sendAnotherBtn && !(sendAnotherBtn.dataset && sendAnotherBtn.dataset.qcSendAnotherBound === 'true')) {
        if (sendAnotherBtn.dataset) sendAnotherBtn.dataset.qcSendAnotherBound = 'true';
        sendAnotherBtn.addEventListener('click', () => {
            resetFeedback();
        });
    }

    if (form && !(form.dataset && form.dataset.qcFormBound === 'true')) {
        if (form.dataset) form.dataset.qcFormBound = 'true';
        form.addEventListener('submit', async (event) => {
            if (event && typeof event.preventDefault === 'function') {
                event.preventDefault();
            }
            if (errorAlert) {
                errorAlert.textContent = '';
                errorAlert.classList.add('d-none');
            }

            const nameEl = document.getElementById('quickContactName');
            const contactEl = document.getElementById('quickContactContact');
            const messageEl = document.getElementById('quickContactMessage');
            const timingEl = document.getElementById('quickContactTimingToken');
            const hpEl = document.getElementById('quickContactWebsite');
            const csrfEl = typeof form.querySelector === 'function'
                ? (form.querySelector('input') && form.querySelector('input').name === 'csrfmiddlewaretoken'
                    ? form.querySelector('input')
                    : null)
                : null;

            const payload = new URLSearchParams({
                name: nameEl ? (nameEl.value || '') : '',
                contact: contactEl ? (contactEl.value || '') : '',
                topic: topicInput ? (topicInput.value || 'general') : 'general',
                message: messageEl ? (messageEl.value || '') : '',
                timing_token: timingEl ? (timingEl.value || '') : '',
                website: hpEl ? (hpEl.value || '') : '',
            });
            if (csrfEl && csrfEl.value) {
                payload.set('csrfmiddlewaretoken', csrfEl.value);
            } else {
                const cookieCsrf = getCookie('csrftoken');
                if (cookieCsrf) payload.set('csrfmiddlewaretoken', cookieCsrf);
            }

            const originalLabel = submitBtn ? submitBtn.textContent : 'Send Message';
            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = 'Sending...';
            }

            try {
                const res = await csrfFetch(form.action || '/contact/inquiry/', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/x-www-form-urlencoded',
                        'Accept': 'application/json',
                        'X-Requested-With': 'XMLHttpRequest',
                    },
                    body: payload.toString(),
                });
                let data = {};
                try {
                    data = await res.json();
                } catch (_) {
                    data = {};
                }
                if (res.ok && data.success) {
                    if (nameEl) nameEl.value = '';
                    if (contactEl) contactEl.value = '';
                    if (messageEl) messageEl.value = '';
                    if (hpEl) hpEl.value = '';
                    form.classList.add('d-none');
                    if (successMsg && data.message) {
                        successMsg.textContent = data.message;
                    }
                    if (successBox) {
                        successBox.classList.remove('d-none');
                    }
                } else {
                    showError(data.message || 'Unable to submit your inquiry right now.');
                }
            } catch (_) {
                showError('Network error. Please try again or use a direct channel above.');
            } finally {
                if (submitBtn) {
                    submitBtn.disabled = false;
                    submitBtn.textContent = originalLabel || 'Send Message';
                }
            }
        });
    }

    if (modalEl.dataset && modalEl.dataset.qcModalBound === 'true') return;
    if (modalEl.dataset) modalEl.dataset.qcModalBound = 'true';

    modalEl.addEventListener('show.bs.modal', (event) => {
        const related = event && event.relatedTarget;
        const topic = (related && related.dataset && related.dataset.quickContactTopic)
            || pendingTopic
            || 'general';
        applyTopic(topic);
        resetFeedback();
    });

    modalEl.addEventListener('hidden.bs.modal', () => {
        pendingTopic = 'general';
        applyTopic('general');
        resetFeedback();
    });
}

/* --------------------------------------------------------------------------
   11b. First-Party Funnel Analytics (sendBeacon + keepalive fallback)
   -------------------------------------------------------------------------- */
const _funnelBoundDocuments = new WeakSet();
const _FUNNEL_UTM_RE = /^[A-Za-z0-9._-]{1,64}$/;
const _FUNNEL_DOMAIN_RE = /^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$/;
const _FUNNEL_ALLOWED_OPTIONS = new Set(['trial', 'regular_25', 'regular_50']);

function _resolveFunnelCsrfToken(documentRef = typeof document !== 'undefined' ? document : null) {
    const cookieToken = getCookie('csrftoken');
    if (cookieToken) return cookieToken;
    if (documentRef && typeof documentRef.querySelectorAll === 'function') {
        const inputs = documentRef.querySelectorAll('input');
        for (let i = 0; i < inputs.length; i++) {
            const el = inputs[i];
            if (el && el.name === 'csrfmiddlewaretoken' && el.value) {
                return el.value;
            }
        }
    }
    return '';
}

function _extractFunnelUtmSource(searchStr) {
    if (!searchStr || typeof URLSearchParams === 'undefined') return '';
    try {
        const raw = (new URLSearchParams(searchStr).get('utm_source') || '').trim();
        if (!raw || raw.includes('@') || !_FUNNEL_UTM_RE.test(raw)) return '';
        return raw;
    } catch (_) {
        return '';
    }
}

function _extractFunnelReferrerDomain(referrerStr, currentHost) {
    if (!referrerStr || typeof URL === 'undefined') return '';
    try {
        const parsed = new URL(referrerStr);
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return '';
        const host = (parsed.hostname || '').toLowerCase();
        if (!host || (currentHost && host === String(currentHost).toLowerCase())) {
            return '';
        }
        if (!_FUNNEL_DOMAIN_RE.test(host)) return '';
        return host;
    } catch (_) {
        return '';
    }
}

function _dispatchFunnelBeacon(beaconUrl, payload, csrfToken, { navigatorRef, fetchRef } = {}) {
    if (!beaconUrl || !payload || !payload.event_name || !csrfToken) return false;

    const navRef = navigatorRef !== undefined
        ? navigatorRef
        : (typeof navigator !== 'undefined' ? navigator : null);
    if (navRef && typeof navRef.sendBeacon === 'function' && typeof URLSearchParams !== 'undefined') {
        const params = new URLSearchParams();
        params.set('csrfmiddlewaretoken', csrfToken);
        params.set('event_name', payload.event_name);
        if (payload.utm_source) params.set('utm_source', payload.utm_source);
        if (payload.referrer_domain) params.set('referrer_domain', payload.referrer_domain);
        if (payload.metadata && Object.keys(payload.metadata).length > 0) {
            params.set('metadata', JSON.stringify(payload.metadata));
        }
        try {
            if (navRef.sendBeacon(beaconUrl, params)) {
                return true;
            }
        } catch (_) {}
    }

    const activeFetch = fetchRef !== undefined
        ? fetchRef
        : (typeof fetch === 'function' ? fetch : null);
    if (typeof activeFetch === 'function') {
        const jsonBody = { event_name: payload.event_name };
        if (payload.utm_source) jsonBody.utm_source = payload.utm_source;
        if (payload.referrer_domain) jsonBody.referrer_domain = payload.referrer_domain;
        if (payload.metadata && Object.keys(payload.metadata).length > 0) {
            jsonBody.metadata = payload.metadata;
        }
        try {
            const req = activeFetch(beaconUrl, {
                method: 'POST',
                keepalive: true,
                credentials: 'same-origin',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken,
                },
                body: JSON.stringify(jsonBody),
            });
            if (req && typeof req.catch === 'function') {
                req.catch(() => {});
            }
            return true;
        } catch (_) {}
    }
    return false;
}

function initFunnelAnalytics({
    documentRef = typeof document !== 'undefined' ? document : null,
    windowRef = typeof window !== 'undefined' ? window : null,
    navigatorRef = undefined,
    fetchRef = undefined,
} = {}) {
    if (!documentRef) return;
    const configEl = documentRef.getElementById('funnelAnalyticsConfig');
    if (!configEl || !configEl.dataset) return;
    if (configEl.dataset.funnelSkip === 'true') return;

    const beaconUrl = configEl.dataset.beaconUrl || '';
    if (!beaconUrl) return;

    const loc = windowRef && windowRef.location ? windowRef.location : {};
    const utmSource = _extractFunnelUtmSource(loc.search || '');
    const referrerDomain = _extractFunnelReferrerDomain(documentRef.referrer || '', loc.hostname || '');

    const emit = (eventName, metadata = null) => {
        const csrfToken = _resolveFunnelCsrfToken(documentRef);
        if (!csrfToken) return false;
        return _dispatchFunnelBeacon(
            beaconUrl,
            {
                event_name: eventName,
                utm_source: utmSource,
                referrer_domain: referrerDomain,
                metadata,
            },
            csrfToken,
            { navigatorRef, fetchRef },
        );
    };

    const pageEvent = (configEl.dataset.pageEvent || '').trim();
    if (pageEvent && configEl.dataset.funnelPageSent !== 'true') {
        configEl.dataset.funnelPageSent = 'true';
        emit(pageEvent);
    }

    if (_funnelBoundDocuments.has(documentRef)) return;
    _funnelBoundDocuments.add(documentRef);

    if (typeof documentRef.addEventListener === 'function') {
        documentRef.addEventListener('click', (event) => {
            const target = event && event.target;
            if (!target || typeof target.closest !== 'function') return;
            const slotEl = target.closest('.next-time-pill, .preview-slot-link');
            if (!slotEl || slotEl.tagName !== 'A') return;

            let source = '';
            let rawOption = '';
            if (slotEl.classList && slotEl.classList.contains('next-time-pill')) {
                source = 'home_strip';
                rawOption = (slotEl.dataset && slotEl.dataset.lessonOption) || 'trial';
            } else {
                source = 'availability_preview';
                const dayPicker = documentRef.getElementById('dayPicker');
                rawOption = (dayPicker && dayPicker.dataset && dayPicker.dataset.selectedLessonOption) || 'trial';
            }

            const metadata = { source };
            if (_FUNNEL_ALLOWED_OPTIONS.has(rawOption)) {
                metadata.lesson_option = rawOption;
            }
            emit('slot_clicked', metadata);
        });
    }
}

/* --------------------------------------------------------------------------
   12. Single Application Bootstrap
   -------------------------------------------------------------------------- */
if (typeof document !== 'undefined') {
    document.addEventListener('DOMContentLoaded', () => {
        initFunnelAnalytics();
        initSignupTimezoneDetection();
        initPasswordToggles();
        initYouTubeFacades();
        initCancellationHashModal();
        initLessonCardsScroll();
        initWeekNav();
        initAvailabilityPreview();
        initHomeNextTimesStrip();
        initTermsAcceptanceModal();
        initBookingModal();
        initVerificationBanner();
        initPendingRequestsStrip();
        initLessonDetailModalManager();
        initLessonRequestsManager();
        initScheduleModal();
        initOverrideScheduleModal();
        initCalendarView();
        initPortfolioSettingsDirtyBar();
        initContactChannelsEditor();
        initContactCopyChips();
        initQuickContactModal();
        initCertificateManager();
        initPendingReviewsManager();
        initLessonJoinWindowWatcher();
        initWalletBadgePopover();
        initSettingsToasts();
        initAutoOpenModals();
        initTableScrollCues();
    });
}

if (typeof window !== 'undefined') {
    window.TutorApp = Object.assign(window.TutorApp || {}, {
        initTabUrlPersistence,
        initTableScrollCues,
    });
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = {
        initLessonCardsScroll,
        initPendingRequestsStrip,
        initReviewStarPicker,
        initLessonDetailModalManager,
        loadLessonDetailModal,
        initCalendarView,
        showAppToast,
        initTermsAcceptanceModal,
        openTermsAcceptanceModal,
        initBookingModal,
        initVerificationBanner,
        findSlotButtonByStartAt,
        initLessonJoinWindowWatcher,
        updateLessonJoinWindows,
        updateLessonRequestsBadge,
        getLessonRequestsBadgeCount,
        handleLessonRequestNotification,
        initLessonRequestsManager,
        resetProcessedNotificationIds,
        processedLessonRequestNotificationIds,
        scrollToTargetLessonCard,
        syncBookingPaymentSourceSelector,
        updateBookingSourceHorizonNote,
        updateModalFundingDisplay,
        getSelectedBookingFundingInfo,
        syncBookingUrlState,
        buildBookingNextUrl,
        syncMobileDayStrip,
        initWeekNav,
        initAvailabilityPreview,
        initHomeNextTimesStrip,
        detectBrowserTimezone,
        initPasswordToggles,
        initSignupTimezoneDetection,
        normalizeBrowserTimezone,
        initYouTubeFacades,
        initCancellationHashModal,
        initSettingsToasts,
        initAutoOpenModals,
        initScheduleModal,
        initOverrideScheduleModal,
        initTabUrlPersistence,
        initTableScrollCues,
        initPortfolioSettingsDirtyBar,
        initContactChannelsEditor,
        initContactCopyChips,
        initQuickContactModal,
        initFunnelAnalytics,
    };
}