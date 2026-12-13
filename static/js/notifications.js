/**
 * notifications.js - Real-time notification bell, dropdown, toast alerts,
 * and resilient WebSocket client with exponential backoff auto-reconnect.
 */

(function (root, factory) {
    if (typeof module === 'object' && module.exports) {
        module.exports = factory();
    } else {
        root.NotificationsClient = factory();
    }
}(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    const RECONNECT_INTERVALS = [1000, 2000, 5000, 10000];

    function getCsrfToken() {
        let cookieValue = null;
        if (typeof document !== 'undefined' && document.cookie && document.cookie !== '') {
            const cookies = document.cookie.split(';');
            for (let i = 0; i < cookies.length; i++) {
                const cookie = cookies[i].trim();
                if (cookie.substring(0, 10) === 'csrftoken=') {
                    cookieValue = decodeURIComponent(cookie.substring(10));
                    break;
                }
            }
        }
        return cookieValue;
    }

    function getLevelIconHtml(level) {
        switch (level) {
            case 'success':
                return '<i class="bi bi-check-circle-fill text-success fs-5"></i>';
            case 'warning':
                return '<i class="bi bi-exclamation-triangle-fill text-warning fs-5"></i>';
            case 'info':
            default:
                return '<i class="bi bi-info-circle-fill text-primary fs-5"></i>';
        }
    }

    function getWebSocketUrl(path = '/ws/notifications/') {
        if (typeof window === 'undefined') return '';
        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        return `${protocol}//${window.location.host}${path}`;
    }

    function getCurrentUnreadCount(elements = {}) {
        const badgeCount = elements.badgeCount || (typeof document !== 'undefined' ? document.getElementById('notificationBadgeCount') : null);
        if (badgeCount) {
            return parseInt(badgeCount.textContent, 10) || 0;
        }
        return 0;
    }

    function updateUnreadCount(count, elements = {}) {
        const n = Math.max(0, parseInt(count, 10) || 0);

        const badge = elements.badge || (typeof document !== 'undefined' ? document.getElementById('notificationBadge') : null);
        const badgeCount = elements.badgeCount || (typeof document !== 'undefined' ? document.getElementById('notificationBadgeCount') : null);
        const dropdownCountBadge = elements.dropdownCountBadge || (typeof document !== 'undefined' ? document.getElementById('notificationDropdownCountBadge') : null);
        const markAllBtn = elements.markAllBtn || (typeof document !== 'undefined' ? document.getElementById('markAllReadBtn') : null);

        if (badgeCount) {
            badgeCount.textContent = String(n);
        }

        if (badge) {
            if (n === 0) {
                badge.classList.add('d-none');
            } else {
                badge.classList.remove('d-none');
            }
        }

        if (dropdownCountBadge) {
            dropdownCountBadge.textContent = `${n} unread`;
        }

        if (markAllBtn) {
            markAllBtn.disabled = (n === 0);
            if (n === 0) {
                markAllBtn.classList.add('d-none');
            } else {
                markAllBtn.classList.remove('d-none');
            }
        }
    }

    function updateUnreadChatCount(count, elements = {}) {
        const n = Math.max(0, parseInt(count, 10) || 0);

        const chatBadge = elements.chatBadge || (typeof document !== 'undefined' ? document.getElementById('chatBadge') : null);
        const chatBadgeCount = elements.chatBadgeCount || (typeof document !== 'undefined' ? document.getElementById('chatBadgeCount') : null);

        if (chatBadgeCount) {
            chatBadgeCount.textContent = String(n);
        }

        if (chatBadge) {
            if (n === 0) {
                chatBadge.classList.add('d-none');
            } else {
                chatBadge.classList.remove('d-none');
            }
        }
    }

    function createPopoverEmptyState(text) {
        const empty = document.createElement('div');
        empty.className = 'p-4 text-center text-muted small';
        empty.textContent = text;
        return empty;
    }

    function renderChatPopover(data, bodyEl, footerLinkEl) {
        if (!bodyEl || typeof document === 'undefined') return;
        bodyEl.innerHTML = '';

        if (!data) {
            bodyEl.appendChild(createPopoverEmptyState('Unable to load messages.'));
            return;
        }

        if (footerLinkEl) {
            if (data.inbox_url && typeof footerLinkEl.setAttribute === 'function') {
                footerLinkEl.setAttribute('href', data.inbox_url);
            }
            footerLinkEl.textContent = data.role === 'teacher' ? 'Open Messages →' : 'Open full chat →';
        }

        if (data.role === 'teacher') {
            const threads = Array.isArray(data.threads) ? data.threads : [];
            if (threads.length === 0) {
                bodyEl.appendChild(createPopoverEmptyState('No conversations yet'));
                return;
            }
            threads.forEach((thread) => {
                const row = document.createElement('a');
                row.className = 'chat-popover-thread';
                row.setAttribute('href', thread.url || data.inbox_url || '/messages/');

                if (thread.avatar_url) {
                    const img = document.createElement('img');
                    img.className = 'chat-popover-avatar-img';
                    img.setAttribute('src', thread.avatar_url);
                    img.setAttribute('alt', `${thread.counterpart_name || 'Student'} avatar`);
                    row.appendChild(img);
                } else {
                    const fallback = document.createElement('div');
                    fallback.className = 'chat-popover-avatar-fallback';
                    fallback.style.backgroundColor = thread.color || 'var(--brand-primary)';
                    fallback.textContent = thread.initial || '?';
                    row.appendChild(fallback);
                }

                const content = document.createElement('div');
                content.className = 'flex-grow-1 min-w-0';

                const topRow = document.createElement('div');
                topRow.className = 'd-flex align-items-baseline justify-content-between gap-2 mb-1';

                const nameEl = document.createElement('span');
                nameEl.className = `small text-truncate ${thread.unread_count > 0 ? 'fw-bold text-dark' : 'fw-semibold text-dark'}`;
                nameEl.textContent = thread.counterpart_name || 'Student';
                topRow.appendChild(nameEl);

                const timeEl = document.createElement('small');
                timeEl.className = 'text-muted text-nowrap flex-shrink-0';
                timeEl.style.fontSize = '0.75rem';
                timeEl.textContent = thread.time_label || '';
                topRow.appendChild(timeEl);

                content.appendChild(topRow);

                const bottomRow = document.createElement('div');
                bottomRow.className = 'd-flex align-items-center justify-content-between gap-2';

                const snippetEl = document.createElement('p');
                snippetEl.className = `mb-0 small text-truncate ${thread.unread_count > 0 ? 'fw-semibold text-dark' : 'text-muted'}`;
                snippetEl.textContent = thread.snippet || 'No message text';
                bottomRow.appendChild(snippetEl);

                if (thread.unread_count > 0) {
                    const badge = document.createElement('span');
                    badge.className = 'badge rounded-pill bg-primary flex-shrink-0';
                    badge.textContent = String(thread.unread_count);
                    bottomRow.appendChild(badge);
                }

                content.appendChild(bottomRow);
                row.appendChild(content);
                bodyEl.appendChild(row);
            });
            return;
        }

        const msgs = Array.isArray(data.messages) ? data.messages : [];
        if (msgs.length === 0) {
            bodyEl.appendChild(createPopoverEmptyState('No messages yet'));
            return;
        }

        msgs.forEach((msg) => {
            const item = document.createElement('div');
            item.className = 'chat-popover-msg';

            const topRow = document.createElement('div');
            topRow.className = 'd-flex align-items-baseline justify-content-between gap-2 mb-1';

            const senderEl = document.createElement('span');
            senderEl.className = `small fw-semibold ${msg.is_own ? 'text-primary' : 'text-dark'}`;
            senderEl.textContent = msg.sender_name || '';
            topRow.appendChild(senderEl);

            const timeEl = document.createElement('small');
            timeEl.className = 'text-muted text-nowrap flex-shrink-0';
            timeEl.style.fontSize = '0.75rem';
            timeEl.textContent = msg.time_label || '';
            topRow.appendChild(timeEl);

            const textEl = document.createElement('p');
            textEl.className = 'mb-0 small text-muted text-truncate';
            textEl.textContent = msg.text || '';

            item.appendChild(topRow);
            item.appendChild(textEl);
            bodyEl.appendChild(item);
        });
    }

    async function loadChatPopover(options = {}) {
        if (typeof document === 'undefined' || typeof fetch !== 'function') return null;
        const chatBtn = options.chatBtn || document.getElementById('chatInboxBtn');
        const bodyEl = options.bodyEl || document.getElementById('chatPopoverBody');
        const footerLinkEl = options.footerLinkEl || document.getElementById('chatPopoverFooterLink');
        if (!chatBtn || !bodyEl) return null;

        const popoverUrl = (chatBtn.dataset && chatBtn.dataset.popoverUrl) || '/messages/recent-popover/';
        try {
            const response = await fetch(popoverUrl, {
                headers: { 'X-Requested-With': 'XMLHttpRequest' },
            });
            if (!response.ok) {
                bodyEl.innerHTML = '';
                bodyEl.appendChild(createPopoverEmptyState('Unable to load messages.'));
                return null;
            }
            const data = await response.json();
            renderChatPopover(data, bodyEl, footerLinkEl);
            if (typeof data.unread_count !== 'undefined') {
                updateUnreadChatCount(data.unread_count, options.elements || {});
            }
            return data;
        } catch (err) {
            bodyEl.innerHTML = '';
            bodyEl.appendChild(createPopoverEmptyState('Unable to load messages.'));
            return null;
        }
    }

    function handleWalletBalanceUpdated(data) {
        if (!data || typeof document === 'undefined') return;
        const avail = data.available_balance;
        const reserved = data.reserved_balance;
        const pkgBal = data.package_balance;
        const settled = data.settled_balance;

        const navbarAmount = document.getElementById('navbarWalletAmount');
        if (navbarAmount && typeof avail !== 'undefined') {
            navbarAmount.textContent = `$${avail}`;
        }

        const navbarBadge = document.getElementById('navbarWalletBadge');
        if (navbarBadge && typeof avail !== 'undefined') {
            if (typeof navbarBadge.setAttribute === 'function') {
                navbarBadge.setAttribute('aria-label', `Wallet balance $${avail}`);
                if (typeof reserved !== 'undefined' && typeof settled !== 'undefined') {
                    const pkgDisplay = typeof pkgBal !== 'undefined' ? pkgBal : '0.00';
                    const popoverHtml = `<div class='small tabular-nums'><div>Available Balance: <strong>$${avail}</strong></div><div>Reserved Funds: <strong>$${reserved}</strong></div><div>Package Balance: <strong>$${pkgDisplay}</strong></div><div>Total Balance: <strong>$${settled}</strong></div></div>`;
                    navbarBadge.setAttribute('data-bs-content', popoverHtml);
                    if (
                        typeof window !== 'undefined'
                        && window.bootstrap
                        && window.bootstrap.Popover
                        && typeof window.bootstrap.Popover.getInstance === 'function'
                    ) {
                        const popoverInstance = window.bootstrap.Popover.getInstance(navbarBadge);
                        if (popoverInstance && typeof popoverInstance.setContent === 'function') {
                            popoverInstance.setContent({ '.popover-body': popoverHtml });
                        }
                    }
                }
            }
        }

        const summaryMappings = [
            ['walletAvailableBalanceValue', avail],
            ['walletReservedBalanceValue', reserved],
            ['walletPackageBalanceValue', pkgBal],
            ['walletSettledBalanceValue', settled],
        ];
        for (let i = 0; i < summaryMappings.length; i++) {
            const [elId, val] = summaryMappings[i];
            if (typeof val === 'undefined') continue;
            const el = document.getElementById(elId);
            if (el) el.textContent = `$${val}`;
        }
    }

    function prependNotificationItem(data, listEl) {
        if (!listEl || typeof document === 'undefined') return null;

        const emptyMsg = listEl.querySelector('#noNotificationsMessage');
        if (emptyMsg) {
            emptyMsg.remove();
        }

        // Check if item already exists
        const existing = listEl.querySelector(`.notification-item[data-id="${data.id}"]`);
        if (existing) {
            return existing;
        }

        const item = document.createElement('div');
        item.className = 'notification-item p-3 border-bottom d-flex gap-3 align-items-start notification-unread';
        item.dataset.id = String(data.id);
        if (data.action_url) {
            item.dataset.actionUrl = data.action_url;
        }
        item.setAttribute('role', 'button');
        item.setAttribute('tabindex', '0');

        const iconWrapper = document.createElement('div');
        iconWrapper.className = 'notification-icon-wrapper flex-shrink-0 mt-1';
        iconWrapper.innerHTML = getLevelIconHtml(data.level);
        item.appendChild(iconWrapper);

        const contentWrapper = document.createElement('div');
        contentWrapper.className = 'flex-grow-1 min-w-0';

        const headerRow = document.createElement('div');
        headerRow.className = 'd-flex align-items-center justify-content-between gap-2 mb-1';

        const titleEl = document.createElement('span');
        titleEl.className = 'fw-semibold text-truncate small text-dark';
        titleEl.textContent = data.title;
        headerRow.appendChild(titleEl);

        const timeEl = document.createElement('small');
        timeEl.className = 'text-muted text-nowrap notification-time';
        timeEl.style.fontSize = '0.75rem';
        timeEl.textContent = 'Just now';
        headerRow.appendChild(timeEl);

        contentWrapper.appendChild(headerRow);

        const messageEl = document.createElement('p');
        messageEl.className = 'mb-0 text-muted small text-break';
        messageEl.textContent = data.message;
        contentWrapper.appendChild(messageEl);

        item.appendChild(contentWrapper);

        const dot = document.createElement('span');
        dot.className = 'notification-dot bg-primary rounded-circle flex-shrink-0 mt-2';
        dot.setAttribute('title', 'Unread');
        item.appendChild(dot);

        // Prepend as first child
        if (listEl.firstChild) {
            listEl.insertBefore(item, listEl.firstChild);
        } else {
            listEl.appendChild(item);
        }

        // Enforce 20-item cap
        const items = listEl.querySelectorAll('.notification-item');
        if (items.length > 20) {
            items[items.length - 1].remove();
        }

        return item;
    }

    function showNotificationToast(data, containerEl, options = {}) {
        if (!containerEl || typeof document === 'undefined') return null;
        const elements = options.elements || {};

        const toastEl = document.createElement('div');
        toastEl.className = 'toast align-items-center border-0 shadow notification-toast';
        toastEl.setAttribute('role', 'alert');
        toastEl.setAttribute('aria-live', 'assertive');
        toastEl.setAttribute('aria-atomic', 'true');

        const flexRow = document.createElement('div');
        flexRow.className = 'd-flex';

        const toastBody = document.createElement('div');
        toastBody.className = 'toast-body d-flex gap-3 align-items-start flex-grow-1';
        if (data.action_url) {
            toastBody.style.cursor = 'pointer';
        }

        const iconWrapper = document.createElement('div');
        iconWrapper.className = 'notification-icon-wrapper flex-shrink-0 mt-1';
        iconWrapper.innerHTML = getLevelIconHtml(data.level);
        toastBody.appendChild(iconWrapper);

        const textWrapper = document.createElement('div');
        textWrapper.className = 'flex-grow-1 min-w-0';

        const titleEl = document.createElement('strong');
        titleEl.className = 'd-block mb-1 text-dark small text-truncate';
        titleEl.textContent = data.title;
        textWrapper.appendChild(titleEl);

        const msgEl = document.createElement('div');
        msgEl.className = 'text-muted small text-break';
        msgEl.textContent = data.message;
        textWrapper.appendChild(msgEl);

        toastBody.appendChild(textWrapper);
        flexRow.appendChild(toastBody);

        const closeBtn = document.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'btn-close me-2 m-auto';
        closeBtn.setAttribute('data-bs-dismiss', 'toast');
        closeBtn.setAttribute('aria-label', 'Close');
        flexRow.appendChild(closeBtn);

        toastEl.appendChild(flexRow);
        containerEl.appendChild(toastEl);

        // Click handler on toast body to navigate and mark as read
        if (data.action_url) {
            toastBody.addEventListener('click', async (e) => {
                // If close button was clicked, don't navigate
                if (e.target && e.target.closest('.btn-close')) return;
                try {
                    if (data.id) {
                        await markNotificationAsRead(data.id, { elements });
                    }
                } finally {
                    if (typeof window !== 'undefined') {
                        window.location.href = data.action_url;
                    }
                }
            });
        }

        // Initialize Bootstrap Toast if available
        if (typeof window !== 'undefined' && window.bootstrap && typeof window.bootstrap.Toast === 'function') {
            const toast = new window.bootstrap.Toast(toastEl, { delay: 6000, autohide: true });
            toast.show();
            toastEl.addEventListener('hidden.bs.toast', () => {
                toastEl.remove();
            });
        }

        return toastEl;
    }

    function markNotificationItemReadInDom(id, listEl) {
        if (!id) return;
        const container = listEl || (typeof document !== 'undefined' ? document : null);
        if (!container) return;
        const item = container.querySelector(`.notification-item[data-id="${id}"]`);
        if (item) {
            item.classList.remove('notification-unread', 'bg-light-subtle');
            const dot = item.querySelector('.notification-dot');
            if (dot) dot.remove();
        }
    }

    function handleNotificationReadEvent(payload, options = {}) {
        const data = (payload && payload.detail) ? payload.detail : payload;
        if (!data) return;
        const elements = options.elements || {};
        const listEl = options.listEl || elements.list || (typeof document !== 'undefined' ? document.getElementById('notificationList') : null);

        if (typeof data.unread_count !== 'undefined') {
            updateUnreadCount(data.unread_count, elements);
        }

        if (Array.isArray(data.notification_ids)) {
            data.notification_ids.forEach(id => {
                markNotificationItemReadInDom(id, listEl);
            });
        }
    }

    async function markNotificationAsRead(id, options = {}) {
        if (!id) return;
        const elements = options.elements || {};
        const url = `/notifications/${id}/read/`;

        // Update UI immediately (optimistic update)
        markNotificationItemReadInDom(id, elements.list);

        try {
            const response = await fetch(url, {
                method: 'POST',
                keepalive: true,
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken() || '',
                },
            });

            if (response.ok) {
                const data = await response.json();
                if (data && typeof data.unread_count !== 'undefined') {
                    updateUnreadCount(data.unread_count, elements);
                }
            }
        } catch (err) {
            console.error('Failed to mark notification as read:', err);
        }
    }

    async function markAllNotificationsAsRead(options = {}) {
        const elements = options.elements || {};
        const list = options.list || (typeof document !== 'undefined' ? document.getElementById('notificationList') : null);
        const url = '/notifications/mark-all-read/';

        // Optimistically clear unread indicators
        if (list) {
            const unreadItems = list.querySelectorAll('.notification-unread');
            unreadItems.forEach(item => {
                item.classList.remove('notification-unread', 'bg-light-subtle');
            });
            const dots = list.querySelectorAll('.notification-dot');
            dots.forEach(dot => dot.remove());
        }
        updateUnreadCount(0, elements);

        try {
            const response = await fetch(url, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken() || '',
                },
            });

            if (response.ok) {
                const data = await response.json();
                if (data && typeof data.unread_count !== 'undefined') {
                    updateUnreadCount(data.unread_count, elements);
                }
            }
        } catch (err) {
            console.error('Failed to mark all notifications as read:', err);
        }
    }

    async function handleNotificationClick(itemEl, options = {}) {
        if (!itemEl) return;
        const id = itemEl.dataset.id;
        const actionUrl = itemEl.dataset.actionUrl;
        const windowObj = options.windowObj || (typeof window !== 'undefined' ? window : null);
        const elements = options.elements || {};

        if (itemEl.classList.contains('notification-unread')) {
            itemEl.classList.remove('notification-unread', 'bg-light-subtle');
            const dot = itemEl.querySelector('.notification-dot');
            if (dot) dot.remove();
            try {
                await markNotificationAsRead(id, { elements });
            } catch (err) {
                console.error('Failed marking notification read on click:', err);
            }
        }

        if (actionUrl && windowObj) {
            windowObj.location.href = actionUrl;
        }
    }

    function connectNotificationWebSocket(options = {}) {
        const WebSocketClass = options.WebSocketClass || (typeof window !== 'undefined' ? window.WebSocket : null);
        if (!WebSocketClass) return null;

        const url = options.url || getWebSocketUrl('/ws/notifications/');
        const intervals = options.reconnectIntervals || RECONNECT_INTERVALS;
        const elements = options.elements || {};
        const listEl = elements.list || (typeof document !== 'undefined' ? document.getElementById('notificationList') : null);
        const toastContainerEl = elements.toastContainer || (typeof document !== 'undefined' ? document.getElementById('notificationToastContainer') : null);

        let reconnectAttempts = 0;
        let reconnectTimer = null;
        let socket = null;
        let isExplicitlyClosed = false;
        let recentTopupNotificationAt = 0;
        let recentWalletCreditToast = null;
        const toastedNotificationIds = new Set();
        const suppressedToastUntilByEvent = new Map();
        const TOPUP_TOAST_DEDUP_WINDOW_MS = 5000;

        function handleSuppressToastEvent(event) {
            const detail = event && event.detail;
            if (!detail || !detail.eventType) return;
            if (detail.active === false) {
                suppressedToastUntilByEvent.delete(detail.eventType);
                return;
            }
            const durationMs = typeof detail.durationMs === 'number' && detail.durationMs > 0
                ? detail.durationMs
                : TOPUP_TOAST_DEDUP_WINDOW_MS;
            suppressedToastUntilByEvent.set(detail.eventType, Date.now() + durationMs);
        }

        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
            document.addEventListener('tutor:suppress-notification-toast', handleSuppressToastEvent);
        }

        function dismissToastElement(toastEl) {
            if (!toastEl) return;
            if (
                typeof window !== 'undefined'
                && window.bootstrap
                && window.bootstrap.Toast
                && typeof window.bootstrap.Toast.getInstance === 'function'
            ) {
                const instance = window.bootstrap.Toast.getInstance(toastEl);
                if (instance && typeof instance.dispose === 'function') {
                    instance.dispose();
                }
            }
            if (typeof toastEl.remove === 'function') {
                toastEl.remove();
            }
        }

        function connect() {
            if (isExplicitlyClosed) return;

            try {
                socket = new WebSocketClass(url);
            } catch (err) {
                console.error('WebSocket initialization error:', err);
                scheduleReconnect();
                return;
            }

            socket.onopen = function () {
                reconnectAttempts = 0;
            };

            function dispatchNotificationEvent(eventName, detail) {
                if (typeof document !== 'undefined' && typeof document.dispatchEvent === 'function') {
                    document.dispatchEvent(new CustomEvent(eventName, { detail }));
                }
            }

            socket.onmessage = function (event) {
                try {
                    const data = JSON.parse(event.data);
                    if (data && data.type === 'notification_message') {
                        const newCount = typeof data.unread_count !== 'undefined'
                            ? data.unread_count
                            : getCurrentUnreadCount(elements) + 1;

                        updateUnreadCount(newCount, elements);

                        if (listEl) {
                            prependNotificationItem(data, listEl);
                        }
                        if (toastContainerEl) {
                            const isTopupOutcome = (
                                data.event_type === 'topup_credited'
                                || data.event_type === 'topup_rejected'
                            );
                            const alreadyToasted = (
                                typeof data.id !== 'undefined'
                                && data.id !== null
                                && toastedNotificationIds.has(data.id)
                            );
                            if (isTopupOutcome) {
                                const now = Date.now();
                                recentTopupNotificationAt = now;
                                if (
                                    data.event_type === 'topup_credited'
                                    && recentWalletCreditToast
                                    && (now - recentWalletCreditToast.timestamp) < TOPUP_TOAST_DEDUP_WINDOW_MS
                                ) {
                                    dismissToastElement(recentWalletCreditToast.toastEl);
                                    recentWalletCreditToast = null;
                                }
                            }
                            const suppressUntil = data.event_type
                                ? (suppressedToastUntilByEvent.get(data.event_type) || 0)
                                : 0;
                            const isSuppressedByPageAction = suppressUntil > Date.now();
                            if (!alreadyToasted && !isSuppressedByPageAction) {
                                if (typeof data.id !== 'undefined' && data.id !== null) {
                                    toastedNotificationIds.add(data.id);
                                }
                                showNotificationToast(data, toastContainerEl, { elements });
                            }
                        }

                        dispatchNotificationEvent('tutor:notification', data);
                    } else if (data && data.type === 'notification_read') {
                        handleNotificationReadEvent(data, { elements, listEl });

                        dispatchNotificationEvent('tutor:notification:read', data);
                    } else if (data && data.type === 'unread_chat_count') {
                        const count = typeof data.count !== 'undefined' ? data.count : 0;
                        updateUnreadChatCount(count, elements);

                        dispatchNotificationEvent('tutor:chat:unread_count', data);
                    } else if (data && data.type === 'wallet_balance_updated') {
                        handleWalletBalanceUpdated(data);
                        if (toastContainerEl && data.entry_type !== 'PACKAGE_LOCK') {
                            const now = Date.now();
                            const isCreditEvent = !data.entry_type || data.entry_type === 'CREDIT';
                            const suppressedByTopupNotification = (
                                isCreditEvent
                                && recentTopupNotificationAt > 0
                                && (now - recentTopupNotificationAt) < TOPUP_TOAST_DEDUP_WINDOW_MS
                            );
                            if (!suppressedByTopupNotification) {
                                const toastEl = showNotificationToast(data, toastContainerEl, { elements });
                                if (isCreditEvent && toastEl) {
                                    recentWalletCreditToast = { toastEl, timestamp: now };
                                }
                            }
                        }
                        dispatchNotificationEvent('tutor:wallet:updated', data);
                    } else if (data && data.type === 'topup_status_updated') {
                        dispatchNotificationEvent('tutor:topup:updated', data);
                    }
                } catch (err) {
                    console.error('Error handling notification message:', err);
                }
            };

            socket.onclose = function () {
                if (!isExplicitlyClosed) {
                    scheduleReconnect();
                }
            };

            socket.onerror = function () {
                // onclose triggers reconnect
            };
        }

        function scheduleReconnect() {
            if (isExplicitlyClosed) return;
            const delay = intervals[Math.min(reconnectAttempts, intervals.length - 1)];
            reconnectAttempts++;
            if (reconnectTimer) clearTimeout(reconnectTimer);
            reconnectTimer = setTimeout(connect, delay);
        }

        connect();

        return {
            get socket() {
                return socket;
            },
            disconnect: function () {
                isExplicitlyClosed = true;
                if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
                    document.removeEventListener('tutor:suppress-notification-toast', handleSuppressToastEvent);
                }
                if (reconnectTimer) {
                    clearTimeout(reconnectTimer);
                    reconnectTimer = null;
                }
                if (socket) {
                    socket.close();
                }
            },
        };
    }

    function initNotifications(options = {}) {
        if (typeof document === 'undefined') return null;

        const dropdownBtn = document.getElementById('notificationDropdownBtn');
        const chatBtn = document.getElementById('chatInboxBtn');
        const walletBadge = document.getElementById('navbarWalletBadge');
        if (!dropdownBtn && !chatBtn && !walletBadge && !options.force) return null;

        const elements = {
            badge: document.getElementById('notificationBadge'),
            badgeCount: document.getElementById('notificationBadgeCount'),
            dropdownCountBadge: document.getElementById('notificationDropdownCountBadge'),
            markAllBtn: document.getElementById('markAllReadBtn'),
            list: document.getElementById('notificationList'),
            toastContainer: document.getElementById('notificationToastContainer'),
            chatBadge: document.getElementById('chatBadge'),
            chatBadgeCount: document.getElementById('chatBadgeCount'),
        };

        // Attach Mark All as Read button listener
        if (elements.markAllBtn) {
            elements.markAllBtn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                markAllNotificationsAsRead({ list: elements.list, elements });
            });
        }

        // Attach delegated listener on notification list for item clicks and keyboard activation
        if (elements.list) {
            elements.list.addEventListener('click', (e) => {
                const item = e.target.closest('.notification-item');
                if (item) {
                    e.preventDefault();
                    handleNotificationClick(item, { elements });
                }
            });

            elements.list.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                    const item = e.target.closest('.notification-item');
                    if (item) {
                        e.preventDefault();
                        handleNotificationClick(item, { elements });
                    }
                }
            });
        }

        // Attach lazy-load listener for Quick Message Popover dropdown
        const chatPopoverContainer = document.getElementById('chatPopoverContainer');
        if (chatPopoverContainer && chatBtn) {
            chatPopoverContainer.addEventListener('show.bs.dropdown', () => {
                loadChatPopover({ chatBtn, elements });
            });
        }

        // Attach listener for tutor:notification:read DOM events to reconcile UI
        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function' && !document._notificationReadListenerAttached) {
            document.addEventListener('tutor:notification:read', (event) => {
                handleNotificationReadEvent(event && event.detail ? event.detail : null, { elements });
            });
            document._notificationReadListenerAttached = true;
        }

        // WebSocket connection
        let clientWs = null;
        if (options.autoConnectWs !== false) {
            clientWs = connectNotificationWebSocket({
                WebSocketClass: options.WebSocketClass,
                url: options.url,
                reconnectIntervals: options.reconnectIntervals,
                elements,
            });
        }

        return {
            elements,
            clientWs,
            disconnect: function () {
                if (clientWs) clientWs.disconnect();
            },
        };
    }

    // Auto-initialize when running in browser
    if (typeof document !== 'undefined' && typeof window !== 'undefined') {
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', () => initNotifications());
        } else {
            initNotifications();
        }
    }

    return {
        RECONNECT_INTERVALS,
        getCsrfToken,
        getWebSocketUrl,
        getCurrentUnreadCount,
        updateUnreadCount,
        updateUnreadChatCount,
        renderChatPopover,
        loadChatPopover,
        handleWalletBalanceUpdated,
        prependNotificationItem,
        showNotificationToast,
        markNotificationItemReadInDom,
        handleNotificationReadEvent,
        markNotificationAsRead,
        markAllNotificationsAsRead,
        handleNotificationClick,
        connectNotificationWebSocket,
        initNotifications,
    };
}));
